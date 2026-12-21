"""Uptime: is any part of Alfred failing, and how has each part done lately.

Every place Alfred touches the outside world calls `record()`: each feed
fetch, model call, embedding, price download, data feed and scheduled job,
plus a five-minute `probe()` of the site, database, disk, memory and the
freshness of what Alfred produces. A check is "ok", "warn" (worked, but not
as it should: a fallback, a quiet feed) or "fail".

Three tables keep it cheap: `health_daily` counts checks per part per
Melbourne day (the 90-day bars), `health_latest` is each part's current
state, and `health_events` lists every warning and failure (the incident
log). No model is involved anywhere, so watching costs nothing.

`record()` never raises: watching must not break what it watches.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import db

log = logging.getLogger("mia.health")
MELBOURNE = ZoneInfo("Australia/Melbourne")

# The page's sections, in reading order.
SITE, FRESH, JOBS, MODELS, MARKET, ECON, DATA, NEWS = (
    "Site and server", "Data freshness", "Scheduled jobs", "AI models",
    "Market data", "Economic data (FRED)", "Data feeds", "News sources")
GROUPS = (SITE, FRESH, JOBS, MODELS, MARKET, ECON, DATA, NEWS)

# A part not checked for this long is shown as "not checked lately" rather
# than as working. Models are only called when there is work, so they never go
# stale; the jobs have their own schedules and the freshness checks cover them.
STALE_AFTER = {SITE: timedelta(minutes=15), FRESH: timedelta(minutes=15),
               NEWS: timedelta(hours=6), MARKET: timedelta(hours=6),
               DATA: timedelta(hours=30), JOBS: timedelta(hours=30), ECON: timedelta(hours=30)}


def _day(at: datetime) -> str:
    return at.astimezone(MELBOURNE).date().isoformat()


def record(grp: str, component: str, state: str = "ok", ms: float | None = None,
           detail: str | None = None) -> None:
    """One check. `state` is ok, warn or fail."""
    if state not in ("ok", "warn", "fail"):
        state = "fail"
    try:
        now = datetime.now(timezone.utc)
        detail = (detail or "")[:500] or None
        bad = state != "ok"
        db.execute(
            """INSERT INTO health_daily (grp, component, day, checks, fails, warns, last_error)
               VALUES (%s, %s, %s, 1, %s, %s, %s)
               ON CONFLICT (grp, component, day) DO UPDATE SET
                 checks = health_daily.checks + 1,
                 fails = health_daily.fails + EXCLUDED.fails,
                 warns = health_daily.warns + EXCLUDED.warns,
                 last_error = coalesce(EXCLUDED.last_error, health_daily.last_error)""",
            (grp, component, _day(now), int(state == "fail"), int(state == "warn"),
             detail if bad else None))
        db.execute(
            """INSERT INTO health_latest (grp, component, at, state, ms, detail, last_ok, last_fail, streak)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (grp, component) DO UPDATE SET
                 at = EXCLUDED.at, state = EXCLUDED.state, ms = EXCLUDED.ms, detail = EXCLUDED.detail,
                 last_ok = coalesce(EXCLUDED.last_ok, health_latest.last_ok),
                 last_fail = coalesce(EXCLUDED.last_fail, health_latest.last_fail),
                 streak = CASE WHEN EXCLUDED.state = health_latest.state THEN health_latest.streak + 1 ELSE 1 END""",
            (grp, component, now, state, None if ms is None else int(ms), detail,
             None if bad else now, now if state == "fail" else None, 1))
        if bad:
            db.execute("INSERT INTO health_events (grp, component, state, detail) VALUES (%s, %s, %s, %s)",
                       (grp, component, state, detail))
    except Exception as exc:  # noqa: BLE001 - watching must never break the watched
        log.debug("health record failed: %s", exc)


@contextmanager
def timed(grp: str, component: str):
    """Record a block: ok if it returns, fail (and re-raise) if it raises.
    The yielded dict may set `state` and `detail` to downgrade a success."""
    t0, note = time.monotonic(), {}
    try:
        yield note
    except Exception as exc:
        record(grp, component, "fail", (time.monotonic() - t0) * 1000, f"{type(exc).__name__}: {exc}")
        raise
    record(grp, component, note.get("state", "ok"), (time.monotonic() - t0) * 1000, note.get("detail"))


def model_name(spec: str) -> str:
    """'azure:Llama-4-Maverick-17B-128E-Instruct-FP8' → 'Azure · Llama-4-Maverick-17B-128E-Instruct-FP8'."""
    provider, _, model = spec.partition(":")
    return f"{provider.title()} · {model}" if model else spec


# ─────────────────────────────────── probe ──────────────────────────────────
def _http(url: str, timeout: float = 10) -> tuple[str, float, str]:
    import httpx

    t0 = time.monotonic()
    try:
        r = httpx.get(url, timeout=timeout, follow_redirects=False)
        ms = (time.monotonic() - t0) * 1000
        if r.status_code >= 500:
            return "fail", ms, f"HTTP {r.status_code}"
        return ("warn" if ms > 3000 else "ok"), ms, f"HTTP {r.status_code} in {ms:.0f} ms"
    except Exception as exc:  # noqa: BLE001
        return "fail", (time.monotonic() - t0) * 1000, f"{type(exc).__name__}: {exc}"


def _cert_days(host: str) -> float:
    import socket
    import ssl

    ctx = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=8) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        exp = datetime.strptime(t.getpeercert()["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    return (exp - datetime.now(timezone.utc)).total_seconds() / 86400


def _age_state(at: datetime | None, warn: timedelta, fail: timedelta, what: str) -> tuple[str, str]:
    if not at:
        return "fail", f"no {what} yet"
    age = datetime.now(timezone.utc) - at
    hours = age.total_seconds() / 3600
    text = f"last {what} {hours * 60:.0f} min ago" if hours < 2 else f"last {what} {hours:.1f} h ago"
    return ("ok" if age < warn else "warn" if age < fail else "fail"), text


def probe() -> dict:
    """The five-minute check of everything that should always be true."""
    out = {}
    port = os.getenv("MIA_WEB_PORT", "8100")
    for name, url in (("Web app", f"http://127.0.0.1:{port}/login"),
                      ("Public site", os.getenv("MIA_PUBLIC_URL", "https://alfred.akshit.fyi") + "/login")):
        state, ms, detail = _http(url)
        record(SITE, name, state, ms, detail)
        out[name] = state
    try:
        host = (os.getenv("MIA_PUBLIC_URL", "https://alfred.akshit.fyi").split("//")[-1]).split("/")[0]
        days = _cert_days(host)
        record(SITE, "HTTPS certificate", "ok" if days > 14 else "warn" if days > 3 else "fail",
               detail=f"expires in {days:.0f} days")
    except Exception as exc:  # noqa: BLE001
        record(SITE, "HTTPS certificate", "fail", detail=str(exc))
    t0 = time.monotonic()
    try:
        size = db.one("SELECT pg_size_pretty(pg_database_size(current_database())) AS s")["s"]
        ms = (time.monotonic() - t0) * 1000
        record(SITE, "Database", "ok" if ms < 1000 else "warn", ms, f"{size}, answered in {ms:.0f} ms")
    except Exception as exc:  # noqa: BLE001
        record(SITE, "Database", "fail", detail=str(exc))
    du = shutil.disk_usage("/")
    used = du.used / du.total * 100
    record(SITE, "Disk", "ok" if used < 85 else "warn" if used < 95 else "fail",
           detail=f"{used:.0f}% used, {du.free / 1e9:.0f} GB free")
    try:
        mem = {k: int(v.split()[0]) for k, v in (ln.split(":", 1) for ln in open("/proc/meminfo"))}
        avail = mem["MemAvailable"] / mem["MemTotal"] * 100
        record(SITE, "Memory", "ok" if avail > 10 else "warn" if avail > 4 else "fail",
               detail=f"{avail:.0f}% available of {mem['MemTotal'] / 1e6:.0f} GB")
    except OSError:
        pass                                   # not Linux (a laptop running tests)
    record(SITE, "Scheduler", "ok", detail="running")

    # What Alfred produces: if any of these is old, something upstream broke.
    q = lambda sql: (db.one(sql) or {}).get("at")  # noqa: E731
    for name, sql, warn, fail, what in (
        ("News coming in", "SELECT max(fetched_at) AS at FROM documents", timedelta(hours=2), timedelta(hours=6), "article"),
        ("Live prices", "SELECT max(ts) AS at FROM prices WHERE grain <> '1d'", timedelta(hours=1), timedelta(hours=4), "price"),
        ("Articles sorted", "SELECT max(classified_at) AS at FROM documents", timedelta(hours=2), timedelta(hours=6), "article sorted"),
        ("Stories updated", "SELECT max(last_update) AS at FROM threads", timedelta(hours=6), timedelta(hours=24), "story update"),
        ("Knowledge map", "SELECT max(at) AS at FROM k_runs", timedelta(hours=30), timedelta(hours=54), "map update"),
    ):
        try:
            state, detail = _age_state(q(sql), warn, fail, what)
        except Exception as exc:  # noqa: BLE001
            state, detail = "fail", str(exc)
        record(FRESH, name, state, detail=detail)
    try:
        local = datetime.now(MELBOURNE)
        due = local.replace(hour=7, minute=45, second=0, microsecond=0)
        want = local.date() if local >= due else (local - timedelta(days=1)).date()
        row = db.one("SELECT max(created_at) AS at, count(*) AS n FROM editions WHERE edition_date=%s AND status='published'", (want,))
        record(FRESH, "Morning paper", "ok" if row and row["n"] else "fail",
               detail=f"{want:%a %d %b}: {row['n']} version(s)" if row and row["n"] else f"no paper for {want:%a %d %b}")
        # The pages date their read by UTC, so count what was written since
        # the morning paper was due rather than matching a date.
        since = (due if local >= due else due - timedelta(days=1)) - timedelta(hours=2)
        n = db.one("SELECT count(DISTINCT slug) AS n FROM data_notes WHERE created_at >= %s", (since,))["n"]
        record(FRESH, "Data pages' read", "ok" if n >= 9 else "warn" if n else "fail",
               detail=f"{n} of 9 pages written for {want:%a %d %b}")
    except Exception as exc:  # noqa: BLE001
        record(FRESH, "Morning paper", "fail", detail=str(exc))
    try:
        from brain import client

        b = client.budget_status()
        for name, spent, cap in (("Monthly AI budget", b["spent_month_usd"], b["monthly_cap_usd"]),
                                 ("Daily AI budget", b["spent_today_usd"], b["daily_cap_usd"])):
            if cap:
                share = spent / cap * 100
                record(FRESH, name, "ok" if share < 80 else "warn" if share < 100 else "fail",
                       detail=f"${spent:.2f} of ${cap:.0f} ({share:.0f}%)")
    except Exception as exc:  # noqa: BLE001
        log.debug("budget check skipped: %s", exc)
    return out


# ─────────────────────────────────── read ───────────────────────────────────
def _colour(d: dict | None) -> str:
    if not d or not d["checks"]:
        return "none"
    if d["fails"] * 2 >= d["checks"]:
        return "fail"
    return "warn" if d["fails"] or d["warns"] else "ok"


def overview(days: int = 90) -> dict:
    """Everything the page draws: per part, its state now and a bar per day."""
    today = datetime.now(MELBOURNE).date()
    start = today - timedelta(days=days - 1)
    latest = {(r["grp"], r["component"]): r for r in db.query("SELECT * FROM health_latest")}
    daily: dict[tuple, dict] = {}
    for r in db.query("""SELECT grp, component, day, checks, fails, warns, last_error FROM health_daily
                         WHERE day >= %s""", (start,)):
        daily.setdefault((r["grp"], r["component"]), {})[r["day"].isoformat()] = r
    now = datetime.now(timezone.utc)
    groups = {g: [] for g in GROUPS}
    for key in sorted(set(latest) | set(daily)):
        grp, comp = key
        lt = latest.get(key)
        seen = lt["at"].astimezone(MELBOURNE).date() if lt else max(
            (date.fromisoformat(d) for d in daily.get(key, {})), default=None)
        if seen is None or today - seen > timedelta(days=7):
            continue                    # retired: a removed feed, a model no longer routed to
        state = lt["state"] if lt else "none"
        stale = STALE_AFTER.get(grp)
        if lt and stale and now - lt["at"] > stale:
            state = "stale"
        if grp == SITE and comp == "Scheduler" and lt and now - lt["at"] > timedelta(minutes=12):
            state = "fail"                                  # the scheduler is what writes this row
        per = daily.get(key, {})
        bars, checks, fails = [], 0, 0
        for i in range(days):
            d = (start + timedelta(days=i)).isoformat()
            row = per.get(d)
            if row:
                checks += row["checks"]
                fails += row["fails"]
            bars.append({"d": d, "c": _colour(row), "n": row["checks"] if row else 0,
                         "f": row["fails"] if row else 0, "w": row["warns"] if row else 0,
                         "e": (row["last_error"] or "")[:160] if row else ""})
        groups.setdefault(grp, []).append({
            "name": comp, "state": state,
            "uptime": round((checks - fails) / checks * 100, 2) if checks else None,
            "at": lt["at"].isoformat() if lt else None, "detail": lt["detail"] if lt else None,
            "ms": lt["ms"] if lt else None, "streak": lt["streak"] if lt else 0,
            "last_ok": lt["last_ok"].isoformat() if lt and lt["last_ok"] else None,
            "bars": bars})
    rank = {"fail": 0, "warn": 1, "stale": 2, "ok": 3, "none": 4}
    out = []
    for g in [g for g in GROUPS if groups.get(g)] + [g for g in groups if g not in GROUPS and groups[g]]:
        comps = sorted(groups[g], key=lambda c: (rank.get(c["state"], 5), c["name"].lower()))
        out.append({"name": g, "components": comps,
                    "counts": {s: sum(1 for c in comps if c["state"] == s) for s in rank}})
    every = [c for g in out for c in g["components"]]
    events = db.query("""SELECT at, grp, component, state, left(coalesce(detail,''), 240) AS detail
                         FROM health_events ORDER BY at DESC LIMIT 200""")
    return {
        "as_of": now.isoformat(), "days": days, "start": start.isoformat(),
        "counts": {s: sum(1 for c in every if c["state"] == s) for s in rank},
        "total": len(every), "groups": out,
        "events": [{**e, "at": e["at"].isoformat()} for e in events],
    }


# ───────────────────────────── history and upkeep ───────────────────────────
def backfill(days: int = 90) -> dict:
    """Fill the bars from what Alfred already kept before it watched itself:
    job runs (pass and fail), model calls (passes only: failures were never
    stored), articles per source and prices per instrument (a day with data
    counts as a working day). Existing days are left alone."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    tz = "Australia/Melbourne"
    sqls = {
        JOBS: f"""SELECT job AS c, (started_at AT TIME ZONE '{tz}')::date AS d, count(*) AS n,
                         count(*) FILTER (WHERE ok IS FALSE) AS f,
                         max(left(error, 300)) FILTER (WHERE ok IS FALSE) AS e
                  FROM job_runs WHERE started_at > %s AND job <> 'health' GROUP BY 1, 2""",
        MODELS: f"""SELECT provider || ':' || model AS c, (created_at AT TIME ZONE '{tz}')::date AS d,
                           count(*) AS n, 0 AS f, NULL AS e FROM api_calls WHERE created_at > %s GROUP BY 1, 2""",
        NEWS: f"""SELECT source AS c, (fetched_at AT TIME ZONE '{tz}')::date AS d, 1 AS n, 0 AS f, NULL AS e
                  FROM documents WHERE fetched_at > %s GROUP BY 1, 2""",
        MARKET: f"""SELECT symbol || ' · ' || source AS c, (ts AT TIME ZONE '{tz}')::date AS d, 1 AS n,
                           0 AS f, NULL AS e FROM prices WHERE ts > %s AND source IS NOT NULL GROUP BY 1, 2""",
    }
    try:
        from ingest import feeds

        live_sources = {s["name"] for s in feeds.load_sources() if not s.get("personal")}
    except Exception:  # noqa: BLE001
        live_sources = None
    out = {}
    for grp, sql in sqls.items():
        rows = db.query(sql, (since,))
        if grp == NEWS and live_sources is not None:
            rows = [r for r in rows if r["c"] in live_sources]
        if grp == JOBS:
            from scheduler import JOB_NAMES, RETIRED_JOBS

            rows = [r for r in rows if r["c"] not in RETIRED_JOBS]
            name = lambda c: JOB_NAMES.get(c, c)  # noqa: E731
        else:
            name = model_name if grp == MODELS else str
        out[grp] = db.executemany(
            """INSERT INTO health_daily (grp, component, day, checks, fails, warns, last_error)
               VALUES (%s, %s, %s, %s, %s, 0, %s) ON CONFLICT (grp, component, day) DO NOTHING""",
            [(grp, name(r["c"]), r["d"], r["n"], r["f"], r["e"]) for r in rows])
    return out


def prune(keep_days: int = 120) -> int:
    n = db.execute("DELETE FROM health_events WHERE at < now() - make_interval(days => %s)", (keep_days,))
    db.execute("DELETE FROM health_daily WHERE day < current_date - %s", (keep_days,))
    return n or 0
