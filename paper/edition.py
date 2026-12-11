"""The morning paper, end to end.

Starts at 06:30 Melbourne. By 07:25 it ships with whatever is ready: a desk
that has not returned is dropped, and if the editor fails the front page is
promoted from the best section stories. The deadline wins.

  1 catch up   gate, embed, extract and thread anything still pending
  2 rank       System 1 scores every story that moved; code lays out the paper
  3 in parallel
       research    live web notes on the front-page stories
       desks       one per section (DeepSeek)
       screening   System 1 on candidate connections and forecast signposts
  4 editor     GPT-5.5: front page, Connections, Futures, big picture, watch list
  5 visuals    planned per story: charts, cards, cited figures, simulations
  6 verify     every figure against the measured data
  7 publish    store, email, then revise the living files
"""
from __future__ import annotations

import contextvars
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import db
from brain import observe
from paper import desks, dossiers, forecasts, rank, sections, threads

log = logging.getLogger("mia.paper.edition")

MELBOURNE = ZoneInfo("Australia/Melbourne")
DEADLINE = (7, 25)          # local time the paper ships regardless
EDITOR_STARTS_BY = 22       # minutes before the deadline the editor must start
MAX_LOOKBACK_HOURS = 36
CATCH_UP_LEAVES = 38       # minutes that must remain for catch-up steps to run


def _deadline(now: datetime) -> datetime:
    local = now.astimezone(MELBOURNE)
    d = local.replace(hour=DEADLINE[0], minute=DEADLINE[1], second=0, microsecond=0)
    if d <= local:
        # Run outside the morning window (a manual run): give it 50 minutes.
        d = local + timedelta(minutes=50)
    return d


def _since() -> datetime:
    last = db.one("SELECT created_at FROM editions WHERE status='published' ORDER BY created_at DESC LIMIT 1")
    floor = datetime.now(timezone.utc) - timedelta(hours=MAX_LOOKBACK_HOURS)
    if not last:
        return floor
    return max(last["created_at"] - timedelta(hours=1), floor)


def _left(deadline: datetime) -> float:
    return (deadline - datetime.now(timezone.utc)).total_seconds()


def _submit(ex, fn, *a, **kw):
    return ex.submit(contextvars.copy_context().run, fn, *a, **kw)


def catch_up(deadline: datetime | None = None) -> dict:
    """Anything the last tick left pending, so the paper sees the latest news.

    Bounded: once less than CATCH_UP_LEAVES minutes remain before the deadline,
    the remaining steps are skipped — the paper is written from what is in.
    """
    from brain import classify
    from ingest import feeds
    from memory import store
    from paper import gate

    out = {}
    for name, fn in (("harvest", lambda: {k: v for k, v in feeds.harvest().items() if k != "new_ids"}),
                     ("gate", gate.run),
                     ("embed", lambda: store.embed_documents(limit=300)),
                     ("classify", lambda: classify.run(batch=20, max_batches=8, workers=4)),
                     ("threads", threads.run),
                     ("summaries", lambda: threads.refresh_summaries(limit=60))):
        if deadline and _left(deadline) < CATCH_UP_LEAVES * 60:
            out[name] = {"skipped": "deadline"}
            continue
        try:
            with observe.stage(f"catch_up.{name}", kind="generic") as sp:
                out[name] = fn()
                sp.set_output(out[name] if isinstance(out[name], dict) else {"n": out[name]})
        except Exception as exc:  # noqa: BLE001 - a stale corner beats no paper
            log.warning("catch-up %s failed: %s", name, exc)
            out[name] = {"error": str(exc)[:200]}
    return out


def _measured() -> tuple[dict, str]:
    from brain import digest
    from brain.pipeline import stages
    from signals import stats

    try:
        pack = stats.build(persist=True)
        slim = digest.slim_stats(pack)
    except Exception as exc:  # noqa: BLE001
        log.warning("stats pack failed: %s", exc)
        slim = {}
    return slim, stages.chart_catalogue()


def _calendar() -> list[dict]:
    rows = db.query(
        """SELECT kind, key, event, at, importance FROM calendar
           WHERE at BETWEEN now() AND now() + interval '6 days'
             AND (importance IS NULL OR importance <> 'low')
           ORDER BY at LIMIT 60""")
    return [{"when": f"{r['at'].astimezone(MELBOURNE):%a %d %b %H:%M}", "what": r["event"],
             "where": r["key"], "kind": r["kind"]} for r in rows]


