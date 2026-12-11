"""What leads the paper: System 1 scores, code orders.

Each story that moved since the last paper gets four scale questions in one
Decision-1 call: how big, how broad, how far into markets, how lasting. Code
weights them, adds the reader's priorities (US, Australia, India) and how much
genuinely new happened, and the order falls out. No model writes the order, so
it is the same tomorrow for the same news.
"""
from __future__ import annotations

import json
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import db
from brain import judge, observe

log = logging.getLogger("mia.paper.rank")

WEIGHTS = {"markets": 0.35, "magnitude": 0.3, "lasting": 0.25, "breadth": 0.10}
REGION_BOOST = 0.8         # per priority region touched, capped at two
MAX_CANDIDATES = 90

QUESTIONS = {
    "magnitude": judge.scale(
        "How much does this story change things for the world economy, financial "
        "markets or the international order?",
        ["negligible", "minor", "notable", "major", "historic"]),
    "breadth": judge.scale(
        "How many people or places does it affect?",
        ["one locality or a few people", "one industry or city", "one country",
         "several countries or a region", "the whole world"]),
    "markets": judge.scale(
        "How directly does it move asset prices, interest rates, currencies or commodities?",
        ["not at all", "slightly", "noticeably", "strongly", "violently"]),
    "lasting": judge.scale(
        "Will this matter in a year?",
        ["forgotten within days", "matters for weeks", "matters for months",
         "matters for years", "a turning point for decades"]),
}


def candidates(since: datetime) -> list[dict]:
    rows = db.query(
        """SELECT t.id, t.title, t.summary, t.section, t.regions, t.doc_count,
                  t.last_reported, t.first_seen,
                  (SELECT count(*) FROM thread_events e WHERE e.thread_id=t.id AND e.happened > %s) AS new_events,
                  (SELECT min(d.source_tier) FROM documents d WHERE d.thread_id=t.id) AS best_tier
           FROM threads t
           WHERE t.status='active' AND t.last_update > %s
           ORDER BY t.last_update DESC""", (since, since))
    rows = [r for r in rows if r["new_events"] > 0]
    # Code's pre-order, before any judgement: new events, sources of record,
    # the reader's regions. Only the top of it is worth a judgement.
    rows.sort(key=lambda r: (r["new_events"] + (2 if r["best_tier"] == 1 else 0)
                             + len(r["regions"] or [])), reverse=True)
    return rows[:MAX_CANDIDATES]


def _events(tid: int, since: datetime) -> list[str]:
    return [r["line"] for r in db.query(
        """SELECT line FROM thread_events WHERE thread_id=%s AND happened > %s
           ORDER BY happened DESC LIMIT 8""", (tid, since))]


def score(t: dict, since: datetime) -> dict:
    state = (f"{t['title']}\n\nThe story so far: {t['summary']}\n\nSince yesterday:\n"
             + "\n".join(f"- {x}" for x in _events(t["id"], since)))
    a = judge.ask(state, QUESTIONS, purpose="rank", subject=f"thread:{t['id']}")
    parts = {k: (a.get(k) or {}).get("score") for k in QUESTIONS}
    base = sum(WEIGHTS[k] * (v if v is not None else 3.0) for k, v in parts.items())
    regions = min(len(t["regions"] or []), 2) * REGION_BOOST
    fresh = 0.6 * math.log1p(t["new_events"]) + (0.4 if t["best_tier"] == 1 else 0)
    total = round(base + regions + fresh, 3)
    scores = {**parts, "regions": regions, "fresh": round(fresh, 3), "total": total}
    db.execute("UPDATE threads SET scores=%s WHERE id=%s", (json.dumps(scores), t["id"]))
    return {**t, "scores": scores, "score": total}


def rank(since: datetime, workers: int = 6) -> list[dict]:
    cands = candidates(since)
    with observe.stage(f"rank({len(cands)})", kind="generic") as sp:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            ranked = list(observe.ctx_map(pool, lambda t: score(t, since), cands))
        # A story System 1 is sure moves no market is not news for this paper.
        ranked = [r for r in ranked if r["scores"].get("markets") is None or r["scores"]["markets"] > 1.2]
        ranked.sort(key=lambda r: r["score"], reverse=True)
        sp.set_output([{"id": r["id"], "title": r["title"], "score": r["score"]} for r in ranked[:20]])
    return ranked


SAME_MOVE = 0.86     # cosine between story embeddings above which two stories are one move
MAX_FACETS = 4


def group(ranked: list[dict], threshold: float = SAME_MOVE, max_facets: int = MAX_FACETS) -> list[dict]:
    """Fold stories that are the same move into the highest-ranked of them.

    Four stories on Nvidia, or the dollar, gold and the yen all moving on one
    Fed signal, are one piece with sub-points, not four pieces. Measured on
    11 Dec 2026: true repeats sat at 0.86-0.92, merely related stories below.
    A facet must be close to its lead, not just to another facet, so groups do
    not drift. Each lead carries `facets`; folded stories leave the list."""
    ids = [r["id"] for r in ranked]
    if len(ids) < 2:
        return [{**r, "facets": []} for r in ranked]
    pairs = db.query(
        """SELECT a.id AS x, b.id AS y FROM threads a JOIN threads b ON a.id < b.id
           WHERE a.id = ANY(%s) AND b.id = ANY(%s) AND a.embedding IS NOT NULL AND b.embedding IS NOT NULL
             AND 1 - (a.embedding <=> b.embedding) >= %s""", (ids, ids, threshold))
    close: dict[int, set[int]] = {}
    for p in pairs:
        close.setdefault(p["x"], set()).add(p["y"])
        close.setdefault(p["y"], set()).add(p["x"])
    out, folded = [], set()
    for r in ranked:                       # best first, so the lead is the strongest
        if r["id"] in folded:
            continue
        facets = [o for o in ranked if o["id"] in close.get(r["id"], ()) and o["id"] not in folded
                  and o["id"] != r["id"]][:max_facets]
        folded.update(o["id"] for o in facets)
        folded.add(r["id"])
        out.append({**r, "facets": facets})
    return out


def layout(ranked: list[dict], front_n: int = 4, per_section: int = 10,
           stories_per_section: int = 6, briefing_n: int = 30) -> dict:
    """Front page, sections, and the briefing — deterministic."""
    front, taken = [], set()
    per_sec_front: dict[str, int] = {}
    for r in ranked:
        if len(front) >= front_n:
            break
        if per_sec_front.get(r["section"], 0) >= 2:
            continue                      # a front page is not one section's page
        front.append(r)
        taken.add(r["id"])
        per_sec_front[r["section"]] = per_sec_front.get(r["section"], 0) + 1

    sections: dict[str, dict] = {}
    for r in ranked:
        if r["id"] in taken or r["score"] < 3.0:
            continue
        s = sections.setdefault(r["section"], {"stories": [], "briefs": []})
        if len(s["stories"]) < stories_per_section:
            s["stories"].append(r)
        elif len(s["stories"]) + len(s["briefs"]) < per_section:
            s["briefs"].append(r)
        else:
            continue
        taken.add(r["id"])

    briefing = [r for r in ranked if r["id"] not in taken and r["score"] >= 2.4][:briefing_n]
    return {"front": front, "sections": sections, "briefing": briefing}
