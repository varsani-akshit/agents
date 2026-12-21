"""Scheduler: the loops that make Alfred continuous rather than on-demand.

  every 30 min   full tick: ingest -> embed -> classify -> stats -> triggers
  offset 15 min  prices-only tick (free), so triggers still see fresh prices
  06:30 Melbourne  the morning paper (paper/edition.py), ready by 07:30
  daily 02:00    FRED refresh + daily price refresh
  daily 03:00    graph hygiene, retention, spend report

Each job records to `job_runs`, so `mia status` shows what ran and what broke.
Jobs never raise into the scheduler — a failing feed must not stop the loop.
"""
from __future__ import annotations

import logging
import signal
import sys
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

import config
import db
from notify import out

log = logging.getLogger("mia.scheduler")


JOB_NAMES = {"tick": "News and prices (every 30 min)", "edition": "Morning paper",
             "daily_data": "Daily market data", "maintenance": "Nightly maintenance",
             "data_daily": "Daily data feeds"}


def _guard(name: str, fn) -> None:
    """Run a job, recording success/failure. Never propagates."""
    import time

    import health

    t0 = time.monotonic()
    try:
        with db.job(name) as detail:
            result = fn()
            if isinstance(result, dict):
                detail.update(result)
        if name != "health":
            health.record(health.JOBS, JOB_NAMES.get(name, name), "ok", (time.monotonic() - t0) * 1000,
                          f"took {time.monotonic() - t0:.0f} s")
    except Exception as exc:  # noqa: BLE001
        log.exception("job %s failed", name)
        out.error(f"{name}: {type(exc).__name__}: {exc}")
        health.record(health.JOBS, JOB_NAMES.get(name, name), "fail", (time.monotonic() - t0) * 1000,
                      f"{type(exc).__name__}: {exc}")


# ─────────────────────────────────── jobs ───────────────────────────────────
def job_tick(harvest_news: bool = True) -> dict:
    """One ingestion cycle, run as the army's standing agents.

    Prices and trigger evaluation are free — no model touches them — so they can
    run as often as we like. Harvest, embedding and classification are the only
    steps that spend AI credit, so the schedule runs them at half the cadence:
    the full tick every 30 minutes, a prices-only tick in between. News minutes
    old is indistinguishable from news half an hour old at a twice-daily brief.

    One trigger, one dataflow, one trace: the watchman's new documents feed the
    librarian, the quant's pack and the watchman's new doc ids feed the
    sentinel. Because information passes straight through, the whole tick is a
    single `watch` run with the four agents as sub-agent spans in sequence —
    the run boundary follows the dataflow, not the agents' names. The brief,
    research, ask and rewrite remain separate runs because they are genuinely
    self-contained: nothing flows between them and the tick at execution time.
    """
    from brain import alert as alert_mod, observe
    from ingest import feeds, prices
    from signals import stats, triggers

    detail: dict = {}
    harvest = {}

    def _stage(name: str, fn):
        """Run one sub-agent; a failure is recorded, not propagated.

        The stages share a dataflow but not a fate: harvesting is the step most
        exposed to the outside world, and when one malformed feed URL aborted
        it the whole tick died with it — taking prices and trigger evaluation,
        which need no network beyond their own, down 48 times in a day. Each
        stage now fails alone, and the ones that can still run, run.
        """
        try:
            with observe.stage(name, kind="agent") as sp:
                out_val = fn()
                sp.set_output(out_val if isinstance(out_val, dict) else {"ok": True})
                return out_val
        except Exception as exc:  # noqa: BLE001
            log.exception("watch stage %s failed", name)
            out.error(f"watch/{name}: {type(exc).__name__}: {exc}")
            detail.setdefault("stage_errors", []).append(name)
            return None

    with observe.run("watch", meta={"harvest_news": harvest_news}) as rec:
        if harvest_news:
            # Watchman: fresh corpus.
            def _watchman():
                nonlocal harvest
                harvest = feeds.harvest()
                detail["feeds"] = {k: v for k, v in harvest.items() if k != "new_ids"}
                return detail["feeds"]

            _stage("watchman", _watchman)

            # Gate: System 1 judges every new article before any model reads
            # it — keep or drop, section, the reader's regions.
            def _gate():
                from paper import gate

                detail["gate"] = gate.run()
                return detail["gate"]

            _stage("gate", _gate)

            # Librarian: organised corpus — only what the gate kept.
            def _librarian():
                from brain import classify
                from memory import store

                detail["embedded"] = store.embed_documents(limit=160)
                detail["classified"] = classify.run(batch=20, max_batches=4, workers=3)
                return {"embedded": detail["embedded"],
                        "classified": detail["classified"]}

            _stage("librarian", _librarian)

            # Threads: articles join the stories they belong to; System 1
            # decides which story, and whether the article adds news.
            def _threads():
                from paper import threads

                detail["threads"] = threads.run()
                detail["threads"]["summaries"] = threads.refresh_summaries()
                return detail["threads"]

            _stage("threads", _threads)

        # Quant: the measured state of the world. No model, no cost.
        pack = {}

        def _quant():
            nonlocal pack
            with observe.stage("prices.tick", kind="tool") as p:
                detail["prices"] = prices.tick()
                p.set_output(detail["prices"])
            with observe.stage("stats.build", kind="tool") as p:
                pack = stats.build(persist=True)
                p.set_output({"sections": sorted(pack.keys())})
            return {"prices": detail["prices"], "stats_sections": len(pack)}

        _stage("quant", _quant)

        # Sentinel: thresholds and alerts, fed by quant's pack and the
        # watchman's new documents.
        detail.setdefault("triggers_fired", 0)
        detail.setdefault("alerts_sent", 0)

        def _sentinel():
            with observe.stage("triggers.evaluate", kind="generic") as p:
                fired = triggers.evaluate(pack, doc_ids=harvest.get("new_ids"))
                p.set_output([{k: str(v) for k, v in ev.items()} for ev in fired])
            detail["triggers_fired"] = len(fired)
            triggers.suppress_stale(hours=6)
            # Price-threshold alerts no longer email: the paper reports moves,
            # and only the urgent bar (phase 4) interrupts the reader. The
            # events are still recorded for the desks to read.
            sent: list = []
            detail["alerts_sent"] = 0
            return {"fired": detail["triggers_fired"], "alerts": len(sent)}

        if pack:
            _stage("sentinel", _sentinel)

        rec.set_output({k: v for k, v in detail.items() if k != "feeds"}
                       | {"feeds": detail.get("feeds")})

    out.info(
        f"tick · {detail.get('feeds', {}).get('inserted', 0)} new docs · "
        f"{detail['triggers_fired']} triggers · {detail['alerts_sent']} alerts"
    )
    return detail


