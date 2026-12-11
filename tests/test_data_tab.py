"""The data tab: chart requests, transforms and saved dashboards."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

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
