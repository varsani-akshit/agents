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


def test_fred_downloads_are_watched_per_series(monkeypatch):
    from datetime import date

    import httpx

    from ingest import fred

    seen = []
    monkeypatch.setattr(health, "record", lambda grp, comp, state="ok", ms=None, detail=None: seen.append((grp, comp, state, detail)))
    monkeypatch.setattr(fred.config, "FRED_API_KEY", "k")
    monkeypatch.setattr(fred, "_labels", lambda: {"DGSX": "Test yield", "QX": "Test quarterly"})
    import time as _t

    fresh = lambda days, f, word: (_t.time(), {"frequency_short": f, "frequency": word,  # noqa: E731
        "last_updated": (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S-06")})
    monkeypatch.setattr(fred, "_META", {"DGSX": fresh(1, "D", "Daily"), "QX": fresh(30, "Q", "Quarterly"),
                                        "OLDX": fresh(60, "D", "Daily")})
    today = date.today()

    class Client:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, params=None):
            sid = params["series_id"]
            req = httpx.Request("GET", url)
            if sid == "BADX":
                return httpx.Response(400, text="Bad Request. The series does not exist.", request=req)
            when = {"DGSX": today - timedelta(days=3), "QX": today - timedelta(days=120),
                    "OLDX": today - timedelta(days=40)}[sid]
            return httpx.Response(200, json={"observations": [{"date": when.isoformat(), "value": "4.1"},
                                                              {"date": when.isoformat(), "value": "."}]}, request=req)
    monkeypatch.setattr(fred.httpx, "Client", Client)
    assert len(fred.fetch_series("DGSX")) == 1                       # the "." placeholder is skipped
    fred.fetch_series("QX")
    fred.fetch_series("OLDX")
    assert fred.fetch_series("BADX") == []
    by = {c: (g, s, d) for g, c, s, d in seen}
    assert by["Test yield (DGSX)"][:2] == (health.ECON, "ok") and "(daily)" in by["Test yield (DGSX)"][2]
    assert by["Test quarterly (QX)"][1] == "ok"         # data months old is normal when FRED still updates it
    assert by["OLDX"][1] == "warn" and "may be discontinued" in by["OLDX"][2]
    assert by["BADX"][1] == "fail" and "does not exist" in by["BADX"][2]
    monkeypatch.setattr(fred.config, "FRED_API_KEY", "")
    fred.fetch_series("DGSX")
    assert seen[-1][2:] == ("fail", "FRED_API_KEY is not set")


def test_a_cut_off_reply_keeps_its_complete_items():
    from brain import llm

    cut = '{"items": [{"id": 1, "summary": "Oil \\"fell\\" {sharply}"}, {"id": 2, "summary": "Gold [rose]"}, {"id": 3, "summ'
    got = llm._extract_json(cut)
    assert isinstance(got, llm.Salvaged) and got == {"items": [{"id": 1, "summary": 'Oil "fell" {sharply}'},
                                                               {"id": 2, "summary": "Gold [rose]"}]} and got.kept == 2
    assert llm._extract_json('{"items": [{"summary": "one\ntwo"}]}') == {"items": [{"summary": "one\ntwo"}]}
    for hopeless in ('{"items": [{"id": 1, "su', "not json", "[1, 2", '{"a": 1, "b": "x'):
        with pytest.raises(Exception):
            llm._extract_json(hopeless)


def test_cut_off_replies_are_kept_only_when_whole_enough(monkeypatch):
    from brain import llm

    seen = []
    monkeypatch.setattr(health, "record", lambda *a, **k: seen.append(a))
    monkeypatch.setattr(llm, "available", lambda spec: True)
    monkeypatch.setattr(llm, "spend", type("S", (), {"owner": staticmethod(lambda: None)}))
    monkeypatch.setattr(llm.db, "execute", lambda *a, **k: 1)
    reply = {"text": ""}

    def fake_azure(model, system, user, schema, max_tokens):
        return llm._extract_json(reply["text"]), 10, 10
    monkeypatch.setattr(llm, "_call_azure_json", fake_azure)
    items = {"type": "object", "properties": {"items": {"type": "array"}}, "required": ["items"]}
    reply["text"] = '{"items": [{"id": 1}, {"id": 2}, {"id'
    out = llm.complete_json("azure:llama", system="s", user="u", schema=items, purpose="classify", fallback="azure:llama")
    assert out == {"items": [{"id": 1}, {"id": 2}]}
    assert seen[-1][2] == "warn"                                    # degraded, not failed: the batch was kept
    paper = {"type": "object", "properties": {"stories": {"type": "array"}, "briefs": {"type": "array"}},
             "required": ["stories", "briefs"]}
    reply["text"] = '{"stories": [{"id": 1}, {"id": 2}, {"i'
    with pytest.raises(llm.ProviderError, match="briefs"):        # a section missing its briefs is retried
        llm.complete_json("azure:llama", system="s", user="u", schema=paper, purpose="desk", fallback="azure:llama")


def test_azure_says_why_a_reply_was_unreadable(monkeypatch):
    import httpx

    from brain import llm

    def fake_post(url, headers=None, json=None, timeout=None):
        body = {"choices": [{"message": {"content": "{\"items\": [{\"id\": 1, \"su"}, "finish_reason": "content_filter"}],
                "usage": {}}
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))
    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm, "_azure_base", lambda model: ("https://x.test/v1", {}))
    with pytest.raises(llm.ProviderError, match="finish_reason content_filter"):
        llm._call_azure_json("Llama", "s", "u", {"type": "object"}, 100)