def _promote_front(sections_out: dict, n: int = 4) -> list[dict]:
    """The editor failed: lead with the best section stories instead."""
    pool = []
    for key in sections.ORDER:
        for i, s in enumerate((sections_out.get(key) or {}).get("stories", [])):
            pool.append((i, s))
    pool.sort(key=lambda x: x[0])
    return [s for _, s in pool[:n]]


def run(dry: bool = False, trigger: str = "schedule") -> dict:
    """Write today's paper. `dry` skips the email. Every run is stored as a new
    version of the day's paper; nothing is overwritten."""
    t0 = time.monotonic()
    started = datetime.now(timezone.utc)
    deadline = _deadline(started)
    since = _since()
    errors: list[str] = []

    with observe.run("edition", trigger=trigger,
                     meta={"deadline": deadline.isoformat(), "since": since.isoformat()}) as rec:
        caught = catch_up(deadline)
        slim, catalogue = _measured()
        context = {"slim": slim, "chart_catalogue": catalogue}
        try:
            from signals import pages

            context["relations"] = pages.relations()
        except Exception as exc:  # noqa: BLE001 - connections still work from the news alone
            log.warning("market relations failed: %s", exc)

        ranked = rank.rank(since)
        if not ranked:
            rec.set_output({"ok": False, "error": "no stories moved"})
            return {"ok": False, "error": "no stories moved since the last paper"}
        every_story = ranked
        ranked = rank.group(ranked)
        lay = rank.layout(ranked)
        front = lay["front"]

        # A column from the Claude scheduled task, if it has filed. If not, the
        # in-house columnist writes one alongside the desks.
        local_date = started.astimezone(MELBOURNE).date()
        has_column = bool(db.one("""SELECT 1 FROM contributions WHERE for_date=%s
                                    AND used_in IS NULL AND kind='column'""", (local_date,)))

        # ── in parallel: research, desks, screening ──────────────────────────
        research_notes, sections_out = [], {}
        links, signposts = [], []
        house_column = None
        # Not a `with` block: its exit waits for every task, and a late desk
        # must not hold the paper past its deadline.
        ex = ThreadPoolExecutor(max_workers=16)
        try:
            f_research = [_submit(ex, desks.research, t, since) for t in front]
            on_front = [t["title"] for t in front]
            f_desks = {key: _submit(ex, desks.desk, key, s["stories"], s["briefs"], since, context, on_front)
                       for key, s in lay["sections"].items()}
            if "markets" not in f_desks:
                f_desks["markets"] = _submit(ex, desks.desk, "markets", [], [], since, context, on_front)
            f_links = _submit(ex, desks.screen_links, ranked)
            f_sign = _submit(ex, forecasts.check_signposts, since)
            f_column = None if has_column else _submit(ex, desks.column, front)

            budget = max(_left(deadline) - EDITOR_STARTS_BY * 60, 60)
            everything = f_research + list(f_desks.values()) + [f_links, f_sign] + ([f_column] if f_column else [])
            wait(everything, timeout=budget)

            for f in f_research:
                if f.done() and not f.exception():
                    research_notes.append(f.result())
                else:
                    errors.append(f"research: {f.exception() if f.done() else 'late'}")
            for key, f in f_desks.items():
                if f.done() and not f.exception():
                    sections_out[key] = f.result()
                else:
                    errors.append(f"desk {key}: {f.exception() if f.done() else 'late, dropped'}")
            links = f_links.result() if f_links.done() and not f_links.exception() else []
            signposts = f_sign.result() if f_sign.done() and not f_sign.exception() else []
            if f_column is not None:
                if f_column.done() and not f_column.exception():
                    house_column = f_column.result()
                else:
                    errors.append(f"column: {f_column.exception() if f_column.done() else 'late, dropped'}")
        finally:
            # Late work is abandoned, not awaited: whatever has not started is
            # cancelled, and a call already running finishes on its own.
            ex.shutdown(wait=False, cancel_futures=True)

        # ── editor ───────────────────────────────────────────────────────────
        headlines = []
        for key, out in sections_out.items():
            for s in out.get("stories", []):
                headlines.append({"section": key, "thread_id": s.get("thread_id"),
                                  "headline": s.get("headline"), "standfirst": s.get("standfirst")})
        for b in lay["briefing"]:
            headlines.append({"section": b["section"], "thread_id": b["id"], "headline": b["title"]})

        recent = db.query("""SELECT title, payload->'big_picture'->>'title' AS lesson FROM editions
                             WHERE status='published' ORDER BY created_at DESC LIMIT 7""")
        outside = db.query("""SELECT id, kind, title, body FROM contributions
                              WHERE for_date=%s AND used_in IS NULL ORDER BY created_at""",
                           (local_date,))
        ed, editor_spec, editor_usd = None, None, 0.0
        try:
            ed, editor_spec, editor_usd = desks.editor(
                front=front, research_notes=research_notes, headlines=headlines, links=links,
                forecasts=forecasts.open_forecasts(), signposts=signposts,
                calendar=_calendar(), recent_titles=[r["title"] for r in recent],
                recent_lessons=[r["lesson"] for r in recent if r["lesson"]],
                since=since, context=context,
                outside=[{"kind": o["kind"], "title": o["title"], "body": o["body"]} for o in outside])
        except Exception as exc:  # noqa: BLE001
            log.exception("editor failed")
            errors.append(f"editor: {exc}")

        if ed and ed.get("front"):
            front_out = ed["front"]
            title, standfirst = ed.get("title"), ed.get("standfirst")
        else:
            front_out = _promote_front(sections_out)
            title = front_out[0]["headline"] if front_out else "Today's paper"
            standfirst = ""
            ed = ed or {}

        # Only the grouped stories may sit under a piece, and none are lost.
        by_thread = {r["id"]: r for r in ranked}
        desks.fold(front_out, by_thread)
        for out in sections_out.values():
            desks.fold(out.get("stories", []), by_thread)

        # ── visuals ──────────────────────────────────────────────────────────
        from paper import visuals

        charts, vis = {}, {"visuals": {}, "close": [], "close_note": ""}
        try:
            vis = visuals.build(front_out + [s for o in sections_out.values() for s in o.get("stories", [])],
                                deadline_s=max(60, min(300, _left(deadline) - 120)))
            charts = vis["charts"]
        except Exception as exc:  # noqa: BLE001
            from brain import client

            if isinstance(exc, client.BudgetExceeded):
                raise
            log.exception("visuals failed")
            errors.append(f"visuals: {exc}")

        # ── verify ───────────────────────────────────────────────────────────
        audit = _verify(front_out, sections_out, slim, errors)

        # ── assemble and publish ─────────────────────────────────────────────
        thread_titles = {r["id"]: r["title"] for r in every_story}
        payload = {
            "title": title,
            "standfirst": standfirst,
            "front": front_out,
            "sections": {k: {"title": sections.title(k),
                             "stories": (sections_out.get(k) or {}).get("stories", []),
                             "briefs": (sections_out.get(k) or {}).get("briefs", [])}
                         for k in sections.ORDER if k in sections_out},
            "briefing": [{"thread_id": b["id"], "section": b["section"],
                          "line": b["summary"] or b["title"], "title": b["title"],
                          "regions": b["regions"]} for b in lay["briefing"]],
            "connections": ed.get("connections") or [],
            "big_picture": ed.get("big_picture"),
            "columns": [{"title": o["title"] or "From the research desk", "body": o["body"], "by": "Claude"}
                        for o in outside if o["kind"] == "column"]
                       + ([house_column] if house_column else []),
            "watch": ed.get("watch") or [],
            "charts": charts,
            "visuals": vis.get("visuals") or {},
            "close": vis.get("close") or [],
            "close_note": vis.get("close_note") or "",
            "thread_titles": thread_titles,
            "regions": {c: [r["id"] for r in every_story if c in (r["regions"] or [])][:20]
                        for c in sections.REGIONS},
            "meta": {"since": since.isoformat(), "ranked": len(ranked), "errors": errors,
                     "editor": editor_spec, "verifier": audit,
                     "desks": {k: v.get("model") for k, v in sections_out.items()},
                     "catch_up": caught, "links_screened": len(links)},
        }

        usd = float(db.one("SELECT coalesce(sum(usd),0) s FROM api_calls WHERE created_at >= %s",
                           (started,))["s"])
        row = db.one(
            """INSERT INTO editions (edition_date, title, payload, usd, seconds, trigger, version)
               VALUES (%s,%s,%s,%s,%s,%s,
                       (SELECT coalesce(max(version), 0) + 1 FROM editions WHERE edition_date=%s))
               RETURNING id, version""",
            (local_date, title or "Today's paper", json.dumps(payload, default=str),
             round(usd, 4), round(time.monotonic() - t0, 1), trigger, local_date))
        eid = row["id"]
        if outside:
            db.execute("UPDATE contributions SET used_in=%s WHERE id = ANY(%s)",
                       (eid, [o["id"] for o in outside]))

        # The ledger: what the editor added, revised and settled.
        fc = {"new": [], "updated": 0, "resolved": []}
        for f in ed.get("forecasts_new") or []:
            fid = forecasts.add(f, eid)
            if fid:
                fc["new"].append(fid)
        for u in ed.get("forecasts_update") or []:
            fc["updated"] += forecasts.update(u)
        for r in ed.get("forecasts_resolve") or []:
            b = forecasts.resolve(r)
            if b is not None:
                fc["resolved"].append({"id": r["id"], "brier": b})
        payload["futures"] = {"new": fc["new"], "updated": fc["updated"], "resolved": fc["resolved"],
                              "signposts": signposts, "record": forecasts.record()}
        db.execute("UPDATE editions SET payload=%s WHERE id=%s",
                   (json.dumps(payload, default=str), eid))

        covered = {s.get("thread_id") for s in front_out} | {
            s.get("thread_id") for o in sections_out.values()
            for s in o.get("stories", []) + o.get("briefs", [])}
        covered.discard(None)
        if covered:
            db.execute("UPDATE threads SET last_reported=now() WHERE id = ANY(%s)", (list(covered),))

        emailed = None
        if not dry:
            from paper import render

            emailed = render.email(eid)

        result = {"ok": True, "edition_id": eid, "version": row["version"], "title": title, "front": len(front_out),
                  "sections": {k: len(v.get("stories", [])) for k, v in sections_out.items()},
                  "connections": len(payload["connections"]), "forecasts": fc,
                  "usd": round(usd, 4), "seconds": round(time.monotonic() - t0, 1),
                  "errors": errors, "emailed": bool(emailed)}
        rec.set_output(result)

    # After the paper is out: revise the living files. Not on the clock.
    try:
        result["dossiers"] = revise_dossiers(eid, front_out, sections_out, ranked)
    except Exception as exc:  # noqa: BLE001
        log.warning("dossier revision failed: %s", exc)
    # And fold the day into the knowledge base behind the mind map: new
    # knowledge in, restatements confirmed, the outdated superseded or retired.
    # Once a day is enough; a second version of the same morning skips it.
    try:
        from paper import knowledge

        last = db.one("SELECT max(at) AS at FROM k_runs")
        if not last or not last["at"] or last["at"] < datetime.now(timezone.utc) - timedelta(hours=20):
            result["knowledge"] = knowledge.refresh()
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge refresh failed: %s", exc)
    return result


