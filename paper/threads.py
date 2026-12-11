"""Stories that last.

An article is a moment; a thread is the story it belongs to. Embeddings find
the nearest threads, System 1 decides which one (or a new one), and System 1
again decides whether the article adds anything new. Only articles that add
news move a thread forward; that is what lets the paper say "since Tuesday"
and keep a quiet story to one line.

Every so often a thread's "story so far" is rewritten by System 2 from its
timeline, and the thread is re-embedded from that summary, so matching gets
better as the story grows.
"""
from __future__ import annotations

import json
import logging

import db
from brain import judge, observe

log = logging.getLogger("mia.paper.threads")

CONSIDER = 0.62        # cosine similarity below which a thread is not a candidate
NEW_BELOW = 0.70       # with only weak candidates, skip the question: it is a new story
MAX_PER_RUN = 240
TWIN = 0.80         # a new article this close to a thread started in the same batch joins it
DORMANT_AFTER_DAYS = 10


def pending(limit: int = MAX_PER_RUN) -> list[dict]:
    return db.query(
        """SELECT id, title, summary, left(body, 1200) AS body, source, section, regions,
                  coalesce(published_at, fetched_at) AS at, is_opinion
           FROM documents
           WHERE gate IS TRUE AND thread_id IS NULL AND threaded_at IS NULL
             AND embedding IS NOT NULL AND classified_at IS NOT NULL
             AND fetched_at > now() - interval '4 days'
           ORDER BY coalesce(published_at, fetched_at) ASC LIMIT %s""", (limit,))


def candidates(doc_id: int, k: int = 3) -> list[dict]:
    return db.query(
        """SELECT t.id, t.title, t.summary, t.status,
                  1 - (t.embedding <=> d.embedding) AS sim
           FROM threads t, documents d
           WHERE d.id = %s AND t.embedding IS NOT NULL AND t.status <> 'closed'
           ORDER BY t.embedding <=> d.embedding LIMIT %s""", (doc_id, k))


def _article(doc: dict) -> str:
    return (f"{doc['title']}\n{doc.get('summary') or ''}\n\n"
            f"{(doc.get('body') or '')[:1000]}")


def _line(doc: dict) -> str:
    return (doc.get("summary") or doc["title"])[:400]


_ADDS = ("Does the article report a development, decision, fact or figure that is "
         "not already in the story so far of {name}? Answer no if it only repeats, "
         "summarises or comments on what is already known.")


def decide(doc: dict) -> dict:
    """System 1's verdict for one article, against the threads that exist now.

    One Decision-1 call asks both questions at once: which story, and whether
    the article adds news to the likeliest one. Only when System 1 picks a
    story other than the likeliest is a second call needed.
    """
    cands = [c for c in candidates(doc["id"]) if c["sim"] >= CONSIDER]
    if not cands or cands[0]["sim"] < NEW_BELOW:
        return {"doc": doc, "thread": None}
    top = cands[0]
    # The summary is rewritten only every few runs; the latest timeline lines
    # are what an article must add to, or a repeat reads as news.
    recent = [e["line"] for e in timeline(top["id"], 6)]
    stories = "\n\n".join(
        f"Story t{c['id']}: {c['title']}. {(c['summary'] or '')[:500]}"
        + ("\nLatest reports:\n" + "\n".join(f"- {x}" for x in recent) if c is top and recent else "")
        for c in cands)
    opts = {f"t{c['id']}": c["title"] for c in cands}
    opts["new"] = "a different story from all of these"
    a = judge.ask(
        f"# Ongoing stories\n{stories}\n\n# A new article\n{_article(doc)}",
        {"thread": judge.choice(
            "Which ongoing story is the new article part of? Choose 'new' unless it is "
            "clearly about the same events, the same actors and the same issue.", opts),
         "adds": judge.yesno(_ADDS.format(name=f"story t{top['id']}"))},
        purpose="thread", subject=f"doc:{doc['id']}")
    pick = (a.get("thread") or {}).get("choice")
    if not pick or pick == "new":
        return {"doc": doc, "thread": None}
    chosen = next(c for c in cands if f"t{c['id']}" == pick)
    if chosen is top:
        p = (a.get("adds") or {}).get("p")
    else:
        latest = "\n".join(f"- {e['line']}" for e in timeline(chosen["id"], 6))
        b = judge.ask(
            f"# The story so far\n{chosen['title']}\n{chosen['summary'] or ''}\n{latest}\n\n"
            f"# A new article\n{_article(doc)}",
            {"adds": judge.yesno(_ADDS.format(name="this story"))},
            purpose="novelty", subject=f"doc:{doc['id']}")
        p = (b.get("adds") or {}).get("p")
    return {"doc": doc, "thread": chosen["id"],
            "adds": (p or 0) >= 0.5 and not doc.get("is_opinion")}