def test_a_refusal_or_a_stall_moves_to_the_next_model(monkeypatch):
    from brain import llm, router

    tried = []

    def fake(spec, **kw):
        tried.append(spec)
        if spec == "azure:a":
            raise llm.ProviderError("HTTP 400: The response was filtered due to the prompt triggering the content management policy")
        if spec == "azure:b":
            raise llm.ProviderError("The read operation timed out")
        return {"ok": 1}
    monkeypatch.setattr(router.llm, "complete_json", fake)
    monkeypatch.setattr(router, "chain_for", lambda role, premium_site=None: ["azure:a", "azure:b", "gemini:c"])
    assert router.complete_json("judge", system="s", user="u", schema={}, purpose="t") == ({"ok": 1}, "gemini:c")
    assert tried == ["azure:a", "azure:b", "gemini:c"]                 # one try each, no hopeless repeats
    assert router._same_again(llm.ProviderError("HTTP 429 Too Many Requests"))   # a rate limit is worth a second go


def test_long_azure_writes_are_streamed(monkeypatch):
    import httpx

    from brain import llm

    events = ['data: {"choices":[{"delta":{"content":"{\\"items\\": [1, "}}]}',
              'data: {"choices":[{"delta":{"content":"2]}"},"finish_reason":"stop"}]}',
              'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":9}}', "data: [DONE]"]

    class Stream:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def iter_lines(self): return iter(events)
    calls = []
    monkeypatch.setattr(llm.httpx, "stream", lambda method, url, **k: calls.append(k["json"]) or Stream())
    monkeypatch.setattr(llm, "_azure_base", lambda model: ("https://x.test/v1", {}))
    out, i, o = llm._call_azure_json("gpt-5.5", "s", "u", {"type": "object"}, 20000)
    assert out == {"items": [1, 2]} and (i, o) == (7, 9) and calls[0]["stream"] is True


def test_a_feed_with_a_failed_part_is_degraded(monkeypatch):
    import data

    seen = []
    monkeypatch.setattr(health, "record", lambda grp, comp, state="ok", ms=None, detail=None: seen.append((state, detail)))
    monkeypatch.setattr(data, "record", lambda *a, **k: None)
    data.run("pytest-macro", lambda: {"rows": 50, "gpr_error": "xlrd too old"})
    assert seen[-1][0] == "warn" and "gpr failed: xlrd too old" in seen[-1][1]
    data.run("pytest-macro", lambda: {"rows": 50, "gpr_error": None})
    assert seen[-1] == ("ok", "50 rows")
