"""Uptime: checks are counted per day, the page reads them, and the
heartbeat endpoint only takes a caller with the token."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import db
import health

G = "Pytest group"


@pytest.fixture(autouse=True)
def _clean():
    yield
    for t in ("health_daily", "health_latest", "health_events"):
        db.execute(f"DELETE FROM {t} WHERE grp LIKE 'Pytest%%'")


def test_checks_roll_up_by_day_and_keep_the_latest_state():
    health.record(G, "Feed A", "ok", 120)
    health.record(G, "Feed A", "fail", 30, "HTTP 503")
    health.record(G, "Feed A", "warn", detail="answered, but with no articles")
    day = db.one("SELECT * FROM health_daily WHERE grp=%s AND component='Feed A'", (G,))
    assert (day["checks"], day["fails"], day["warns"]) == (3, 1, 1)
    assert day["last_error"] == "answered, but with no articles"
    lt = db.one("SELECT * FROM health_latest WHERE grp=%s AND component='Feed A'", (G,))
    assert lt["state"] == "warn" and lt["last_ok"] and lt["last_fail"] and lt["streak"] == 1
    assert db.one("SELECT count(*) AS n FROM health_events WHERE grp=%s", (G,))["n"] == 2
    health.record(G, "Feed A", "nonsense")                    # an unknown state counts as a failure
    assert db.one("SELECT state FROM health_latest WHERE grp=%s", (G,))["state"] == "fail"


def test_record_never_raises(monkeypatch):
    monkeypatch.setattr(db, "execute", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    health.record(G, "x", "ok")                               # watching must not break the watched


def test_overview_colours_days_and_puts_problems_first():
    health.record(G, "Good", "ok")
    for _ in range(3):
        health.record(G, "Bad", "fail", detail="refused")
    health.record(G, "Shaky", "ok")
    health.record(G, "Shaky", "fail", detail="once")
    o = health.overview(days=7)
    g = next(x for x in o["groups"] if x["name"] == G)
    names = [c["name"] for c in g["components"]]
    assert names.index("Bad") < names.index("Good")
    by = {c["name"]: c for c in g["components"]}
    assert by["Bad"]["bars"][-1]["c"] == "fail" and by["Bad"]["uptime"] == 0
    assert by["Shaky"]["bars"][-1]["c"] == "fail" and by["Shaky"]["uptime"] == 50   # half failed: red
    assert by["Good"]["bars"][-1]["c"] == "ok" and by["Good"]["bars"][0]["c"] == "none"
    assert len(by["Good"]["bars"]) == 7 and g["counts"]["fail"] == 2


def test_a_part_not_checked_lately_is_not_shown_as_working():
    health.record(health.NEWS, "Pytest feed", "ok")
    db.execute("UPDATE health_latest SET at = now() - interval '8 hours' WHERE component='Pytest feed'")
    try:
        c = next(c for g in health.overview(7)["groups"] for c in g["components"] if c["name"] == "Pytest feed")
        assert c["state"] == "stale"
    finally:
        for t in ("health_daily", "health_latest", "health_events"):
            db.execute(f"DELETE FROM {t} WHERE component='Pytest feed'")


def test_model_failures_are_recorded(monkeypatch):
    from brain import llm

    seen = []
    monkeypatch.setattr(health, "record", lambda *a, **k: seen.append(a))
    monkeypatch.setattr(llm, "available", lambda spec: True)
    monkeypatch.setattr(llm, "_call_gemini", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429 Too Many Requests")))
    with pytest.raises(llm.ProviderError):
        llm.complete_json("gemini:pytest-model", system="s", user="u", schema={"type": "object"},
                          purpose="pytest", fallback="gemini:pytest-model")
    assert seen and seen[0][:3] == (health.MODELS, "Gemini · pytest-model", "fail")


def test_status_page_api_and_heartbeat(monkeypatch):
    from fastapi.testclient import TestClient

    from tests.test_core import _sign_in
    from web.app import app

    with TestClient(app) as client:
        assert client.get("/api/status", follow_redirects=False).status_code in (302, 303, 401, 403)  # owner only
        monkeypatch.delenv("MIA_STATUS_TOKEN", raising=False)
        assert client.post("/api/heartbeat", json={}).status_code == 401           # closed without a token
        monkeypatch.setenv("MIA_STATUS_TOKEN", "t0ken")
        h = {"authorization": "Bearer t0ken"}
        assert client.post("/api/heartbeat", json={"group": "Pytest agents", "component": "Parallax"},
                           headers={"authorization": "Bearer wrong"}).status_code == 401
        assert client.post("/api/heartbeat", json={"group": health.NEWS, "component": "x"}, headers=h).status_code == 400
        r = client.post("/api/heartbeat", json={"group": "Pytest agents", "component": "Parallax",
                                                "state": "fail", "detail": "run crashed", "ms": 12}, headers=h)
        assert r.json() == {"ok": True}
        from tests.test_core import TEST_USER
        from web import auth

        _sign_in(client)
        auth.set_admin(TEST_USER, True)
        client.post("/logout")
        _sign_in(client)                                   # the session carries the admin flag
        o = client.get("/api/status?days=7").json()
        g = next(x for x in o["groups"] if x["name"] == "Pytest agents")
        assert g["components"][0]["state"] == "fail" and g["components"][0]["detail"] == "run crashed"
        assert "Status" in client.get("/status").text and client.get("/status/system").status_code == 200
        auth.set_admin(TEST_USER, False)


def test_probe_records_the_site_and_freshness(monkeypatch):
    monkeypatch.setattr(health, "_http", lambda url, timeout=10: ("ok", 5.0, "HTTP 200"))
    monkeypatch.setattr(health, "_cert_days", lambda host: 40.0)
    seen = []
    monkeypatch.setattr(health, "record", lambda grp, comp, *a, **k: seen.append((grp, comp)))
    health.probe()
    names = {c for _, c in seen}
    assert {"Web app", "Public site", "HTTPS certificate", "Database", "Disk", "Scheduler",
            "News coming in", "Live prices", "Morning paper"} <= names


def test_data_pages_count_as_written_whatever_date_they_carry(monkeypatch):
    from datetime import date

    monkeypatch.setattr(health, "_http", lambda url, timeout=10: ("ok", 5.0, "HTTP 200"))
    monkeypatch.setattr(health, "_cert_days", lambda host: 40.0)
    seen = {}
    monkeypatch.setattr(health, "record", lambda grp, comp, state="ok", *a, **k: seen.__setitem__(comp, state))
    slugs = [f"pytest-{i}" for i in range(9)]
    for s in slugs:                                           # dated a day "early", as UTC does each morning
        db.execute("INSERT INTO data_notes (slug, as_of, body) VALUES (%s, %s, '{}')", (s, date(2000, 1, 1)))
    try:
        health.probe()
        assert seen["Data pages' read"] == "ok"
    finally:
        db.execute("DELETE FROM data_notes WHERE slug = ANY(%s)", (slugs,))


def test_gemini_learns_which_thinking_setting_a_model_takes(monkeypatch):
    import httpx

    from brain import llm

    sent = []

    def fake_post(url, params=None, json=None, timeout=None):
        sent.append(dict(json["generationConfig"].get("thinkingConfig") or {}))
        ok = "thinkingBudget" not in (json["generationConfig"].get("thinkingConfig") or {})
        req = httpx.Request("POST", url)
        body = {"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}], "usageMetadata": {}}
        return httpx.Response(200, json=body, request=req) if ok else \
            httpx.Response(400, json={"error": {"message": "invalid argument"}}, request=req)
    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm, "_THINKING", {})
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
    assert llm._call_gemini("lite-x", "s", "u", schema, 100)[0] == {"a": 1}
    assert sent == [{"thinkingBudget": 0}, {"thinkingLevel": "low"}]
    llm._call_gemini("lite-x", "s", "u", schema, 100)
    assert sent[-1] == {"thinkingLevel": "low"} and len(sent) == 3     # remembered: one call, not two


def test_provider_errors_carry_the_providers_reason():
    import httpx

    from brain import llm

    r = httpx.Response(400, text='{"error": "content_filter: violence"}', request=httpx.Request("POST", "https://x.test/v1"))
    with pytest.raises(httpx.HTTPStatusError, match="content_filter"):
        llm._check(r)


def test_listings_that_stopped_trading_are_rested(monkeypatch):
    import pandas as pd

    from ingest import equities

    db.execute("INSERT INTO securities (symbol, name, exchange) VALUES ('ZZLIVE.AX','Live','ASX'), ('ZZGONE.AX','Gone','ASX') ON CONFLICT DO NOTHING")
    idx = pd.to_datetime(["2026-12-21"])
    frame = pd.concat({"ZZLIVE.AX": pd.DataFrame({"Close": [1.5], "Volume": [10]}, index=idx),
                       "ZZGONE.AX": pd.DataFrame({"Close": [float("nan")], "Volume": [0]}, index=idx)}, axis=1)
    import yfinance
    monkeypatch.setattr(yfinance, "download", lambda *a, **k: frame)
    monkeypatch.setattr(equities, "_symbols", lambda *a, **k: ["ZZGONE.AX", "ZZLIVE.AX"])
    seen = []
    monkeypatch.setattr(health, "record", lambda *a, **k: seen.append((a, k)))
    try:
        equities.fetch_prices()
        assert db.one("SELECT 1 AS x FROM dead_listings WHERE symbol='ZZGONE.AX'")
        assert not db.one("SELECT 1 AS x FROM dead_listings WHERE symbol='ZZLIVE.AX'")
        assert seen[-1][0][:3] == (health.MARKET, "Stock universe · yfinance", "ok")
        assert "ZZGONE.AX" in seen[-1][1]["detail"]
    finally:
        db.execute("DELETE FROM security_prices WHERE symbol LIKE 'ZZ%%'")
        db.execute("DELETE FROM dead_listings WHERE symbol LIKE 'ZZ%%'")
        db.execute("DELETE FROM securities WHERE symbol LIKE 'ZZ%%'")


def test_parts_no_longer_used_leave_the_page():
    old = datetime.now(timezone.utc).date() - timedelta(days=20)
    db.execute("INSERT INTO health_daily (grp, component, day, checks) VALUES (%s, 'Old model', %s, 5)", (G, old))
    health.record(G, "Current", "ok")
    names = [c["name"] for g in health.overview(90)["groups"] if g["name"] == G for c in g["components"]]
    assert names == ["Current"]