REGION_SHARE = 0.3   # a region must be in this share of a story's reports to tag it


def _regions(tid: int) -> None:
    """A story concerns a region when a real share of its reports do — one
    passing mention in sixty reports must not earn the reader's priority boost."""
    db.execute(
        """UPDATE threads t SET regions = coalesce((
               SELECT jsonb_agg(r) FROM (
                 SELECT r FROM documents d, jsonb_array_elements_text(d.regions) r
                 WHERE d.thread_id = t.id AND d.adds_news
                 GROUP BY r
                 HAVING count(*) >= greatest(1, %s * (SELECT count(*) FROM documents
                                                     WHERE thread_id = t.id AND adds_news))) x),
             '[]'::jsonb)
           WHERE t.id = %s""", (REGION_SHARE, tid))


def _event(tid: int, doc: dict) -> None:
    db.execute("INSERT INTO thread_events (thread_id, doc_id, happened, line) VALUES (%s,%s,%s,%s)",
               (tid, doc["id"], doc["at"], _line(doc)))


def apply(v: dict, fresh: list[int]) -> dict:
    """Write one verdict. `fresh` holds threads started earlier in this batch:
    an article judged against the threads that existed before them may be the
    second report of one, and is attached by vector similarity instead of
    starting a duplicate."""
    doc = v["doc"]
    tid, adds = v["thread"], v.get("adds", True)
    if tid is None and fresh:
        twin = db.one(
            """SELECT t.id, 1 - (t.embedding <=> d.embedding) AS sim FROM threads t, documents d
               WHERE d.id=%s AND t.id = ANY(%s) ORDER BY t.embedding <=> d.embedding LIMIT 1""",
            (doc["id"], fresh))
        if twin and twin["sim"] >= TWIN:
            tid, adds = twin["id"], not doc.get("is_opinion")
    if tid is None:
        row = db.one(
            """INSERT INTO threads (title, section, regions, summary, doc_count,
                                    first_seen, last_update, embedding, embed_model)
               SELECT d.title, coalesce(d.section, 'world'), d.regions, coalesce(d.summary, ''),
                      1, coalesce(d.published_at, d.fetched_at), coalesce(d.published_at, d.fetched_at),
                      d.embedding, d.embed_model
               FROM documents d WHERE d.id = %s RETURNING id""", (doc["id"],))
        tid = row["id"]
        fresh.append(tid)
        _event(tid, doc)
        db.execute("UPDATE documents SET thread_id=%s, adds_news=true, threaded_at=now() WHERE id=%s",
                   (tid, doc["id"]))
        return {"thread": tid, "new": True, "adds": True}

    db.execute("UPDATE documents SET thread_id=%s, adds_news=%s, threaded_at=now() WHERE id=%s",
               (tid, adds, doc["id"]))
    if adds:
        _event(tid, doc)
        db.execute(
            """UPDATE threads SET doc_count = doc_count + 1, status='active',
                 last_update = greatest(last_update, %s)
               WHERE id=%s""", (doc["at"], tid))
        _regions(tid)
    else:
        db.execute("UPDATE threads SET doc_count = doc_count + 1 WHERE id=%s", (tid,))
    return {"thread": tid, "new": False, "adds": adds}


def place(doc: dict) -> dict:
    """Attach one article to a thread, or start one."""
    return apply(decide(doc), [])


