"""The newspaper: the parts decided by code, not by a model."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import db


def _t(i, section, score, regions=()):
    return {"id": i, "title": f"story {i}", "section": section, "score": score,
            "regions": list(regions), "summary": f"summary {i}"}


def test_layout_keeps_the_front_page_varied_and_ordered():
    from paper import rank

    ranked = [_t(1, "money", 9), _t(2, "money", 8.5), _t(3, "money", 8), _t(4, "world", 7),
              _t(5, "tech", 6), _t(6, "money", 5), _t(7, "planet", 2.6), _t(8, "planet", 1)]
    lay = rank.layout(ranked, front_n=4)
    assert [r["id"] for r in lay["front"]] == [1, 2, 4, 5]     # at most two from one section
    assert [r["id"] for r in lay["sections"]["money"]["stories"]] == [3, 6]
    assert [r["id"] for r in lay["briefing"]] == [7]            # below the section bar, above the floor
    placed = [r["id"] for r in lay["front"]] + [r["id"] for s in lay["sections"].values()
                                                for r in s["stories"] + s["briefs"]]
    assert len(placed) == len(set(placed))


def test_deadline_is_0725_melbourne_or_fifty_minutes_for_a_manual_run():
    from paper import edition

    morning = datetime(2026, 12, 11, 6, 30, tzinfo=edition.MELBOURNE)
    d = edition._deadline(morning.astimezone(timezone.utc))
    assert (d.hour, d.minute) == (7, 25)
    noon = datetime(2026, 12, 11, 12, 0, tzinfo=edition.MELBOURNE)
    d = edition._deadline(noon.astimezone(timezone.utc))
    assert abs((d - noon).total_seconds() - 50 * 60) < 2


def test_forecast_odds_are_normalised_revised_and_scored():
    from paper import forecasts

    fid = forecasts.add({"question": "pytest: will X happen?", "resolve_by": "2027-01-31",
                         "scenarios": [{"name": "yes", "p": 3, "signposts": ["a", "b"]},
                                       {"name": "no", "p": 1, "signposts": ["c"]}]}, None)
    try:
        row = db.one("SELECT scenarios FROM forecasts WHERE id=%s", (fid,))
        assert [s["p"] for s in row["scenarios"]] == [0.75, 0.25]
        # Renaming a scenario is refused: odds may move, the question may not.
        assert not forecasts.update({"id": fid, "scenarios": [{"name": "maybe", "p": 1}]})
        assert forecasts.update({"id": fid, "scenarios": [{"name": "yes", "p": 0.6},
                                                          {"name": "no", "p": 0.4}], "why": "t"})
        brier = forecasts.resolve({"id": fid, "outcome": "yes", "why": "it did"})
        assert brier == round((0.6 - 1) ** 2 + 0.4 ** 2, 4)
        assert db.one("SELECT status FROM forecasts WHERE id=%s", (fid,))["status"] == "resolved"
        assert forecasts.resolve({"id": fid, "outcome": "yes"}) is None   # only once
    finally:
        db.execute("DELETE FROM forecasts WHERE id=%s", (fid,))


def test_a_forecast_needs_two_scenarios():
    from paper import forecasts

    assert forecasts.add({"question": "q", "scenarios": [{"name": "only", "p": 1}]}, None) is None


def test_judge_agreement_rules():
    from brain import judge

    yn, ch = judge.yesno("x"), judge.choice("x", {"a": "", "b": ""})
    sc = judge.scale("x", ["0", "1", "2", "3", "4"])
    assert judge.agrees(yn, {"p": 0.7}, {"p": 0.9}) and not judge.agrees(yn, {"p": 0.4}, {"p": 0.6})
    assert judge.agrees(ch, {"choice": "a"}, {"choice": "a"}) and not judge.agrees(ch, {"choice": "a"}, {"choice": "b"})
    assert judge.agrees(sc, {"index": 2}, {"index": 3}) and not judge.agrees(sc, {"index": 0}, {"index": 3})


def _edition() -> int:
    payload = {
        "title": "Pytest paper", "standfirst": "Two sentences. About tests.",
        "front": [{"thread_id": None, "headline": "Lead story", "standfirst": "Why read",
                   "body": "First paragraph.\n\nSecond.", "why_it_matters": "Because.",
                   "what_next": "Watch."}],
        "sections": {"money": {"title": "Money and debt", "stories": [
            {"thread_id": None, "headline": "Rates", "standfirst": "s", "body": "b",
             "why_it_matters": "w", "what_next": "n"}], "briefs": [{"thread_id": 1, "line": "A brief."}]}},
        "briefing": [], "connections": [{"title": "Link", "thread_ids": [], "body": "x", "evidence": "e"}],
        "big_picture": {"title": "Debt cycles", "body": "Lesson."}, "watch": [{"when": "Tue", "what": "CPI", "why": "inflation"}],
        "charts": {}, "thread_titles": {}, "regions": {}, "meta": {"errors": []},
        "futures": {"new": [], "record": {"open": 0, "resolved": 0, "brier": None}},
    }
    return db.one("""INSERT INTO editions (edition_date, title, payload, status)
                     VALUES (%s, %s, %s, 'test') RETURNING id""",
                  (date(2026, 12, 11), "Pytest paper", json.dumps(payload)))["id"]


def test_the_paper_renders_for_page_and_email():
    from paper import render

    eid = _edition()
    try:
        m = render.model(render.load(eid))
        assert m["title"] == "Pytest paper" and m["front"][0]["body_html"].startswith("<p>")
        assert [s["key"] for s in m["sections"]] == ["money"]
        html = render.email_html(m)
        assert "Lead story" in html and "Connections" in html and "The big picture" in html
        assert "<style" not in html                    # inline only: mail clients drop style blocks
        assert "Read the paper" in render.email_text(m)
    finally:
        db.execute("DELETE FROM editions WHERE id=%s", (eid,))


def test_the_paper_page_and_its_side_panel():
    from fastapi.testclient import TestClient

    from tests.test_core import _sign_in
    from web.app import app

    eid = _edition()
    try:
        with TestClient(app) as client:
            _sign_in(client)
            r = client.get(f"/paper/{eid}")
            assert r.status_code == 200
            assert "Lead story" in r.text and 'id="askform"' in r.text and "Ask about this story" in r.text
            assert client.post("/api/paper/read", json={"edition": eid, "event": "open"}).json()["ok"]
            assert client.post("/api/paper/ask", json={"question": " "}).status_code == 400
    finally:
        db.execute("DELETE FROM reads WHERE edition_id=%s", (eid,))
        db.execute("DELETE FROM editions WHERE id=%s", (eid,))


def test_contributions_need_the_token(monkeypatch):
    from fastapi.testclient import TestClient

    from web.app import app

    client = TestClient(app)
    body = {"kind": "column", "title": "pytest column", "body": "x" * 300}
    monkeypatch.delenv("MIA_CONTRIBUTION_TOKEN", raising=False)
    assert client.post("/api/paper/contribution", json=body).status_code == 401   # closed with no token set
    monkeypatch.setenv("MIA_CONTRIBUTION_TOKEN", "t0ken-for-tests")
    assert client.post("/api/paper/contribution", json=body,
                       headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/api/paper/contribution", json={**body, "body": "short"},
                       headers={"Authorization": "Bearer t0ken-for-tests"}).status_code == 400
    r = client.post("/api/paper/contribution", json=body,
                    headers={"Authorization": "Bearer t0ken-for-tests"})
    assert r.status_code == 200 and r.json()["ok"]
    db.execute("DELETE FROM contributions WHERE id=%s", (r.json()["id"],))


def test_every_version_of_a_morning_is_kept():
    from paper import render

    ids = [db.one("""INSERT INTO editions (edition_date, title, payload, status, version, trigger)
                     VALUES ('2030-01-01', %s, '{}', 'published', %s, %s) RETURNING id""",
                  (f"v{v}", v, t))["id"] for v, t in ((1, "schedule"), (2, "manual"))]
    try:
        m = render.model(render.load(ids[1]))
        assert m["version"] == 2
        assert [v["version"] for v in m["versions"]] == [1, 2]
        assert render.model(render.load(ids[0]))["title"] == "v1"      # the earlier one is still readable
    finally:
        db.execute("DELETE FROM editions WHERE id = ANY(%s)", (ids,))


# ───────────────────────────── the knowledge map ─────────────────────────────
def _vecs(n_topics=6, per=(3, 9), seed=1, noise=4):
    import numpy as np

    rng = np.random.default_rng(seed)
    fam = [rng.normal(size=1024) for _ in range(3)]
    X = []
    for t in range(n_topics):
        c = fam[t % 3] + rng.normal(size=1024) * 0.9
        X += [c + rng.normal(size=1024) * 0.55 for _ in range(rng.integers(*per))]
    X += [rng.normal(size=1024) for _ in range(noise)]
    return np.array(X, dtype=np.float32)


def test_the_map_clusters_itself_within_its_rules():
    import numpy as np

    from paper import knowledge as k

    X = k._unit(_vecs())
    labels, pool = k.topics_of(X, np.ones(len(X)))
    sizes = np.bincount(labels)
    real = [t for t in range(len(sizes)) if t != pool]
    assert len(real) == 6                                   # found the six topics, not more
    assert min(sizes[t] for t in real) >= k.MIN_TOPIC       # and none is tiny
    assert pool >= 0 and sizes[pool] == 4                   # noise waits in the Emerging pool
    doms = k.domains_of(k._centres(X, labels, len(sizes)), sizes, skip=pool)
    n = doms.max() + 1
    assert 1 <= n <= k.MAX_DOMAINS and doms[pool] == -1
    assert all((doms == d).sum() >= k.MIN_DOMAIN for d in range(n)) or n == 1


def test_memory_operations_and_ageing():
    import numpy as np

    from paper import knowledge as k

    rng = np.random.default_rng(3)
    base = rng.normal(size=1024)

    def d(claim, op="add", other=None, conf=0.6, kind="data", vec=None):
        return {"claim": claim, "why": "w", "kind": kind, "shelf": k.TYPES[kind][2], "section": "money",
                "countries": ["US"], "thread": None, "confidence": conf, "sources": [], "op": op, "other": other,
                "vec": base + rng.normal(size=1024) * 0.01 if vec is None else vec}

    made = []
    try:
        assert k.apply(d("pytest: the rate is 4.25%")) == "added"
        a = db.one("SELECT id FROM k_insights WHERE claim=%s", ("pytest: the rate is 4.25%",))["id"]
        made.append(a)
        assert k.apply(d("same", op="confirm", other=a)) == "confirmed"
        assert db.one("SELECT confirmations FROM k_insights WHERE id=%s", (a,))["confirmations"] == 2
        assert k.apply(d("pytest: the rate is 4.50%", op="update", other=a)) == "updated"
        b = db.one("SELECT id FROM k_insights WHERE claim=%s", ("pytest: the rate is 4.50%",))["id"]
        made.append(b)
        old = db.one("SELECT status, superseded_by FROM k_insights WHERE id=%s", (a,))
        assert old == {"status": "superseded", "superseded_by": b}
        assert k.insight(b)["history"][0]["id"] == a                   # what it replaced is kept
        assert k.apply(d("pytest: the rate is 3%", op="contradict", other=b, conf=0.6)) == "contested"
        c = db.one("SELECT id FROM k_insights WHERE claim=%s", ("pytest: the rate is 3%",))["id"]
        made.append(c)
        assert db.one("SELECT status FROM k_insights WHERE id=%s", (b,))["status"] == "contested"
        # An event ages out in two weeks; a structural fact does not.
        assert k.apply(d("pytest: an event", kind="event")) == "added"
        assert k.apply(d("pytest: a structure", kind="structure")) == "added"
        ev, st = (db.one("SELECT id FROM k_insights WHERE claim=%s", (x,))["id"] for x in ("pytest: an event", "pytest: a structure"))
        made += [ev, st]
        db.execute("UPDATE k_insights SET last_confirmed = now() - interval '20 days' WHERE id = ANY(%s)", ([ev, st, c, b],))
        k.retire()
        status = {r["id"]: r["status"] for r in db.query("SELECT id, status FROM k_insights WHERE id = ANY(%s)", (made,))}
        assert status[ev] == "retired" and status[st] == "live"
        assert status[c] == "retired" and status[b] == "retired"      # contested and never settled
    finally:
        db.execute("DELETE FROM k_insights WHERE id = ANY(%s)", (made,))


def test_the_knowledge_map_page_and_api():
    from fastapi.testclient import TestClient

    from tests.test_core import _sign_in
    from web.app import app

    with TestClient(app) as client:
        _sign_in(client)
        r = client.get("/map")
        assert r.status_code == 200 and 'id="km-filters"' in r.text and 'id="legend"' in r.text
        assert "What Alfred knows" not in r.text               # no root node, no explainer clutter
        tree = client.get("/api/mind?status=contested&days=7&kind=data,event&conf=0.5").json()
        assert {"domains", "total", "regions", "types"} <= set(tree)
        f = json.dumps([{"k": "kind", "op": "not", "v": ["event"]}])
        narrowed = client.get("/api/mind", params={"f": f}).json()
        assert all(m["kind"] != "event" for d in narrowed["domains"] for t in d["topics"] for m in t["items"])
        assert client.get("/api/mind", params={"f": "not json"}).status_code in (200, 400)
        fields = client.get("/api/mind/fields").json()
        assert {"domain", "kind", "region", "status"} <= {x["key"] for x in fields}
        assert all({"key", "label", "group", "values"} <= set(x) for x in fields)
        assert set(client.get("/api/mind/search?q=fed").json()) >= {"memories", "topics", "domains"}
        assert client.get("/api/mind/insight/999999999").status_code == 404


def test_filters_become_sql_and_ignore_unknown_keys():
    from paper import knowledge

    where, params = knowledge._filter_sql([
        {"k": "kind", "op": "is", "v": ["event", "data"]},
        {"k": "region", "op": "not", "v": ["IN"]},
        {"k": "bogus", "v": ["x"]},                   # unknown key: ignored, never interpolated
        {"k": "section", "v": []},                    # empty: ignored
    ])
    assert len(where) == 2 and where[1].startswith("NOT ")
    assert params == [["event", "data"], ["IN"]]
    assert all("bogus" not in w for w in where)


def test_analysis_is_cached_until_stale():
    from paper import knowledge

    now = datetime.now(timezone.utc)
    assert knowledge.analysis_stale({}, 1)
    fresh = {"analysis": {"now": "x"}, "analysis_at": now - timedelta(days=1), "analysis_n": 4}
    assert not knowledge.analysis_stale(fresh, 5)
    assert knowledge.analysis_stale(fresh, 4 + knowledge.ANALYSIS_NEW_SOURCES)
    old = dict(fresh, analysis_at=now - timedelta(days=knowledge.ANALYSIS_DAYS))
    assert knowledge.analysis_stale(old, 4)


def test_memories_explain_themselves_and_link_sources_not_summaries(monkeypatch):
    from brain import router
    from paper import knowledge as k

    docs = [db.one("""INSERT INTO documents (source, url, title, body, fetched_at, content_hash)
                      VALUES ('Pytest Wire', %s, %s, 'Opening line. ' || repeat('padding ', 200) || 'TAIL', now(), %s)
                      RETURNING id""", (f"https://example.test/{i}", f"pytest report {i}", f"pytest-k-{i}"))["id"]
            for i in range(4)]
    iid = db.one("""INSERT INTO k_insights (claim, why, kind, section, status, reasoning, evidence, evidence_n)
                    VALUES ('pytest: rates rose', 'w', 'data', 'money', 'live', 'old reasoning', 'old line', 1)
                    RETURNING id""")["id"]
    seen = []

    def fake(role, *, system, user, schema, purpose, max_tokens=0, premium_site=None):
        seen.append(user)
        return {"memories": [{"id": iid, "reasoning": "Because the Fed raised.", "evidence": "Four reports agree."}]}, "fake"

    monkeypatch.setattr(router, "complete_json", fake)
    try:
        for d in docs[:3]:
            db.execute("INSERT INTO k_sources (insight_id, doc_id) VALUES (%s,%s)", (iid, d))
        k.explain_pending()                                    # 3 sources < 1 + EVIDENCE_REFRESH: not yet
        assert db.one("SELECT evidence FROM k_insights WHERE id=%s", (iid,))["evidence"] == "old line"
        db.execute("INSERT INTO k_sources (insight_id, doc_id) VALUES (%s,%s)", (iid, docs[3]))
        k.explain_pending()
        row = db.one("SELECT reasoning, evidence, evidence_n FROM k_insights WHERE id=%s", (iid,))
        assert row == {"reasoning": "Because the Fed raised.", "evidence": "Four reports agree.", "evidence_n": 4}
        prompt = next(u for u in seen if f"Memory {iid}" in u)
        assert "pytest report 3" in prompt and "pytest report 0" in prompt
        assert prompt.count("Opening line.") == 3 and "TAIL" not in prompt   # three ledes, bounded
        d = k.insight(iid)
        assert d["source_count"] == 4 and d["outlets"] == [{"name": "Pytest Wire", "n": 4}]
    finally:
        db.execute("DELETE FROM k_insights WHERE id=%s", (iid,))
        db.execute("DELETE FROM documents WHERE id = ANY(%s)", (docs,))


def test_the_gate_keeps_only_what_moves_markets(monkeypatch):
    """A rainfall warning is dropped; a refinery-closing hurricane and a
    harvest-cutting drought are kept. Mocked Decision answers."""
    from brain import judge
    from paper import gate

    assert gate.keep_verdict(0.9, 0.9, 3) and not gate.keep_verdict(0.9, 0.1, 3)
    assert not gate.keep_verdict(0.2, 0.9, 3)
    assert gate.keep_verdict(None, None, 3)                    # an outage never loses a story
    assert gate.keep_verdict(0.1, 0.5, 1) and not gate.keep_verdict(0.9, 0.05, 1)   # sources of record

    titles = ["Heavy rain warning for Melbourne suburbs", "Hurricane shuts Gulf Coast refineries",
              "Drought cuts India's wheat harvest by a fifth"]
    docs = [db.one("""INSERT INTO documents (source, url, title, body, fetched_at, content_hash, source_tier)
                      VALUES ('Pytest Wire', %s, %s, 'body', now(), %s, 3) RETURNING id""",
                   (f"https://example.test/gate/{i}", t, f"pytest-gate-{i}"))["id"] for i, t in enumerate(titles)]
    moves = {1: (0.3, 0.05), 2: (0.9, 0.95), 3: (0.85, 0.9)}

    def fake_ask(state, qs, **kw):
        assert any(k.endswith("_market") for k in qs)
        out = {}
        for i, (pm, pk) in moves.items():
            out[f"a{i}_matters"], out[f"a{i}_market"] = {"p": pm}, {"p": pk}
            out[f"a{i}_opinion"], out[f"a{i}_section"] = {"p": 0.1}, {"choice": None}
        return out

    monkeypatch.setattr(judge, "ask", fake_ask)
    try:
        rows = [db.one("SELECT * FROM documents WHERE id=%s", (d,)) for d in docs]
        verdict = {r["id"]: r["keep"] for r in gate.judge_group(rows)}
        assert verdict == {docs[0]: False, docs[1]: True, docs[2]: True}
    finally:
        db.execute("DELETE FROM documents WHERE id = ANY(%s)", (docs,))


def test_rank_weights_lead_with_markets_and_drop_what_moves_nothing():
    from paper import rank

    assert max(rank.WEIGHTS, key=rank.WEIGHTS.get) == "markets"
    assert abs(sum(rank.WEIGHTS.values()) - 1.0) < 1e-9


def test_stories_lead_with_a_summary_and_fold_their_depth():
    from fastapi.testclient import TestClient

    from paper import render
    from tests.test_core import _sign_in
    from web.app import app

    eid = _edition()
    p = db.one("SELECT payload FROM editions WHERE id=%s", (eid,))["payload"]
    p["front"][0].update(summary="The dollar rose 1.2% to a 21-month high on 10 Dec as AI stocks fell.",
                         takeaway="A stronger dollar weighs on gold and on emerging-market stocks.",
                         also=[{"thread_id": 7, "line": "Gold fell 2.1% to $3,668."}, {"thread_id": 8, "line": " "}])
    db.execute("UPDATE editions SET payload=%s WHERE id=%s", (json.dumps(p), eid))
    try:
        m = render.model(render.load(eid))
        lead, old = m["front"][0], m["sections"][0]["stories"][0]
        assert lead["summary"].startswith("The dollar") and lead["dek"] == "Why read"
        assert [a["line"] for a in lead["also"]] == ["Gold fell 2.1% to $3,668."]       # blank lines dropped
        assert old["summary"] == "s" and old["dek"] == ""          # a paper from before summaries still reads
        assert m["stories_n"] == 3 and m["minutes"] >= 3
        mail = render.email_html(m)
        assert "21-month high" in mail and "Read more" in mail and "Gold fell" in mail
        with TestClient(app) as client:
            _sign_in(client)
            html = client.get(f"/paper/{eid}").text
        quick, more = html.split('<details class="more">', 1)
        assert "21-month high" in quick and "A stronger dollar" in quick and "Gold fell" in quick
        assert "First paragraph." in more and "Because." in more and "Ask about this story" in more
    finally:
        db.execute("DELETE FROM reads WHERE edition_id=%s", (eid,))
        db.execute("DELETE FROM editions WHERE id=%s", (eid,))


def test_stories_that_are_one_move_are_written_as_one():
    from paper import desks, rank

    def vec(*hot):
        v = [0.0] * 1024
        for i, w in hot:
            v[i] = w
        return "[" + ",".join(str(x) for x in v) + "]"
    rows = [("Nvidia limits chip diversion", vec((0, 1.0))), ("Nvidia chips scarce in China", vec((0, 1.0), (1, 0.3))),
            ("Congress probes Nvidia", vec((0, 1.0), (2, 0.35))), ("France cuts its budget", vec((5, 1.0))),
            ("Nvidia faces inquiries", vec((0, 1.0), (1, 0.3), (2, 0.35)))]
    ids = [db.one("""INSERT INTO threads (title, section, summary, status, embedding)
                     VALUES (%s, 'tech', 'x', 'active', %s::vector) RETURNING id""", r)["id"] for r in rows]
    try:
        ranked = [{"id": i, "title": t, "score": 9 - n} for n, (i, (t, _)) in enumerate(zip(ids, rows))]
        g = rank.group(ranked, max_facets=2)
        assert [r["id"] for r in g] == [ids[0], ids[3], ids[4]]          # best first; cap leaves the fourth Nvidia alone
        assert [f["id"] for f in g[0]["facets"]] == [ids[1], ids[2]] and g[1]["facets"] == []
        by = {r["id"]: r for r in g}
        out = desks.fold([{"thread_id": ids[0], "also": [{"thread_id": ids[1], "line": "Black-market price up 20%."},
                                                         {"thread_id": ids[3], "line": "France cut €4bn."}]},
                          {"thread_id": ids[3], "also": [{"thread_id": ids[1], "line": "stray"}]}], by)
        assert [a["line"] for a in out[0]["also"]] == ["Black-market price up 20%.", "Congress probes Nvidia"]
        assert out[1]["also"] == []                                    # unrelated items never ride along
    finally:
        db.execute("DELETE FROM threads WHERE id = ANY(%s)", (ids,))
