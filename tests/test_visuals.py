"""The paper's visuals: the checks decide, not the model."""
from __future__ import annotations

from paper import visuals

STORY = ("The Fed raised its rate by 0.25 points to 4.25%. Inflation was 3.1% in November, "
         "against 2.9% in October. The S&P 500 fell 2.9% and $1.5tn of value was erased.")


def test_number_cards_use_only_numbers_in_the_story():
    assert visuals.check({"kind": "number", "title": "Rate", "value": "4.25%"}, STORY)
    assert visuals.check({"kind": "number", "title": "Wipeout", "value": "$1.5tn"}, STORY)
    assert visuals.check({"kind": "number", "title": "Made up", "value": "5.5%"}, STORY) is None
    assert visuals.check({"kind": "number", "title": "No value"}, STORY) is None


def test_compare_cards_drop_invented_figures_and_mixed_units():
    v = {"kind": "compare", "title": "Inflation", "items": [
        {"label": "November", "value": 3.1, "unit": "%"},
        {"label": "October", "value": 2.9, "unit": "%"},
        {"label": "Invented", "value": 7.7, "unit": "%"},
        {"label": "Points", "value": 0.25, "unit": "pts"}]}
    out = visuals.check(v, STORY)
    assert [i["label"] for i in out["items"]] == ["November", "October"]
    one = {"kind": "compare", "title": "x", "items": [{"label": "a", "value": 3.1, "unit": "%"}]}
    assert visuals.check(one, STORY) is None                     # a comparison needs two


def test_explainer_cards_need_their_shape():
    chain = {"kind": "chain", "title": "c", "steps": [{"label": "a"}, {"label": "b"}]}
    assert visuals.check(chain, STORY) is None
    chain["steps"].append({"label": "c", "detail": "d"})
    assert len(visuals.check(chain, STORY)["steps"]) == 3
    assert visuals.check({"kind": "scenarios", "title": "s", "rows": [{"name": "a", "what": "b"}]}, STORY) is None
    assert visuals.check({"kind": "chart", "title": "not a card"}, STORY) is None


def test_simulations_must_print_ordered_percentiles():
    good = {"x": ["M1", "M2", "M3"], "p05": [1, 1, 1], "p25": [2, 2, 2], "p50": [3, 3, 3],
            "p75": [4, 4, 4], "p95": [5, 5, 5], "unit": "%", "note": "GBM on 5y vol"}
    spec = visuals.fan_spec("v1", good, "Path", "")
    assert spec["type"] == "line" and len(spec["series"]) == 5 and spec["x"] == ["M1", "M2", "M3"]
    assert visuals.fan_spec("v1", {**good, "p50": [3, 9, 3]}, "Path", "") is None      # out of order
    assert visuals.fan_spec("v1", {**good, "p95": [5, 5]}, "Path", "") is None         # ragged
    assert visuals.fan_spec("v1", {**good, "p05": [1, float("nan"), 1]}, "Path", "") is None
    assert visuals.fan_spec("v1", {**good, "x": [1e9, 2e9, 3e9]}, "Path", "")["x"] == ["1bn", "2bn", "3bn"]


def test_figures_need_a_source_for_every_number():
    items = [{"label": "China", "value": 30, "source": "https://ustr.gov/a"},
             {"label": "India", "value": 25, "source": "https://ustr.gov/b"},
             {"label": "EU", "value": 15, "source": "https://www.reuters.com/c"},
             {"label": "Unsourced", "value": 99}]
    spec = visuals.figures_spec("v2", items, "Tariffs", "%", "")
    assert spec["categories"] == ["EU", "India", "China"] and "Unsourced" not in spec["categories"]
    assert "reuters.com" in spec["subtitle"] and "ustr.gov" in spec["subtitle"]
    assert visuals.figures_spec("v2", items[:2], "Tariffs", "%", "") is None


def test_build_keeps_what_passes_and_drops_the_rest(monkeypatch):
    stories = [{"headline": "Fed hikes", "body": STORY}, {"headline": "Quiet", "body": "Nothing numeric."}]
    plan = {"stories": [
        {"ref": "s0", "visuals": [{"kind": "number", "title": "Rate", "value": "4.25%"},
                                  {"kind": "number", "title": "Invented", "value": "9.9%"},
                                  {"kind": "chain", "title": "Why", "steps": [{"label": "a"}, {"label": "b"}, {"label": "c"}]}]},
        {"ref": "s1", "visuals": [{"kind": "image", "title": "x", "prompt": "y"}]}],
        "markets_close": "Gold rose."}
    monkeypatch.setattr(visuals, "plan", lambda *a, **k: plan)
    monkeypatch.setattr(visuals, "markets_close", lambda: [])
    monkeypatch.setattr(visuals, "images_left", lambda: 0)        # no image budget: none is made
    out = visuals.build(stories)
    kinds = [out["visuals"][k]["kind"] for k in stories[0]["visuals"]]
    assert kinds == ["number", "chain"] and stories[1]["visuals"] == []
    assert out["close_note"] == "Gold rose."


def test_figures_only_keep_numbers_from_pages_actually_searched(monkeypatch):
    from brain import agent_gemini

    reply = ('{"items": [{"label": "China", "value": 30, "source": "https://ustr.gov/a"},'
             '{"label": "India", "value": 25, "source": "https://www.reuters.com/b"},'
             '{"label": "EU", "value": 15, "source": "https://ustr.gov/c"},'
             '{"label": "Made up", "value": 99, "source": "https://nowhere.example/x"}], "unit": "%"}')
    v = {"kind": "figures", "question": "Tariff rates?", "title": "Tariffs"}
    monkeypatch.setattr(agent_gemini, "run_agent", lambda **k: {"text": reply, "citations": []})
    assert visuals._figures("v1", v) is None                       # no search, no figures
    monkeypatch.setattr(agent_gemini, "run_agent", lambda **k: {"text": reply, "citations": [
        {"url": "https://vertexaisearch.cloud.google.com/r1", "title": "ustr.gov"},
        {"url": "https://vertexaisearch.cloud.google.com/r2", "title": "reuters.com"}]})
    spec = visuals._figures("v1", v)
    assert spec and "Made up" not in spec["categories"] and len(spec["categories"]) == 3