def run(limit: int = MAX_PER_RUN, batch: int = 24, workers: int = 6) -> dict:
    """Place every pending article: judged in parallel, written in order."""
    from concurrent.futures import ThreadPoolExecutor

    from brain import client

    docs = pending(limit)
    out = {"placed": 0, "new": 0, "adds": 0}

    def _safe(d):
        try:
            return decide(d)
        except client.BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("threading failed on doc %s: %s", d["id"], exc)
            return {"doc": d, "failed": True}

    with observe.stage(f"threads({len(docs)})", kind="generic") as sp:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0, len(docs), batch):
                verdicts = list(observe.ctx_map(pool, _safe, docs[i:i + batch]))
                fresh: list[int] = []
                for v in verdicts:
                    if v.get("failed"):
                        db.execute("UPDATE documents SET threaded_at=now() WHERE id=%s", (v["doc"]["id"],))
                        continue
                    r = apply(v, fresh)
                    out["placed"] += 1
                    out["new"] += r["new"]
                    out["adds"] += r["adds"]
        sp.set_output(out)
    return out


# ────────────────────────────── the story so far ────────────────────────────
_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {"threads": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "title": {"type": "string", "description": "a neutral, specific name for the story, under 12 words"},
            "summary": {"type": "string", "description": "the story so far in 3-5 factual sentences, most recent development last, with dates"},
        },
        "required": ["id", "title", "summary"]}}},
    "required": ["threads"],
}


def refresh_summaries(limit: int = 30, batch: int = 8) -> dict:
    """Rewrite the story so far for threads that moved, then re-embed them."""
    from brain import router
    from memory import embed, store

    rows = db.query(
        """SELECT id, title, summary FROM threads
           WHERE status='active' AND (summary_at IS NULL OR last_update > summary_at)
             AND doc_count >= 2
           ORDER BY last_update DESC LIMIT %s""", (limit,))
    done = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        items = []
        for r in chunk:
            ev = db.query("""SELECT happened, line FROM thread_events WHERE thread_id=%s
                             ORDER BY happened DESC LIMIT 14""", (r["id"],))
            items.append({"id": r["id"], "title": r["title"], "previous_summary": r["summary"],
                          "timeline": [f"{e['happened']:%d %b %H:%M}: {e['line']}" for e in reversed(ev)]})
        try:
            payload, _ = router.complete_json(
                "reason", system="You keep a newspaper's story files. For each story, write a "
                "neutral title and the story so far from its timeline. Facts only, no speculation.",
                user=json.dumps(items, ensure_ascii=False, default=str), schema=_SUMMARY_SCHEMA,
                purpose="threads.summary", max_tokens=400 * len(chunk))
        except Exception as exc:  # noqa: BLE001
            from brain import client

            if isinstance(exc, client.BudgetExceeded):
                raise
            log.warning("thread summaries failed: %s", exc)
            continue
        got = {t["id"]: t for t in payload.get("threads", []) if t.get("id") in {r["id"] for r in chunk}}
        if not got:
            continue
        try:
            vecs = embed.embed([f"{t['title']}\n\n{t['summary']}" for t in got.values()])
        except Exception as exc:  # noqa: BLE001
            log.warning("thread re-embed failed: %s", exc)
            vecs = [None] * len(got)
        ctx, conn = store._vec_conn()
        try:
            with conn.cursor() as cur:
                for t, v in zip(got.values(), vecs):
                    if v is not None:
                        cur.execute("""UPDATE threads SET title=%s, summary=%s, summary_at=now(),
                                       embedding=%s, embed_model=%s WHERE id=%s""",
                                    (t["title"][:200], t["summary"], v, embed.active_model(), t["id"]))
                    else:
                        cur.execute("UPDATE threads SET title=%s, summary=%s, summary_at=now() WHERE id=%s",
                                    (t["title"][:200], t["summary"], t["id"]))
                    done += 1
        finally:
            ctx.__exit__(None, None, None)
    return {"summarised": done}


def tidy() -> dict:
    """Nightly: quiet stories go dormant (still findable), and come back if they move."""
    n = db.execute(
        """UPDATE threads SET status='dormant'
           WHERE status='active' AND last_update < now() - make_interval(days => %s)""",
        (DORMANT_AFTER_DAYS,))
    return {"dormant": n}


def timeline(thread_id: int, limit: int = 12) -> list[dict]:
    return db.query("""SELECT e.happened, e.line, d.url, d.source FROM thread_events e
                       LEFT JOIN documents d ON d.id = e.doc_id
                       WHERE e.thread_id=%s ORDER BY e.happened DESC LIMIT %s""",
                    (thread_id, limit))