def job_digest() -> dict:
    # The staged pipeline (marshal → scouts → analysts → editor → verifier)
    # replaced the single-call digest. brain/digest.py remains the library of
    # shared prompt material and the fallback: MIA_PIPELINE=off reverts.
    import os

    if os.getenv("MIA_PIPELINE", "on").lower() in {"off", "0", "false"}:
        from brain import digest

        result = digest.run(hours=12)
    else:
        from brain import pipeline

        result = pipeline.run(hours=12)
    if not result.get("ok"):
        out.error(f"digest failed: {result.get('error')}")
        raise RuntimeError(f"digest produced no output: {result.get('error')}")
    out.digest(result)
    return {k: v for k, v in result.items() if k != "body"}


def job_edition() -> dict:
    """The morning paper: 06:30 Melbourne, ready by 07:30."""
    from paper import edition

    result = edition.run()
    if not result.get("ok"):
        raise RuntimeError(f"edition failed: {result.get('error')}")
    # The data pages' written read, once a day, after the paper is out.
    try:
        from signals import pages

        result["pages"] = pages.refresh_all()
    except Exception:  # noqa: BLE001 - the paper is what matters here
        log.exception("data pages read failed")
    return {k: v for k, v in result.items() if k != "payload"}


def job_daily_data() -> dict:
    from ingest import equities, fred, prices

    detail = {"prices": prices.daily_refresh()}
    try:
        detail["equities"] = equities.daily_refresh()
    except Exception as exc:  # noqa: BLE001
        log.exception("equities refresh failed")
        detail["equities"] = {"error": str(exc)[:200]}
    f = fred.sync(120)
    detail["fred"] = {k: v for k, v in f.items() if k != "per_series"}
    out.info(f"daily data refresh · {detail}")
    return detail