def revise_dossiers(eid: int, front_out: list[dict], sections_out: dict, ranked: list[dict]) -> dict:
    by_id = {r["id"]: r for r in ranked}
    written = front_out + [s for o in sections_out.values() for s in o.get("stories", [])]
    done = {}
    for code, key in dossiers.REGION_KEYS.items():
        stories = [{"headline": s.get("headline"), "body": (s.get("body") or "")[:1500],
                    "why": s.get("why_it_matters")}
                   for s in written if code in ((by_id.get(s.get("thread_id")) or {}).get("regions") or [])]
        if not stories and dossiers.latest(key):
            continue
        try:
            done[key] = dossiers.revise(key, stories, eid)
        except Exception as exc:  # noqa: BLE001
            done[key] = f"error: {exc}"[:200]
    return done


def _verify(front_out: list[dict], sections_out: dict, slim: dict, errors: list[str]) -> dict:
    """Every figure in the paper against the measured data; corrections only
    as exact replacements in the piece that contains them."""
    from brain.pipeline import stages

    pieces = front_out + [s for o in sections_out.values() for s in o.get("stories", [])]
    combined = "\n\n".join(f"## {p.get('headline')}\n{p.get('body')}" for p in pieces)
    if not combined.strip() or not slim:
        return {"skipped": True}
    try:
        verified, _ = stages.verifier(body=combined, slim=slim)
        audit = verified["audit"]
    except Exception as exc:  # noqa: BLE001
        errors.append(f"verifier: {exc}")
        return {"error": str(exc)[:200]}
    fixed = 0
    for issue in audit.get("issues", []):
        q, c = issue.get("quote"), issue.get("corrected_quote")
        if issue.get("severity") != "wrong" or not q or not c:
            continue
        for p in pieces:
            body, ok = stages._apply_correction(p.get("body") or "", q, c)
            if ok:
                p["body"] = body
                fixed += 1
                break
    return {"checked": audit.get("checked_claims"), "issues": len(audit.get("issues", [])),
            "fixed": fixed}
