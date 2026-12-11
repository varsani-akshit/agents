"""The data tab: chart requests, transforms and saved dashboards."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import db

from signals import custom


def _fake(monkeypatch, rates=()):
    idx = pd.bdate_range(end="2026-12-10", periods=900)
    rng = np.random.default_rng(7)
    base = {"A": 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))),
            "B": 50 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))),
            "C": 4 + np.cumsum(rng.normal(0, 0.02, len(idx)))}
    monkeypatch.setattr(custom, "_series", lambda sid, days: pd.Series(base[sid], index=idx, name=sid) if sid in base else None)
    monkeypatch.setattr(custom, "_is_rate", lambda sid: sid in rates)
    monkeypatch.setattr(custom, "label", lambda sid: f"Series {sid}")


def test_requests_are_normalised_and_nonsense_refused():
    r = custom.normalise({"series": ["gold", "GOLD", " silver "], "transform": "drop table", "type": "pie"})
    assert r == {"series": ["GOLD", "SILVER"], "transform": "level", "type": "line", "period": "1y", "title": ""}
    assert custom.normalise({"series": ["A"], "type": "bar"})["transform"] == "performance"
    for bad in ({"series": []}, {"series": ["A"], "transform": "ratio"}, {"series": ["A", "B", "C"], "transform": "corr"},
                {"series": ["A"], "type": "scatter"}, {"series": ["A", "B"], "type": "heatmap"}):
        with pytest.raises(custom.BadRequest):
            custom.normalise(bad)


def test_transforms_compute_what_they_say(monkeypatch):
    _fake(monkeypatch, rates=("C",))
    reb = custom.build({"series": ["A", "C"], "transform": "rebased", "period": "1y"})
    assert reb["type"] == "line" and reb["markZero"]
    assert reb["series"][0]["data"][0] == 0 and reb["series"][1]["data"][0] == 0   # both start at zero
    ratio = custom.build({"series": ["A", "B"], "transform": "ratio"})
    assert ratio["series"][0]["name"] == "A/B" and ratio["title"] == "A to B ratio"
    corr = custom.build({"series": ["A", "B"], "transform": "corr", "period": "6m"})
    vals = [v for v in corr["series"][0]["data"] if v is not None]
    assert vals and all(-1 <= v <= 1 for v in vals)
    z = custom.build({"series": ["A"], "transform": "zscore"})
    assert max(abs(v) for v in z["series"][0]["data"] if v is not None) < 6
    perf = custom.build({"series": ["A", "B"], "type": "bar", "period": "3m"})
    assert perf["type"] == "bar_h" and sorted(perf["values"]) == perf["values"]
    heat = custom.build({"series": ["A", "B", "C"], "type": "heatmap"})
    assert len(heat["cells"]) == 9 and all(c[2] == 1 for c in heat["cells"] if c[0] == c[1])
    sc = custom.build({"series": ["A", "C"], "type": "scatter"})
    assert sc["type"] == "scatter" and len(sc["fit"]) == 2 and -1 <= sc["r"] <= 1
    dual = custom.build({"series": ["A", "C"]})                   # a price and a rate: an axis each
    assert dual["type"] == "dual_line" and dual["series"][1]["axis"] == 1


def test_missing_series_is_said_not_drawn(monkeypatch):
    _fake(monkeypatch)
    with pytest.raises(custom.BadRequest, match="ZZZ"):
        custom.build({"series": ["A", "ZZZ"], "transform": "ratio"})
    partial = custom.build({"series": ["A", "ZZZ"]})
    assert "no data for ZZZ" in partial["subtitle"]


def test_layouts_keep_only_what_a_card_can_hold():
    out = custom.clean_layout([
        {"req": {"series": ["gold"], "type": "line"}, "wide": 1},
        {"req": {"series": []}},                                    # unbuildable: dropped
        {"template": "fed_path"},
        "junk", {"other": 1},
    ])
    assert out == [{"req": {"series": ["GOLD"], "transform": "level", "type": "line", "period": "1y", "title": ""}, "wide": True},
                   {"template": "fed_path", "wide": False}]
    assert custom.clean_layout("not a list") == []


def test_dashboards_round_trip_through_the_api():
    from fastapi.testclient import TestClient

    from tests.test_core import _sign_in
    from web.app import app

    with TestClient(app) as client:
        _sign_in(client)
        r = client.get("/data")
        assert r.status_code == 200 and 'id="db-grid"' in r.text and "ALFRED_DATA" in r.text
        made = client.post("/api/dashboards", json={"name": "  Test   board ", "layout": [
            {"req": {"series": ["GOLD", "SILVER"], "transform": "ratio"}}]}).json()
        try:
            assert made["name"] == "Test board" and made["layout"][0]["req"]["transform"] == "ratio"
            upd = client.put(f"/api/dashboards/{made['id']}", json={"layout": [{"template": "x"}, {"req": {}}]}).json()
            assert upd["layout"] == [{"template": "x", "wide": False}]
            assert any(b["id"] == made["id"] for b in client.get("/api/dashboards").json())
            assert client.post("/api/chart/custom", json={"series": ["GOLD"], "transform": "ratio"}).status_code == 400
            cat = client.get("/api/series/catalogue").json()
            assert cat and {"id", "label", "group"} <= set(cat[0])
        finally:
            assert client.delete(f"/api/dashboards/{made['id']}").json() == {"deleted": True}
        assert client.delete(f"/api/dashboards/{made['id']}").status_code == 404


def test_alfreds_pages_build_and_their_read_is_kept(monkeypatch):
    from brain import router
    from signals import pages

    _fake(monkeypatch, rates=("C",))
    monkeypatch.setattr(pages, "PAGES", [{"slug": "zz-test", "title": "Test page", "kpis": ["A", "C", "NOPE"],
                                          "charts": [pages._c("a", ["A", "B"], "rebased", title="A and B"),
                                                     pages._c("bad", ["A"], "ratio", title="Broken")]}])
    monkeypatch.setattr(pages, "BY_SLUG", {"zz-test": pages.PAGES[0]})
    built = pages.page("zz-test")
    assert [k["symbol"] for k in built["kpis"]] == ["A", "C"] and built["kpis"][1]["unit"] == "bp"
    assert built["charts"][0]["spec"]["title"] == "A and B" and "error" in built["charts"][1]
    f = pages.facts(built["charts"][0]["spec"])
    assert {"first", "last", "high", "low"} <= set(f["A"])
    seen = {}

    def fake_json(role, **kw):
        seen["user"] = kw["user"]
        return {"overview": "One.\n\nTwo.", "charts": [{"id": "a", "read": "A leads."}, {"id": "ghost", "read": "x"}]}, "test"
    monkeypatch.setattr(router, "complete_json", fake_json)
    try:
        out = pages.write("zz-test", built)
        assert out["fresh"] and out["overview"] == "One.\n\nTwo." and out["charts"] == {"a": "A leads."}
        assert '"A"' in seen["user"] and "undervalued" in seen["user"]      # numbers given, judgement ruled out
        assert pages.refresh_all() == {"zz-test": "fresh"}
    finally:
        db.execute("DELETE FROM data_notes WHERE slug='zz-test'")


def test_every_standing_page_names_real_series():
    from signals import pages

    known = set(custom.FRED)
    known |= {r["symbol"] for r in db.query("SELECT symbol FROM instruments")}
    for p in pages.PAGES:
        for sym in p["kpis"]:
            assert sym in known, (p["slug"], sym)
        for c in p["charts"]:
            custom.normalise(c["req"])                                  # every request is well formed
            for sym in c["req"]["series"]:
                assert sym in known, (p["slug"], c["id"], sym)


def test_daily_closes_fill_from_live_prints_when_the_daily_feed_stops():
    from datetime import datetime, timedelta, timezone

    from signals import stats

    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    old = now - timedelta(days=20)
    db.execute("DELETE FROM prices WHERE symbol='ZZFEED'")
    db.execute("""INSERT INTO instruments (symbol, name, asset_class, source, source_id)
                  VALUES ('ZZFEED', 'Test feed', 'metal', 't', 't') ON CONFLICT DO NOTHING""")
    try:
        db.execute("INSERT INTO prices (symbol, ts, price, grain, source) VALUES ('ZZFEED', %s, 100, '1d', 't')", (old,))
        for d in (3, 2, 1):
            db.execute("INSERT INTO prices (symbol, ts, price, grain, source) VALUES ('ZZFEED', %s, %s, '15m', 't')",
                       (now - timedelta(days=d), 90 + d))
        s = stats.load_daily(["ZZFEED"], lookback_days=40)["ZZFEED"].dropna()
        assert s.iloc[0] == 100 and s.min() < 100                   # the stale daily price is not carried forward
    finally:
        db.execute("DELETE FROM prices WHERE symbol='ZZFEED'")
        db.execute("DELETE FROM instruments WHERE symbol='ZZFEED'")


def test_lbma_falls_back_to_futures_when_refused(monkeypatch):
    import httpx

    from ingest import prices

    class Refused:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url):
            raise httpx.HTTPError("403 Forbidden")
    calls = []
    monkeypatch.setattr(prices.httpx, "Client", Refused)
    monkeypatch.setattr(prices, "fetch_yfinance", lambda inst, period, interval: calls.append((inst, period)) or 5)
    assert prices.fetch_lbma([{"symbol": "GOLD", "source_id": "XAU"}], days=45) == 5
    assert calls == [([{"symbol": "GOLD", "source_id": "GC=F"}], "6mo")]


def test_the_data_page_api_serves_alfreds_pages():
    from fastapi.testclient import TestClient

    from tests.test_core import _sign_in
    from web.app import app

    with TestClient(app) as client:
        _sign_in(client)
        assert '"pages"' in client.get("/data").text
        pg = client.get("/api/data/page/rates").json()
        assert pg["title"] == "Rates and the Fed" and pg["charts"] and "read" in pg
        assert client.get("/api/data/page/nope").status_code == 404
        assert client.post("/api/data/page/nope/read").status_code == 404


def test_market_relations_feed_the_editor():
    from signals import pages

    rel = pages.relations()
    assert rel and all(r["title"] and r["facts"] for r in rel)
    assert any("last 3 months" in r["title"] for r in rel)