# ─────────────────────────────── retention ──────────────────────────────────
# What Alfred keeps, and for how long.
#
# The distinction that matters is not news versus numbers, it is record versus
# perspective.
#
#   A record is dated fact: "the FOMC raised 25bp on 30 July", a CPI print, a
#   price series. Records do not conflict with each other. A hike in July and a
#   cut in September are a sequence, and the sequence is the analysis.
#
#   A perspective is commentary written before the fact was known: "Fed expected
#   to cut", "traders position for a pause". These age badly. A month later the
#   expectation and the outcome sit side by side in search results with nothing
#   but a timestamp to separate them, and the stale one adds nothing because the
#   thing it speculated about has already happened.
#
# Tier 1 is sources of record — central banks, statistical agencies — and is
# kept for years at negligible cost (82 documents a month). Tiers 2-4 are
# coverage and commentary, and expire quickly.
#
# Nothing is lost by expiring commentary, because the interpretation is already
# preserved: the brief written that day says what the news meant, and briefs are
# never deleted. Raw commentary is the working material; the brief is the
# memory. Confirmed relationships in the graph survive their sources the same
# way — an edge carries its confirm_count, not its citations.
RETENTION = [
    # (label, table, timestamp column, window, extra predicate). The timestamp
    # column is named rather than inferred: guessing "created_at" was wrong for
    # job_runs, which uses started_at, and that rule would have failed silently
    # at 03:00 every night while the rest of maintenance appeared to succeed.

    # -- commentary and coverage: expires, because it is superseded by events --
    ("news_churn", "documents", "fetched_at", "14 days",
     "coalesce(urgency,'Low') = 'Low' AND source_tier >= 2"),
    ("news_routine", "documents", "fetched_at", "45 days",
     "urgency = 'Medium' AND source_tier >= 2"),
    # Even news that mattered is commentary. Four months is long enough to trace
    # a theme through a quarter and short enough that a superseded call is gone.
    ("news_notable", "documents", "fetched_at", "120 days",
     "urgency IN ('High','Critical') AND source_tier >= 2"),
    # -- records: kept, because they are dated fact rather than opinion --------
    ("records_aged", "documents", "fetched_at", "730 days", "source_tier = 1"),

    # -- operational history ---------------------------------------------------
    # Intraday bars exist to catch a same-session reversal. Weeks later the
    # daily bar carries everything they add, at a fraction of the rows.
    ("intraday_prices", "prices", "ts", "21 days", "grain = '15m'"),
    # Regenerable from the series in seconds, so there is no case for keeping them.
    ("stats_packs", "stats_packs", "created_at", "30 days", "TRUE"),
    # Figures for archived briefs. Older briefs keep their text and argument.
    ("chart_packs", "chart_packs", "created_at", "180 days", "TRUE"),
    # Long enough to backtest an alert rule against a full year of markets.
    ("trigger_events", "trigger_events", "created_at", "400 days", "TRUE"),
    # Spend analysis needs a couple of quarters, not forever.
    ("api_calls", "api_calls", "created_at", "180 days", "TRUE"),
    ("job_runs", "job_runs", "started_at", "90 days", "TRUE"),
    # The trace mirror. Tier-1 agents run ~50 times a day; their operational
    # record matters for weeks, not forever. The 'brief' runs themselves age
    # out too — the brief's durable evidence lives in brief_runs, which is
    # never expired here because it cascades with its analysis.
    ("agent_runs", "agent_runs", "started_at", "60 days", "TRUE"),
    # Per-stock coverage: long enough to trace a name through two earnings
    # cycles, short enough that the file stays about the company rather than
    # becoming an archive of every headline that ever mentioned it.
    ("security_news", "security_news", "fetched_at", "240 days", "TRUE"),
]

# Never deleted, and listed explicitly so the omission reads as a decision
# rather than an oversight. These are the numbers, not the narrative:
#   prices (grain='1d')  the analogue engine reads twelve years
#   fred_series          macro series are meaningless without decades
#   analyses             the briefs are the product, and the durable memory
#   brief_runs           each brief's evidence trail; cascades with its analysis
#   research_notes       investigations are assets, kept like briefs
#   world_model          the standing view, and its history
#   users, instruments   configuration


def apply_retention() -> dict:
    """Age out data per the table above. Returns rows removed per rule."""
    out: dict[str, int] = {}
    for label, table, ts, window, predicate in RETENTION:
        # A document cited by a stored brief is never removed: a published
        # analysis must not end up pointing at a source that no longer exists.
        guard = ""
        if table == "documents":
            guard = """ AND NOT EXISTS (
                SELECT 1 FROM analyses a
                WHERE a.meta::text LIKE '%%' || d.url || '%%')"""
        alias = " d" if table == "documents" else ""
        out[label] = db.execute(
            f"""DELETE FROM {table}{alias}
                WHERE {ts} < now() - interval '{window}'
                  AND ({predicate}){guard}"""
        )
    return out


