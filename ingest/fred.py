"""FRED macro series ingestion — yields, balance sheet, M2, debt, RRP, breakevens."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

import httpx

import config
import db
from ingest.prices import load_fred_ids, load_universe

log = logging.getLogger("mia.fred")
_BASE = "https://api.stlouisfed.org/fred/series/observations"


# How long FRED may go without updating a series before it counts as stale,
# by frequency code. Judged on FRED's own last_updated, not on the latest
# observation: monthly figures like PCE or Case-Shiller always trail by one to
# three months, while a discontinued series simply stops being updated. The
# allowances cover the publishers' calendars (weekly M2 is released monthly).
STALE_DAYS = {"D": 10, "W": 40, "BW": 45, "M": 45, "Q": 120, "SA": 220, "A": 400}
_META: dict[str, tuple[float, dict]] = {}    # series id -> (fetched at, FRED's series record)
_META_TTL = 6 * 3600


def _labels() -> dict[str, str]:
    """Every series Alfred downloads, with the name the config gives it."""
    out = dict(load_fred_ids())
    try:
        import data

        out.update(data.conf().get("macro", {}).get("fred") or {})
    except Exception:  # noqa: BLE001 - names are a nicety
        pass
    return out


def _name(series_id: str) -> str:
    label = _labels().get(series_id)
    return f"{label} ({series_id})" if label else series_id


def _meta(series_id: str) -> dict | None:
    """FRED's record for a series: frequency and when FRED last updated it."""
    import time

    hit = _META.get(series_id)
    if hit and time.time() - hit[0] < _META_TTL:
        return hit[1]
    try:
        r = httpx.get("https://api.stlouisfed.org/fred/series", timeout=20,
                      params={"series_id": series_id, "api_key": config.FRED_API_KEY, "file_type": "json"})
        r.raise_for_status()
        rec = r.json()["seriess"][0]
    except Exception as exc:  # noqa: BLE001
        log.info("FRED record for %s unavailable: %s", series_id, exc)
        return None
    _META[series_id] = (time.time(), rec)
    time.sleep(0.3)          # two calls a series; FRED allows 120 a minute
    return rec


def _updated(rec: dict) -> datetime | None:
    """'2026-11-24 12:01:59-06' as an aware datetime."""
    raw = (rec.get("last_updated") or "").strip()
    try:
        if len(raw) >= 3 and raw[-3] in "+-" and raw[-3:].lstrip("+-").isdigit():
            raw += ":00"
        return datetime.fromisoformat(raw.replace(" ", "T"))
    except ValueError:
        return None


def _watch(series_id: str, rows: list[tuple], ms: float) -> None:
    """Record how one download went, and whether FRED still updates the series."""
    import health

    name = _name(series_id)
    last = max((r[1] for r in rows), default=None)
    if last is None:
        row = latest(series_id)
        last = row["ts"] if row else None
    if last is None:
        health.record(health.ECON, name, "fail", ms, "FRED answered, but there is no data for this series")
        return
    rec = _meta(series_id) or {}
    word = (rec.get("frequency") or "").lower()
    detail = f"latest value {last:%d %b %Y}" + (f" ({word})" if word else "")
    upd = _updated(rec)
    limit = STALE_DAYS.get((rec.get("frequency_short") or "").strip().upper())
    if upd:
        age = (datetime.now(timezone.utc) - upd).days
        detail += f", FRED updated it {upd:%d %b}"
        if limit and age > limit:
            health.record(health.ECON, name, "warn", ms, f"{detail}: no update in {age} days, may be discontinued")
            return
    health.record(health.ECON, name, "ok", ms, detail)


def fetch_series(series_id: str, start: date | None = None) -> list[tuple]:
    import time

    import health

    t0 = time.monotonic()
    if not config.FRED_API_KEY:
        log.warning("no FRED_API_KEY; skipping %s", series_id)
        health.record(health.ECON, _name(series_id), "fail", detail="FRED_API_KEY is not set")
        return []
    params = {
        "series_id": series_id,
        "api_key": config.FRED_API_KEY,
        "file_type": "json",
        "sort_order": "asc",
    }
    if start:
        params["observation_start"] = start.isoformat()
    try:
        with httpx.Client(timeout=30) as client:
            r = client.get(_BASE, params=params)
            if r.status_code >= 400:
                # FRED says why in the body ("The series does not exist.").
                try:
                    why = r.json().get("error_message") or r.text
                except ValueError:
                    why = r.text
                raise RuntimeError(f"HTTP {r.status_code}: {why.strip()[:200]}")
            obs = r.json().get("observations", [])
    except Exception as exc:  # noqa: BLE001
        log.warning("FRED %s failed: %s", series_id, exc)
        health.record(health.ECON, _name(series_id), "fail",
                      (time.monotonic() - t0) * 1000, str(exc)[:240] if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {str(exc)[:240]}")
        return []
    rows = []
    for o in obs:
        v = o.get("value")
        if v in (None, "", "."):
            continue
        try:
            rows.append((series_id, date.fromisoformat(o["date"]), float(v)))
        except (ValueError, KeyError):
            continue
    _watch(series_id, rows, (time.monotonic() - t0) * 1000)
    return rows


def store(rows: list[tuple]) -> int:
    return db.executemany(
        """INSERT INTO fred_series (series_id, ts, value) VALUES (%s,%s,%s)
           ON CONFLICT (series_id, ts) DO UPDATE SET value=EXCLUDED.value""",
        rows,
    )


def _mirror_rate_instruments() -> int:
    """Some instruments (US2Y) have FRED as their price source — mirror into prices."""
    mirrored = 0
    for inst in load_universe():
        if inst.get("source") != "fred":
            continue
        sid = str(inst["source_id"])
        rows = db.query(
            "SELECT ts, value FROM fred_series WHERE series_id=%s ORDER BY ts", (sid,)
        )
        payload = [
            (
                inst["symbol"],
                datetime.combine(r["ts"], datetime.min.time(), tzinfo=timezone.utc),
                float(r["value"]),
                None,
                None,
                None,
                None,
                "1d",
                "fred",
            )
            for r in rows
            if r["value"] and r["value"] > 0
        ]
        import health

        health.record(health.MARKET, f"{inst['symbol']} · fred", "ok" if payload else "fail",
                      detail=f"latest {payload[-1][1]:%d %b %Y} from {sid}" if payload else f"no {sid} values to mirror")
        mirrored += db.executemany(
            """INSERT INTO prices (symbol,ts,price,open,high,low,volume,grain,source)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (symbol,ts,grain) DO UPDATE SET price=EXCLUDED.price""",
            payload,
        )
    return mirrored


def sync(lookback_days: int = 900) -> dict:
    start = date.today() - timedelta(days=lookback_days)
    ids = load_fred_ids()
    total = 0
    fetched = {}
    for sid in ids:
        rows = fetch_series(sid, start)
        n = store(rows)
        fetched[sid] = len(rows)
        total += n
    mirrored = _mirror_rate_instruments()
    return {"series": len(ids), "rows": total, "mirrored_price_rows": mirrored,
            "per_series": fetched}


def latest(series_id: str) -> dict | None:
    return db.one(
        "SELECT ts, value FROM fred_series WHERE series_id=%s ORDER BY ts DESC LIMIT 1",
        (series_id,),
    )