def job_maintenance() -> dict:
    from brain import client, extract

    detail = {"hygiene": extract.hygiene()}
    detail.update(apply_retention())
    # Refresh semantic links after pruning, so the graph reflects what remains.
    from memory import graph as kg

    detail["doc_links"] = kg.rebuild_links(days=7)
    from brain import judge
    from paper import threads

    detail["threads"] = threads.tidy()
    import health

    detail["health_pruned"] = health.prune()
    try:
        detail["judge_audit"] = judge.audit()
    except Exception as exc:  # noqa: BLE001 - the audit is a measurement, not a duty
        detail["judge_audit"] = {"error": str(exc)[:200]}
    detail["budget"] = client.budget_status()
    b = detail["budget"]
    out.info(
        f"maintenance · graph {detail['hygiene']} · "
        f"spend 24h ${b['spent_today_usd']:.3f} · 30 days ${b['spent_month_usd']:.3f}"
    )
    return detail


def job_portfolio() -> dict:
    """Pull every configured broker. Read-only; costs nothing but API calls."""
    from brokers import portfolio as pf

    results = pf.pull_all()
    return {"brokers": results}


def job_advise(region: str) -> dict:
    """Trade ideas for one market, after it closes. Advice only."""
    from advisor import jobs

    return jobs.cycle(region)


def job_retest() -> dict:
    from advisor import jobs

    return jobs.retest()


# Each run lands after its market's close in either daylight-saving state:
#   India 15:30 IST = 10:00 UTC (no DST)          → 10:45 UTC
#   ASX   16:00 Sydney = 05:00 UTC (DST) / 06:00  → 06:45 UTC
#   US    16:00 New York = 20:00 UTC (DST) / 21:00 → 21:45 UTC
ADVISOR_JOBS = (
    ("advise_in", lambda: job_advise("IN"), dict(day_of_week="mon-fri", hour=10, minute=45)),
    ("advise_asx", lambda: job_advise("ASX"), dict(day_of_week="mon-fri", hour=6, minute=45)),
    ("advise_us", lambda: job_advise("US"), dict(day_of_week="mon-fri", hour=21, minute=45)),
    # Crypto's day ends at UTC midnight, every day; the hourly feed at :05
    # stores the finished bar.
    ("advise_crypto", lambda: job_advise("CRYPTO"), dict(hour=0, minute=45)),
    # Every two hours: fresh prices, every simulation and account replay, and
    # every candidate, stored as a run the Simulations page can open. Daily
    # bars, so a run between closes repeats the last close's verdict — the
    # point is that each market's close lands within two hours, not overnight.
    ("retest", job_retest, dict(hour="*/2", minute=20)),
)


def job_data_hourly() -> dict:
    """Crypto bars and funding, company news, filings — the feeds that move."""
    from data import sync

    return {"feeds": sync.hourly()}


def job_data_daily() -> dict:
    """News tone, macro, positioning, calendars, the second opinion on closes."""
    from data import sync

    return {"feeds": sync.daily()}


def job_watch() -> dict:
    """The heartbeat: limits reached, stops and targets touched, shock moves
    and bad news on what you hold — emailed within five minutes."""
    from advisor import watch

    return watch.beat()


def job_weekly() -> dict:
    """The weekly review: scorecard, gate changes, markets, the week ahead."""
    from advisor import review

    return review.send()


def job_story() -> dict:
    """Record the latest run's signals as calls, settle every open call, and
    give the new ones their Story read. Advice only."""
    from advisor import story

    return story.cycle()


# The feeds in conf/data.yaml. Hourly at :05 so the two-hourly retest at :20
# sees fresh crypto bars; daily at 01:30 UTC, after the US close and before
# the night's retest.
DATA_JOBS = (
    ("data_daily", job_data_daily, dict(hour=1, minute=30)),
)

# Switched off with the move to the newspaper (Dec 2026), kept so they can be
# revived: the trade advisor (ADVISOR_JOBS), portfolio pulls, the hourly
# company/crypto feeds, the story reads, the five-minute watch and the weekly
# review. Their tables keep their last data.
RETIRED_JOBS = ("advise_in", "advise_asx", "advise_us", "advise_crypto", "retest",
                "portfolio", "data_hourly", "story", "watch", "weekly", "digest")

# 06:30 in Melbourne whatever the season; APScheduler handles daylight saving.
EDITION_CRON = dict(hour=6, minute=30, timezone="Australia/Melbourne")


# ─────────────────────────────────── runner ─────────────────────────────────
def job_health() -> None:
    """The five-minute uptime check. Not a job_runs row: 288 a day would bury
    the real jobs, and the check records itself."""
    import health

    try:
        health.probe()
    except Exception:  # noqa: BLE001
        log.exception("health probe failed")


def build_scheduler() -> BlockingScheduler:
    sched = BlockingScheduler(
        timezone="UTC",
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
    )
    sched.add_job(
        lambda: _guard("tick", job_tick),
        IntervalTrigger(minutes=30),
        id="tick",
        next_run_time=datetime.now(timezone.utc),
    )
    # Offset by 15 minutes so the two never coincide.
    sched.add_job(
        lambda: _guard("tick", lambda: job_tick(harvest_news=False)),
        IntervalTrigger(minutes=30, start_date=datetime.now(timezone.utc) + timedelta(minutes=15)),
        id="tick_prices",
    )
    sched.add_job(job_health, IntervalTrigger(minutes=5), id="health",
                  next_run_time=datetime.now(timezone.utc) + timedelta(seconds=20))
    sched.add_job(
        lambda: _guard("edition", job_edition),
        CronTrigger(**EDITION_CRON),
        id="edition",
        # A run that misses its slot by up to 40 minutes (a restart) still
        # runs; later than that the paper would land after it is read.
        misfire_grace_time=40 * 60,
    )
    for job_id, fn, cron in DATA_JOBS:
        sched.add_job(lambda f=fn, i=job_id: _guard(i, f), CronTrigger(**cron), id=job_id)
    sched.add_job(
        lambda: _guard("daily_data", job_daily_data),
        CronTrigger(hour=2, minute=0),
        id="daily_data",
    )
    sched.add_job(
        lambda: _guard("maintenance", job_maintenance),
        CronTrigger(hour=3, minute=0),
        id="maintenance",
    )
    return sched


def build_background_scheduler():
    """The same jobs on a non-blocking scheduler, for running inside the web app.

    Two processes cost twice as much to host, and for a single-reader system the
    scheduler is idle almost all the time. Setting MIA_EMBEDDED_SCHEDULER=1 runs
    it in a thread beside the web server so one service does both.

    This is only safe at exactly one instance. With two, both would tick, both
    would write a brief, and the duplicates would look like real data. The web
    app checks that before starting it.
    """
    from apscheduler.schedulers.background import BackgroundScheduler

    sched = BackgroundScheduler(
        timezone="UTC",
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
    )
    for job_id, fn, trigger in (
        ("tick", job_tick, IntervalTrigger(minutes=30)),
        ("tick_prices", lambda: job_tick(harvest_news=False),
         IntervalTrigger(minutes=30, start_date=datetime.now(timezone.utc) + timedelta(minutes=15))),
        ("edition", job_edition, CronTrigger(**EDITION_CRON)),
        ("daily_data", job_daily_data, CronTrigger(hour=2, minute=0)),
        ("maintenance", job_maintenance, CronTrigger(hour=3, minute=0)),
    ):
        sched.add_job(lambda f=fn, i=job_id: _guard(i, f), trigger, id=job_id)
    sched.add_job(job_health, IntervalTrigger(minutes=5), id="health")
    for job_id, fn, cron in DATA_JOBS:
        sched.add_job(lambda f=fn, i=job_id: _guard(i, f), CronTrigger(**cron), id=job_id)
    return sched


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(config.LOGS / "scheduler.log"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    for noisy in ("httpx", "httpcore", "apscheduler.executors", "yfinance"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    from brain import observe

    observe.init("scheduler")
    sched = build_scheduler()

    def shutdown(signum, frame):  # noqa: ARG001
        out.info("shutting down scheduler…")
        sched.shutdown(wait=False)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    out.info("Alfred scheduler starting — tick/30m, edition 06:30 Melbourne, data/daily, maintenance/daily")
    sched.start()


if __name__ == "__main__":
    main()
