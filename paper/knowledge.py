"""Alfred's knowledge map: a memory layer over everything it has read.

Not a list of sources — what the sources established. Each memory is one
sentence worth knowing, with the reports that established it kept underneath.

Memory types age differently, the way an agent memory layer must:

    event      something that happened                      ~2 weeks
    data       a measured number: a rate, a print, a level  ~6 weeks, or until the next release replaces it
    stance     a decision-maker's stated position or policy ~2 months
    risk       something that could happen                  ~6 weeks
    trend      a direction over months                      ~3 months
    cause      a mechanism: why something happens           ~6 months
    structure  a lasting feature of a country, market or institution  ~1 year

System 1 also judges, for each memory, how long it will hold; the shorter of
the two wins. A memory nothing reconfirms within its shelf life is retired.

Every paper runs one refresh, the memory operations of an agent memory layer:

    ADD         new knowledge
    CONFIRM     a restatement: the memory's clock restarts, sources are added
    UPDATE      newer information replaces a memory (the old one is kept as history)
    CONTRADICT  a conflict: both are marked contested, or the better-supported wins
    RETIRE      past its shelf life, or contested and never settled

System 2 drafts the memories; System 1 makes every judgement (lasting?
supported? how long? which operation?).

The map's structure is not chosen by us. After every refresh all live
memories are re-clustered by meaning into topics, and topics into domains,
under fixed rules that stop it splintering: a topic needs at least
MIN_TOPIC memories, a domain at least MIN_DOMAIN topics, and there are at
most MAX_DOMAINS domains. A cluster keeps its id and name while most of its
members stay, so the map evolves rather than reshuffles; System 2 names only
the clusters that are new or have changed.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np

import db
from brain import judge, observe
from paper import sections

log = logging.getLogger("mia.paper.knowledge")

MAX_STORIES = 140       # stories read per refresh
WORKERS = 6             # Decision-1 overloads above ~6 concurrent calls
NEAR = 0.74             # an existing memory this close is compared with a draft (unrelated pairs sit ~0.70)
DUPLICATE = 0.92        # this close is the same memory, whatever System 1 said
LINK_NEAR = 0.78        # cross-cluster link candidates
CONTEST_DAYS = 10       # contested and never settled → retired
SOURCE_DAYS = 60        # sources older than this are pruned when newer ones exist
MIN_CONFIDENCE = 0.33   # at least one credible report must establish a memory

# Clustering rules: these, not a list of topics, decide the map's shape.
TOPIC_JOIN = 0.78       # a memory joins a topic whose centre is this close
TOPIC_ABSORB = 0.76     # a memory in a too-small topic moves to the nearest topic this close;
                        # memories that fit nowhere wait in one "Emerging" pool until enough agree
MIN_TOPIC = 3           # fewer memories than this is not a topic
TOPICS_PER_DOMAIN = 4   # domains ≈ topics / 4: the map's width grows with what is known
DOMAIN_JOIN = 0.90      # topics this close always share a domain
DOMAIN_CAP = 2.0        # no domain holds more than twice its fair share of topics
MIN_DOMAIN = 2          # topics per domain, at least
MAX_DOMAINS = 9         # the top of the map stays readable
KEEP_IDENTITY = 0.5     # member overlap at which a cluster keeps its id and name
RENAME_BELOW = 0.75     # overlap below which a kept cluster is renamed

TYPES = {
    "event": ("Event", "something that happened", 14),
    "data": ("Data", "a measured number: a rate, a price level, an official statistic", 45),
    "stance": ("Position", "a decision-maker's stated position, policy or intention", 60),
    "risk": ("Risk", "something that could happen, and what would trigger it", 45),
    "trend": ("Trend", "a direction sustained over months", 90),
    "cause": ("Cause", "a mechanism: why something happens or what drives what", 180),
    "structure": ("Structure", "a lasting feature of a country, market or institution", 365),
}
HOLDS = ["days", "weeks", "months", "a year or more"]
HOLD_DAYS = [7, 30, 120, 365]
SUPPORT = ["not supported by the cited reports",
           "one report says so",
           "several reports agree",
           "official data or several independent outlets confirm it"]


REASONING = ("2-4 sentences explaining the knowledge itself, as an analyst would: why it is so — the "
             "cause, mechanism, incentives or context behind it — and what it implies or connects to. "
             "Explain the world, not the sources: never mention reports, coverage, outlets or 'this memory'.")
EVIDENCE = ("one line, under 30 words: what the sources establish together and who says it, with dates "
            "(e.g. 'The Fed's statement and Reuters, AP and Bloomberg coverage on 10-11 Dec agree on the "
            "0.25-point rise'). Never summarise reports one by one.")


# ─────────────────────────────── drafting (System 2) ─────────────────────────
_DRAFT_SCHEMA = {
    "type": "object",
    "properties": {"memories": {"type": "array", "maxItems": 5, "items": {
        "type": "object",
        "properties": {
            "claim": {"type": "string", "description": "one standalone sentence, under 35 words, with the numbers, names and dates that make it precise; true as of today; not a headline"},
            "why": {"type": "string", "description": "under 30 words: why someone following world affairs and money should remember it"},
            "reasoning": {"type": "string", "description": REASONING},
            "evidence": {"type": "string", "description": EVIDENCE},
            "type": {"type": "string", "enum": list(TYPES)},
            "sources": {"type": "array", "items": {"type": "integer"}, "description": "report ids [r123] that establish it"},
            "countries": {"type": "array", "items": {"type": "string"}, "description": "ISO-2 codes of the countries it is about (EU for the European Union)"},
        },
        "required": ["claim", "why", "reasoning", "evidence", "type", "sources", "countries"]}}},
    "required": ["memories"],
}

_DRAFT_SYSTEM = (
    "You maintain a reader's long-term memory of world affairs, politics, debt and money, markets, "
    "companies, technology and the planet. From a story and its latest reports, write the memories "
    "worth keeping: what happened that matters, the numbers that were measured, the stated positions "
    "of the people who decide, the risks, trends and causes the reporting establishes, and lasting "
    "features of countries and markets. Types: "
    + "; ".join(f"{k} = {v[1]}" for k, v in TYPES.items())
    + ". Each memory must stand alone without the story around it. Keep only knowledge that bears on "
    "business and markets: prices, rates, currencies, commodities, earnings, trade, policy, or the "
    "geopolitics behind them. A natural event belongs only if it moves supply, prices or output "
    "(a drought cutting a harvest, a storm shutting refineries); local weather, rainfall warnings and "
    "temperature records do not. Skip previews, speculation, "
    "opinion without consequence and anything the reports do not establish. Cite report ids. "
    "Write nothing if nothing worth remembering was established. Never give buy or sell advice."
)


def _reports(tid: int, since: datetime) -> list[dict]:
    return db.query(
        """SELECT d.id, d.title, d.source, d.source_tier, coalesce(d.published_at, d.fetched_at) AS at,
                  left(coalesce(d.body, ''), 400) AS body
           FROM documents d WHERE d.thread_id=%s AND d.gate
             AND coalesce(d.published_at, d.fetched_at) > %s - interval '2 days'
           ORDER BY coalesce(d.published_at, d.fetched_at) DESC LIMIT 14""", (tid, since))


def _known_for(tid: int) -> list[dict]:
    return db.query("""SELECT id, claim FROM k_insights WHERE %s = ANY(thread_ids)
                       AND status IN ('live','contested') ORDER BY last_confirmed DESC LIMIT 8""", (tid,))


def draft(t: dict, since: datetime) -> list[dict]:
    from brain import router

    reports = _reports(t["id"], since)
    if not reports:
        return []
    known = _known_for(t["id"])
    lines = "\n".join(f"[r{r['id']}] {r['at']:%d %b %Y} · {r['source']}: {r['title']}. {r['body'][:300]}"
                      for r in reports)
    today = datetime.now(timezone.utc).strftime("%d %B %Y")
    user = (f"Today is {today}. History the reports recall (earlier years, past decisions) is not new: "
            "leave it out unless the reports establish it afresh.\n\n"
            f"# Story: {t['title']}\n{t['summary'] or ''}\n\n# Latest reports\n{lines}\n\n"
            + ("# Already remembered from this story\n" + "\n".join(f"- {k['claim']}" for k in known) + "\n\n"
               if known else "")
            + "What should be remembered? Repeat a remembered item only if the reports change it or "
              "confirm it with new numbers.")
    payload, _ = router.complete_json("desk", system=_DRAFT_SYSTEM, user=user, schema=_DRAFT_SCHEMA,
                                      purpose="knowledge.draft", max_tokens=2000)
    ids = {r["id"] for r in reports}
    tier = {r["id"]: r["source_tier"] for r in reports}
    out = []
    for d in payload.get("memories") or []:
        src = [int(s) for s in d.get("sources") or [] if str(s).lstrip("r").isdigit() and int(str(s).lstrip("r")) in ids]
        claim = (d.get("claim") or "").strip()
        if not src or len(claim) < 20:
            continue
        out.append({"claim": claim[:400], "why": (d.get("why") or "")[:300],
                    "reasoning": (d.get("reasoning") or "")[:900], "evidence": (d.get("evidence") or "")[:300],
                    "kind": d.get("type") if d.get("type") in TYPES else "event",
                    "sources": src, "official": any(tier.get(s) == 1 for s in src),
                    "countries": sorted({c.upper()[:2] for c in d.get("countries") or [] if c}),
                    "thread": t["id"], "section": t["section"],
                    "evidence": [f"{r['source']}: {r['title']}" for r in reports if r["id"] in src][:4]})
    return out


# ─────────────────────────────── judging (System 1) ─────────────────────────
def _vec(v) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in v) + "]"


def _neighbours(vec) -> list[dict]:
    rows = db.query("""SELECT id, claim, confidence, status, 1 - (embedding <=> %s::vector) AS sim
                       FROM k_insights WHERE status IN ('live','contested') AND embedding IS NOT NULL
                       ORDER BY embedding <=> %s::vector LIMIT 3""", (_vec(vec), _vec(vec)))
    return [r for r in rows if r["sim"] >= NEAR]


def judge_drafts(drafts: list[dict]) -> list[dict]:
    """One System 1 call per story: lasting? supported? how long? which operation?"""
    if not drafts:
        return []
    qs, parts = {}, []
    for i, d in enumerate(drafts):
        parts.append(f"## NEW memory k{i} ({d['kind']})\n{d['claim']}\nCited reports:\n"
                     + "\n".join(f"- {e}" for e in d["evidence"]))
        if d["near"]:
            parts.append("Existing memories near k%d:\n" % i
                         + "\n".join(f"- e{n['id']}: {n['claim']}" for n in d["near"]))
        qs[f"k{i}_keep"] = judge.yesno(
            f"Is NEW memory k{i} worth remembering beyond today — it changes what a reader following "
            "world affairs and money understands — rather than trivia or a one-day item?")
        qs[f"k{i}_support"] = judge.scale(f"How well do k{i}'s cited reports support NEW memory k{i}?", SUPPORT)
        qs[f"k{i}_holds"] = judge.scale(
            f"Without further news, how long will NEW memory k{i} stay true and relevant?", HOLDS)
        if d["near"]:
            opts = {"add": f"k{i} says something none of the existing memories near it says"}
            for n in d["near"]:
                opts[f"confirm_{n['id']}"] = f"k{i} restates or confirms e{n['id']}"
                opts[f"update_{n['id']}"] = f"k{i} is newer information that replaces e{n['id']}"
                opts[f"contradict_{n['id']}"] = f"k{i} conflicts with e{n['id']}; both cannot be true"
            qs[f"k{i}_op"] = judge.choice(f"Which memory operation fits NEW memory k{i}?", opts)
    ans = judge.ask("\n\n".join(parts), qs, purpose="knowledge", subject=f"thread:{drafts[0]['thread']}")
    kept = []
    for i, d in enumerate(drafts):
        keep = (ans.get(f"k{i}_keep") or {}).get("p")
        sup = ans.get(f"k{i}_support")
        d["confidence"] = round((sup["score"] / 10) if sup else 0.4, 2)
        if d["official"]:
            d["confidence"] = max(d["confidence"], 0.8)
        holds = ans.get(f"k{i}_holds")
        judged = HOLD_DAYS[min(3, max(0, round(holds["index"])))] if holds else None
        d["shelf"] = min(TYPES[d["kind"]][2], judged) if judged else TYPES[d["kind"]][2]
        op = (ans.get(f"k{i}_op") or {}).get("choice", "add")
        kind, _, eid = op.partition("_")
        d["op"], d["other"] = (kind, int(eid)) if eid else ("add", None)
        if (keep is None or keep >= 0.5) and d["confidence"] >= MIN_CONFIDENCE:
            kept.append(d)
    return kept


# ─────────────────────────────── memory operations ──────────────────────────
def _insert(d: dict, topic_id=None, status: str = "live", note: str = "", contradicts=None) -> int:
    from memory import embed

    iid = db.one(
        """INSERT INTO k_insights (topic_id, claim, why, reasoning, evidence, evidence_n, kind, shelf_days, section,
                                   regions, thread_ids, confidence, status, status_note, contradicts, embedding, embed_model)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s) RETURNING id""",
        (topic_id, d["claim"], d["why"], d.get("reasoning") or None, d.get("evidence") or None,
         len(d["sources"]) if d.get("evidence") else 0, d["kind"], d["shelf"], d["section"], json.dumps(d["countries"]),
         [d["thread"]], d["confidence"], status, note or None, contradicts, _vec(d["vec"]),
         embed.active_model()))["id"]
    for s in d["sources"]:
        db.execute("INSERT INTO k_sources (insight_id, doc_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (iid, s))
    return iid


def _confirm(iid: int, d: dict) -> None:
    db.execute(
        """UPDATE k_insights SET last_confirmed=now(), confirmations=confirmations+1,
             confidence=greatest(confidence, %s), shelf_days=greatest(shelf_days, %s),
             thread_ids=(SELECT array_agg(DISTINCT x) FROM unnest(thread_ids || %s::bigint[]) x),
             status=CASE WHEN status='contested' AND %s >= 0.7 THEN 'live' ELSE status END
           WHERE id=%s""", (d["confidence"], d["shelf"], [d["thread"]], d["confidence"], iid))
    for s in d["sources"]:
        db.execute("INSERT INTO k_sources (insight_id, doc_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (iid, s))


def apply(d: dict) -> str:
    """Carry out one memory operation."""
    op, other = d["op"], d["other"]
    if op == "confirm" and other:
        _confirm(other, d)
        return "confirmed"
    old = db.one("SELECT id, topic_id, confidence FROM k_insights WHERE id=%s", (other,)) if other else None
    if op == "update" and old:
        new = _insert(d, old["topic_id"])
        db.execute("""UPDATE k_insights SET status='superseded', superseded_by=%s, status_at=now(),
                      status_note='replaced by newer information' WHERE id=%s""", (new, old["id"]))
        return "updated"
    if op == "contradict" and old:
        if d["confidence"] >= (old["confidence"] or 0) + 0.15:
            new = _insert(d, old["topic_id"], contradicts=old["id"])
            db.execute("""UPDATE k_insights SET status='superseded', superseded_by=%s, status_at=now(),
                          status_note='contradicted by better-supported reports' WHERE id=%s""", (new, old["id"]))
            return "overturned"
        new = _insert(d, old["topic_id"], status="contested", contradicts=old["id"],
                      note="conflicts with an existing memory; neither is clearly better supported")
        db.execute("""UPDATE k_insights SET status='contested', contradicts=%s, status_at=now(),
                      status_note='newer reports conflict with this' WHERE id=%s""", (new, old["id"]))
        return "contested"
    _insert(d)
    return "added"


def retire() -> dict:
    """Every memory ages by its own clock."""
    stale = db.execute(
        """UPDATE k_insights SET status='retired', status_at=now(),
             status_note='past its shelf life (' || shelf_days || ' days) with no report reconfirming it'
           WHERE status='live' AND last_confirmed < now() - make_interval(days => shelf_days)""")
    contested = db.execute(
        """UPDATE k_insights SET status='retired', status_at=now(),
             status_note='contested and never settled'
           WHERE status='contested' AND last_confirmed < now() - make_interval(days => %s)""", (CONTEST_DAYS,))
    sources = db.execute(
        """DELETE FROM k_sources s USING documents d
           WHERE s.doc_id = d.id AND coalesce(d.published_at, d.fetched_at) < now() - make_interval(days => %s)
             AND (SELECT count(*) FROM k_sources s2 JOIN documents d2 ON d2.id = s2.doc_id
                  WHERE s2.insight_id = s.insight_id
                    AND coalesce(d2.published_at, d2.fetched_at) >= now() - make_interval(days => %s)) >= 2""",
        (SOURCE_DAYS, SOURCE_DAYS))
    return {"stale": stale, "contested": contested, "sources_pruned": sources}


# ─────────────────────────────── self-organising clusters ───────────────────
def _unit(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(n == 0, 1, n)


def _centres(X: np.ndarray, labels: np.ndarray, k: int) -> np.ndarray:
    C = np.zeros((k, X.shape[1]), dtype=np.float32)
    np.add.at(C, labels, X)
    return _unit(C)


def _compact(labels: np.ndarray) -> np.ndarray:
    _, inv = np.unique(labels, return_inverse=True)
    return inv


def topics_of(X: np.ndarray, weight: np.ndarray) -> tuple[np.ndarray, int]:
    """Memories → topics: leader clustering, refined, with small topics absorbed.

    Returns (labels, pool): `pool` is the label of the Emerging pool, or -1.
    """
    pool = -1
    order = np.argsort(-weight)
    centres: list[np.ndarray] = []
    labels = np.full(len(X), -1)
    for i in order:
        if centres:
            sims = np.array(centres) @ X[i]
            j = int(np.argmax(sims))
            if sims[j] >= TOPIC_JOIN:
                labels[i] = j
                continue
        centres.append(X[i].copy())
        labels[i] = len(centres) - 1
    for _ in range(4):                                  # refine: everyone to their nearest centre
        labels = _compact(labels)
        C = _centres(X, labels, labels.max() + 1)
        labels = np.argmax(X @ C.T, axis=1)
    for _ in range(6):                                  # rule: no topic below MIN_TOPIC
        labels = _compact(labels)
        k = labels.max() + 1
        sizes = np.bincount(labels, minlength=k)
        small = np.where(sizes < MIN_TOPIC)[0]
        if not len(small) or k == 1:
            break
        C = _centres(X, labels, k)
        big = np.where(sizes >= MIN_TOPIC)[0]
        if not len(big):
            big = np.array([int(np.argmax(sizes))])
        moved = False
        for i in np.where(np.isin(labels, small))[0]:
            sims = C[big] @ X[i]
            j = int(np.argmax(sims))
            if sims[j] >= TOPIC_ABSORB or len(X) < 3 * MIN_TOPIC:
                labels[i] = big[j]
                moved = True
        if not moved:
            # Orphans that fit nowhere wait together rather than stand alone.
            labels[np.isin(labels, small)] = small[0]
            pool = int(small[0])
            break
    if pool >= 0:
        marker = labels == pool
        labels = _compact(labels)
        pool = int(labels[marker][0])
    else:
        labels = _compact(labels)
    return labels, pool


def domains_of(C: np.ndarray, sizes: np.ndarray, skip: int = -1) -> np.ndarray:
    """Topics → domains by average linkage (the mean similarity between two
    groups' topics, so a big group cannot become the average of everything
    and swallow the rest), down to about one domain per TOPICS_PER_DOMAIN
    topics, at most MAX_DOMAINS. No domain may hold more than DOMAIN_CAP
    times its fair share of topics, and none fewer than MIN_DOMAIN."""
    idx = [i for i in range(len(C)) if i != skip]
    labels = np.full(len(C), -1, dtype=int)
    if not idx:
        return labels
    target = max(1, min(MAX_DOMAINS, round(len(idx) / TOPICS_PER_DOMAIN)))
    cap = max(MIN_DOMAIN, int(np.ceil(DOMAIN_CAP * len(idx) / target)))
    groups = [[i] for i in idx]
    G = C[idx] @ C[idx].T
    np.fill_diagonal(G, -np.inf)
    alive = list(range(len(groups)))

    def merge(a, b):
        na, nb = len(groups[a]), len(groups[b])
        G[a, :] = (na * G[a, :] + nb * G[b, :]) / (na + nb)
        G[:, a] = G[a, :]
        G[a, a] = -np.inf
        G[b, :] = -np.inf
        G[:, b] = -np.inf
        groups[a] += groups[b]
        alive.remove(b)

    while len(alive) > 1:
        sub = G[np.ix_(alive, alive)].copy()
        n = np.array([len(groups[g]) for g in alive])
        too_big = (n[:, None] + n[None, :]) > cap
        small = [i for i, x in enumerate(n) if x < MIN_DOMAIN]
        if len(alive) > target or sub.max() >= DOMAIN_JOIN:
            allowed = np.where(too_big, -np.inf, sub)
            if np.isfinite(allowed.max()):
                i, j = np.unravel_index(np.argmax(allowed), allowed.shape)
            elif len(alive) > MAX_DOMAINS:
                i, j = np.unravel_index(np.argmax(sub), sub.shape)
            else:
                if not small:
                    break
                i = small[0]
                j = int(np.argmax(sub[i]))
        elif small:
            i = small[0]
            j = int(np.argmax(sub[i]))
        else:
            break
        a, b = alive[min(i, j)], alive[max(i, j)]
        merge(a, b)
    for gi, g in enumerate(alive):
        labels[groups[g]] = gi
    return labels


def _match(new: dict[int, set], level: int) -> dict[int, tuple[int | None, bool]]:
    """Give each new cluster the id of the old one it mostly is, if any."""
    old = {r["id"]: set(r["members"]) for r in db.query(
        "SELECT id, members FROM k_clusters WHERE level=%s AND status='live'", (level,))}
    pairs = []
    for n, m in new.items():
        for o, om in old.items():
            if m and om:
                j = len(m & om) / len(m | om)
                if j >= KEEP_IDENTITY:
                    pairs.append((j, n, o))
    out, used_o = {}, set()
    for j, n, o in sorted(pairs, reverse=True):
        if n not in out and o not in used_o:
            out[n] = (o, j < RENAME_BELOW)
            used_o.add(o)
    for n in new:
        out.setdefault(n, (None, True))
    gone = set(old) - used_o
    if gone:
        db.execute("UPDATE k_clusters SET status='retired', updated_at=now() WHERE id = ANY(%s)", (sorted(gone),))
    return out


def _write_clusters(new: dict[int, set], level: int, parent: dict[int, int] | None = None) -> dict[int, int]:
    ids = {}
    for n, (old, rename) in _match(new, level).items():
        members = sorted(new[n])
        p = parent.get(n) if parent else None
        if old:
            db.execute("""UPDATE k_clusters SET members=%s, parent_id=%s, needs_name = needs_name OR %s,
                          updated_at=now() WHERE id=%s""", (members, p, rename, old))
            ids[n] = old
        else:
            ids[n] = db.one("""INSERT INTO k_clusters (level, parent_id, title, members, needs_name)
                               VALUES (%s,%s,'Unnamed',%s,true) RETURNING id""", (level, p, members))["id"]
    return ids


def recluster() -> dict:
    """Let the map find its own shape."""
    rows = db.query("""SELECT id, embedding::text AS e, confidence, confirmations FROM k_insights
                       WHERE status IN ('live','contested') AND embedding IS NOT NULL ORDER BY id""")
    if not rows:
        return {"topics": 0, "domains": 0}
    X = _unit(np.array([json.loads(r["e"]) for r in rows], dtype=np.float32))
    w = np.array([(r["confidence"] or 0) + 0.1 * r["confirmations"] for r in rows])
    ids = np.array([r["id"] for r in rows])
    tl, pool = topics_of(X, w)
    k = tl.max() + 1
    C = _centres(X, tl, k)
    sizes = np.bincount(tl, minlength=k)
    dl = domains_of(C, sizes, skip=pool)
    ndom = int(dl.max() + 1) if (dl >= 0).any() else 0
    # Domains first (their members are all the memories under them), then topics.
    dom_members = {d: set(ids[np.isin(tl, np.where(dl == d)[0])].tolist()) for d in range(ndom)}
    dom_ids = _write_clusters(dom_members, 1)
    real = [t for t in range(k) if t != pool]
    top_members = {t: set(ids[tl == t].tolist()) for t in real}
    top_ids = _write_clusters(top_members, 2, {t: dom_ids[int(dl[t])] for t in real})
    for t, cid in top_ids.items():
        db.execute("UPDATE k_insights SET topic_id=%s WHERE id = ANY(%s)", (cid, sorted(top_members[t])))
    if pool >= 0:
        db.execute("UPDATE k_insights SET topic_id=NULL WHERE id = ANY(%s)", (ids[tl == pool].tolist(),))
    return {"topics": len(real), "domains": ndom, "emerging": int((tl == pool).sum()) if pool >= 0 else 0,
            "smallest_topic": int(min((sizes[t] for t in real), default=0)),
            "largest_topic": int(max((sizes[t] for t in real), default=0))}


_NAME_SCHEMA = {
    "type": "object",
    "properties": {"clusters": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"},
                       "title": {"type": "string"},
                       "summary": {"type": "string", "description": "one sentence: what is known here now"}},
        "required": ["id", "title", "summary"]}}},
    "required": ["clusters"],
}


def name_clusters() -> int:
    """System 2 names what is new or changed; topics first, then domains from their topics."""
    from brain import router

    done = 0
    for level, rule in ((2, "2-6 words, specific, like a newspaper strap: 'The Fed's hiking cycle', 'India's coal dependence'"),
                        (1, "1-4 words, broad, like a section of a serious newspaper: 'Money and rates', 'War and diplomacy'")):
        todo = db.query("SELECT id FROM k_clusters WHERE level=%s AND status='live' AND needs_name", (level,))
        ids = [r["id"] for r in todo]
        for i in range(0, len(ids), 12):
            chunk = ids[i:i + 12]
            if level == 2:
                rows = db.query("""SELECT c.id, array_agg(k.claim ORDER BY k.confidence DESC) AS items
                                   FROM k_clusters c JOIN k_insights k ON k.id = ANY(c.members)
                                   WHERE c.id = ANY(%s) GROUP BY 1""", (chunk,))
            else:
                rows = db.query("""SELECT p.id, array_agg(c.title ORDER BY cardinality(c.members) DESC) AS items
                                   FROM k_clusters p JOIN k_clusters c ON c.parent_id = p.id AND c.status='live'
                                   WHERE p.id = ANY(%s) GROUP BY 1""", (chunk,))
            if not rows:
                continue
            user = (f"Name each cluster: {rule}. Make sibling names distinct.\n\n"
                    + "\n\n".join(f"## Cluster {r['id']}\n" + "\n".join(f"- {c}" for c in r["items"][:10]) for r in rows))
            try:
                payload, _ = router.complete_json(
                    "judge", system="You name the parts of a reader's knowledge map. Plain, specific, no jargon.",
                    user=user, schema=_NAME_SCHEMA, purpose="knowledge.names", max_tokens=1500)
            except Exception as exc:  # noqa: BLE001
                log.warning("cluster naming failed: %s", exc)
                continue
            for c in payload.get("clusters") or []:
                if c.get("id") in chunk:
                    db.execute("""UPDATE k_clusters SET title=%s, summary=%s, needs_name=false, updated_at=now()
                                  WHERE id=%s""", (c["title"][:80], c["summary"][:400], c["id"]))
                    done += 1
    return done


_EXPLAIN_SCHEMA = {
    "type": "object",
    "properties": {"memories": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "reasoning": {"type": "string", "description": REASONING},
            "evidence": {"type": "string", "description": EVIDENCE},
        },
        "required": ["id", "reasoning", "evidence"]}}},
    "required": ["memories"],
}
EVIDENCE_REFRESH = 3     # rewrite the evidence line once this many new sources have arrived


def explain_pending(limit: int = 400, batch: int = 10) -> int:
    """Write the reasoning where it is missing, and re-summarise the evidence
    where enough new sources have arrived. Reads the newest dozen titles, the
    opening lines of the newest three, and a count per outlet, so the cost is
    flat however many reports a memory gathers."""
    from brain import router

    rows = db.query(
        """SELECT k.id, k.claim, k.why, k.reasoning, n.n FROM k_insights k
           JOIN LATERAL (SELECT count(*) AS n FROM k_sources s WHERE s.insight_id = k.id) n ON true
           WHERE k.status IN ('live','contested')
             AND (k.reasoning IS NULL OR k.evidence IS NULL OR n.n >= k.evidence_n + %s)
           ORDER BY k.confidence DESC LIMIT %s""", (EVIDENCE_REFRESH, limit))
    def _one(chunk):
        parts = []
        for r in chunk:
            titles = db.query(
                """SELECT d.source, d.title, coalesce(d.published_at, d.fetched_at) AS at,
                          left(coalesce(d.body, ''), 300) AS lede
                   FROM k_sources s JOIN documents d ON d.id = s.doc_id WHERE s.insight_id=%s
                   ORDER BY coalesce(d.published_at, d.fetched_at) DESC LIMIT 12""", (r["id"],))
            outlets = db.query(
                """SELECT d.source, count(*) AS n FROM k_sources s JOIN documents d ON d.id = s.doc_id
                   WHERE s.insight_id=%s GROUP BY 1 ORDER BY 2 DESC LIMIT 8""", (r["id"],))
            parts.append(f"## Memory {r['id']}\n{r['claim']}\n"
                         + (f"Why it matters: {r['why']}\n" if r["why"] else "")
                         + (f"Current reasoning: {r['reasoning']}\n" if r["reasoning"] else "")
                         + f"{r['n']} sources; by outlet: " + ", ".join(f"{o['source']} ({o['n']})" for o in outlets) + "\n"
                         + "\n".join(f"- {t['at']:%d %b} · {t['source']}: {t['title']}"
                                     + (f"\n  {' '.join(t['lede'].split())}" if i < 3 and t["lede"] else "")
                                     for i, t in enumerate(titles)))
        try:
            payload, _ = router.complete_json(
                "desk",
                system=("You keep a reader's knowledge base of world affairs and money. For each memory, "
                        "explain the knowledge — why it is so and what it implies — then write one line on what "
                        "its sources establish together. Keep existing reasoning unless the sources change it. "
                        "Never give buy or sell advice."),
                user="\n\n".join(parts), schema=_EXPLAIN_SCHEMA, purpose="knowledge.explain", max_tokens=3500)
        except Exception as exc:  # noqa: BLE001
            from brain import client

            if isinstance(exc, client.BudgetExceeded):
                raise
            log.warning("explaining memories failed: %s", exc)
            return 0
        n_by, done = {r["id"]: r["n"] for r in chunk}, 0
        for m in payload.get("memories") or []:
            if m.get("id") in n_by and m.get("reasoning"):
                db.execute("""UPDATE k_insights SET reasoning=%s, evidence=%s, evidence_n=%s WHERE id=%s""",
                           (m["reasoning"][:900], (m.get("evidence") or "")[:300], n_by[m["id"]], m["id"]))
                done += 1
        return done

    chunks = [rows[i:i + batch] for i in range(0, len(rows), batch)]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        return sum(observe.ctx_map(pool, _one, chunks))


def link(new_ids: list[int]) -> int:
    """Links across the map: does knowing A change how you read B?"""
    made = 0
    for iid in new_ids:
        rows = db.query(
            """SELECT b.id, b.claim, a.claim AS a_claim, 1 - (a.embedding <=> b.embedding) AS sim
               FROM k_insights a, k_insights b
               WHERE a.id=%s AND b.id <> a.id AND b.status IN ('live','contested')
                 AND b.topic_id IS DISTINCT FROM a.topic_id AND b.embedding IS NOT NULL
               ORDER BY a.embedding <=> b.embedding LIMIT 3""", (iid,))
        rows = [r for r in rows if r["sim"] >= LINK_NEAR]
        if not rows:
            continue
        qs = {f"l{r['id']}": judge.yesno(
            f"Does knowing A change how a reader should understand B{r['id']} — one causes, constrains or "
            "signals the other — beyond both being about a similar topic?") for r in rows}
        state = f"A: {rows[0]['a_claim']}\n" + "\n".join(f"B{r['id']}: {r['claim']}" for r in rows)
        ans = judge.ask(state, qs, purpose="knowledge.link", subject=f"insight:{iid}")
        for r in rows:
            p = (ans.get(f"l{r['id']}") or {}).get("p")
            if p is not None and p >= 0.65:
                a, b = sorted((iid, r["id"]))
                db.execute("""INSERT INTO k_links (a, b, p) VALUES (%s,%s,%s)
                              ON CONFLICT (a, b) DO UPDATE SET p=EXCLUDED.p""", (a, b, round(p, 3)))
                made += 1
    return made


# ─────────────────────────────── the refresh ────────────────────────────────
def refresh(hours: int = 26, limit: int = MAX_STORIES, workers: int = WORKERS) -> dict:
    """Run with every paper: fold the last day's reporting into memory."""
    from brain import client
    from memory import embed

    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    stories = db.query(
        """SELECT id, title, summary, section FROM threads
           WHERE last_update > %s AND status <> 'closed' AND section IS NOT NULL
           ORDER BY coalesce((scores->>'total')::float, 0) DESC, doc_count DESC LIMIT %s""", (since, limit))
    out = {"stories": len(stories), "drafted": 0, "kept": 0}

    def _one(t):
        try:
            ds = draft(t, since)
            if not ds:
                return None
            for d, v in zip(ds, embed.embed([d["claim"] for d in ds])):
                d["vec"] = v
                d["near"] = _neighbours(v)
            return (len(ds), judge_drafts(ds))
        except client.BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("knowledge: story %s failed: %s", t["id"], exc)
            return None

    with observe.stage(f"knowledge({len(stories)})", kind="generic") as sp:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(observe.ctx_map(pool, _one, stories))
        before = db.one("SELECT coalesce(max(id), 0) AS m FROM k_insights")["m"]
        # Written one story at a time, so each sees what the previous one added.
        for r in results:
            if not r:
                continue
            out["drafted"] += r[0]
            for d in r[1]:
                if d["op"] == "add":
                    near = _neighbours(d["vec"])
                    if near and near[0]["sim"] >= DUPLICATE:
                        d["op"], d["other"] = "confirm", near[0]["id"]
                res = apply(d)
                out["kept"] += 1
                out[res] = out.get(res, 0) + 1
        out["retired"] = retire()
        out["clusters"] = recluster()
        out["named"] = name_clusters()
        out["explained"] = explain_pending()
        new_ids = [r["id"] for r in db.query("SELECT id FROM k_insights WHERE id > %s AND status='live'", (before,))]
        out["links"] = link(new_ids)
        db.execute("INSERT INTO k_runs (stats) VALUES (%s)", (json.dumps(out),))
        sp.set_output(out)
    return out


# ─────────────────────────────── reading ────────────────────────────────────
# ─────────────────────────────── filters ─────────────────────────────────────
# One filter language for the map, its search and its API: a list of
# {"k": field, "op": "is"|"not"|"gte", "v": [values]}. Unknown fields are
# ignored, so an old link never breaks the page.

COUNTRY = {
    "US": "United States", "IN": "India", "EU": "European Union", "AU": "Australia", "CN": "China", "JP": "Japan",
    "GB": "United Kingdom", "RU": "Russia", "CA": "Canada", "FR": "France", "DE": "Germany", "UA": "Ukraine",
    "IR": "Iran", "IL": "Israel", "KR": "South Korea", "QA": "Qatar", "SA": "Saudi Arabia", "CZ": "Czechia",
    "TW": "Taiwan", "AE": "UAE", "CD": "DR Congo", "SO": "Somalia", "EG": "Egypt", "NZ": "New Zealand",
    "BR": "Brazil", "PS": "Palestine", "KP": "North Korea", "SG": "Singapore", "TR": "Türkiye", "OM": "Oman",
    "VE": "Venezuela", "KW": "Kuwait", "LK": "Sri Lanka", "PK": "Pakistan", "ZA": "South Africa", "BH": "Bahrain",
    "BE": "Belgium", "HK": "Hong Kong", "ID": "Indonesia", "SD": "Sudan", "KE": "Kenya", "MX": "Mexico",
    "IT": "Italy", "ES": "Spain", "CH": "Switzerland", "NG": "Nigeria", "AR": "Argentina", "VN": "Vietnam",
}

STATUS_SQL = {
    "new": "k.first_seen > now() - interval '26 hours'",
    "changed": ("(k.first_seen > now() - interval '26 hours' OR k.status_at > now() - interval '26 hours'"
                " OR (k.confirmations > 1 AND k.last_confirmed > now() - interval '26 hours'))"),
    "contested": "k.status = 'contested'",
    "fading": "k.status='live' AND k.last_confirmed < now() - make_interval(days => k.shelf_days) + interval '5 days'",
}
EVIDENCE = {"several": 0.6, "confirmed": 0.85}


def _filter_sql(filters: list | None) -> tuple[list[str], list]:
    where, params = [], []
    for f in filters or []:
        if not isinstance(f, dict):
            continue
        k, op, v = f.get("k"), f.get("op") or "is", f.get("v")
        vals = [str(x) for x in (v if isinstance(v, list) else [v]) if x not in (None, "")]
        if not vals:
            continue
        neg = "NOT " if op == "not" else ""
        if k in ("kind", "section"):
            where.append(f"{neg}(k.{k} = ANY(%s))")
            params.append(vals)
        elif k == "region":
            where.append(f"{neg}(k.regions ?| %s)")
            params.append(vals)
        elif k == "domain":
            where.append(f"{neg}(coalesce(t.parent_id, 0) = ANY(%s))")
            params.append([int(x) for x in vals if x.lstrip('-').isdigit()])
        elif k == "topic":
            where.append(f"{neg}(coalesce(k.topic_id, 0) = ANY(%s))")
            params.append([int(x) for x in vals if x.lstrip('-').isdigit()])
        elif k == "status":
            parts = [STATUS_SQL[x] for x in vals if x in STATUS_SQL]
            if parts:
                where.append(f"{neg}(" + " OR ".join(f"({p})" for p in parts) + ")")
        elif k == "evidence":
            m = max((EVIDENCE.get(x, 0) for x in vals), default=0)
            if m:
                where.append("k.confidence >= %s")
                params.append(m)
        elif k == "age":
            try:
                days = max(1, min(int(vals[0]), 3650))
            except ValueError:
                continue
            where.append("greatest(k.first_seen, k.last_confirmed, coalesce(k.status_at, k.first_seen)) "
                         "> now() - make_interval(days => %s)")
            params.append(days)
    return where, params


def fields(filters: list | None = None) -> list[dict]:
    """The filter menu: every field with its values and live counts."""
    base = "FROM k_insights k LEFT JOIN k_clusters t ON t.id = k.topic_id WHERE k.status IN ('live','contested')"
    def counts(sql):
        return db.query(sql)
    doms = counts(f"""SELECT coalesce(d.id,0) v, coalesce(d.title,'Emerging') label, count(*) n
                      FROM k_insights k LEFT JOIN k_clusters t ON t.id=k.topic_id LEFT JOIN k_clusters d ON d.id=t.parent_id
                      WHERE k.status IN ('live','contested') GROUP BY 1,2 ORDER BY 3 DESC""")
    tops = counts(f"""SELECT coalesce(t.id,0) v, coalesce(t.title,'Not yet a topic') label, count(*) n {base}
                      GROUP BY 1,2 ORDER BY 3 DESC LIMIT 200""")
    kinds = {r["v"]: r["n"] for r in counts(f"SELECT k.kind v, count(*) n {base} GROUP BY 1")}
    secs = counts(f"SELECT k.section v, count(*) n {base} AND k.section IS NOT NULL GROUP BY 1 ORDER BY 2 DESC")
    regs = counts(f"""SELECT r v, count(*) n {base.replace('WHERE', ', jsonb_array_elements_text(k.regions) r WHERE')}
                      GROUP BY 1 ORDER BY 2 DESC LIMIT 40""")
    stat = {key: db.one(f"SELECT count(*) n {base} AND {sql}")["n"] for key, sql in STATUS_SQL.items()}
    from paper import sections as sec_mod

    def enum(key, label, group, icon, values):
        return {"key": key, "label": label, "group": group, "icon": icon, "type": "enum", "values": values}
    return [
        enum("domain", "Domain", "Knowledge", "domain",
             [{"v": str(r["v"]), "label": r["label"], "n": r["n"]} for r in doms]),
        enum("topic", "Topic", "Knowledge", "topic",
             [{"v": str(r["v"]), "label": r["label"], "n": r["n"]} for r in tops]),
        enum("kind", "Memory type", "Knowledge", "kind",
             [{"v": k, "label": v[0], "n": kinds.get(k, 0)} for k, v in TYPES.items()]),
        enum("region", "Country", "Where", "region",
             [{"v": r["v"], "label": COUNTRY.get(r["v"], r["v"]), "n": r["n"]} for r in regs]),
        enum("section", "Desk", "Where", "section",
             [{"v": r["v"], "label": sec_mod.title(r["v"]), "n": r["n"]} for r in secs]),
        enum("status", "Status", "Freshness", "status",
             [{"v": k, "label": {"new": "New today", "changed": "Changed today", "contested": "Contested",
                                 "fading": "Fading"}[k], "n": n} for k, n in stat.items()]),
        enum("age", "Changed within", "Freshness", "age",
             [{"v": "1", "label": "24 hours"}, {"v": "7", "label": "7 days"}, {"v": "30", "label": "30 days"},
              {"v": "90", "label": "90 days"}]),
        enum("evidence", "Evidence", "Freshness", "evidence",
             [{"v": "several", "label": "Several sources"}, {"v": "confirmed", "label": "Confirmed"}]),
    ]


def tree(section: str = "", region: str = "", since_days: int = 0, status: str = "",
         kind: str = "", q: str = "", min_conf: float = 0.0, history: bool = False,
         filters: list | None = None) -> dict:
    """The whole map, filtered: domains → topics → memories."""
    where, params = _filter_sql(filters)
    where.append("k.status = ANY(%s)")
    params.append(["live", "contested"] + (["superseded", "retired"] if history else []))
    if section:
        where.append("k.section = ANY(%s)")
        params.append(section.split(","))
    if region:
        where.append("k.regions ?| %s")
        params.append(region.split(","))
    if since_days:
        where.append("greatest(k.first_seen, k.last_confirmed, coalesce(k.status_at, k.first_seen)) "
                     "> now() - make_interval(days => %s)")
        params.append(since_days)
    if status == "new":
        where.append("k.first_seen > now() - interval '26 hours'")
    elif status == "changed":
        where.append("(k.first_seen > now() - interval '26 hours' OR k.status_at > now() - interval '26 hours'"
                     " OR (k.confirmations > 1 AND k.last_confirmed > now() - interval '26 hours'))")
    elif status == "contested":
        where.append("k.status = 'contested'")
    elif status == "fading":
        where.append("k.status='live' AND k.last_confirmed < now() - make_interval(days => k.shelf_days) + interval '5 days'")
    if kind:
        where.append("k.kind = ANY(%s)")
        params.append(kind.split(","))
    if min_conf:
        where.append("k.confidence >= %s")
        params.append(min_conf)
    if q:
        where.append("(k.claim ILIKE %s OR k.why ILIKE %s OR t.title ILIKE %s OR d.title ILIKE %s)")
        params += [f"%{q}%"] * 4
    rows = db.query(
        f"""SELECT k.id, k.claim, k.kind, k.status, k.confidence, k.regions, k.confirmations, k.shelf_days,
                   k.last_confirmed, t.id AS topic_id, t.title AS topic, t.summary AS topic_summary,
                   d.id AS domain_id, d.title AS domain, d.summary AS domain_summary,
                   (k.first_seen > now() - interval '26 hours') AS fresh,
                   greatest(0, k.shelf_days - extract(day FROM now() - k.last_confirmed))::int AS days_left,
                   (SELECT count(*) FROM k_links l WHERE l.a = k.id OR l.b = k.id) AS links
            FROM k_insights k
            LEFT JOIN k_clusters t ON t.id = k.topic_id
            LEFT JOIN k_clusters d ON d.id = t.parent_id
            WHERE {' AND '.join(where)}
            ORDER BY k.confidence DESC, k.last_confirmed DESC LIMIT 2000""", tuple(params))
    doms: dict = {}
    for r in rows:
        d = doms.setdefault(r["domain_id"] or 0, {"id": r["domain_id"] or 0, "title": r["domain"] or "Emerging",
                                                  "summary": r["domain_summary"] or "Memories that do not yet fit any topic. When enough of them agree, they become one.",
                                                  "topics": {}})
        t = d["topics"].setdefault(r["topic_id"] or 0, {"id": r["topic_id"] or 0, "title": r["topic"] or "Not yet a topic",
                                                        "summary": r["topic_summary"], "items": []})
        t["items"].append({"id": r["id"], "claim": r["claim"], "kind": r["kind"], "status": r["status"],
                           "conf": round(r["confidence"] or 0, 2), "fresh": r["fresh"], "regions": r["regions"],
                           "seen": r["confirmations"], "links": r["links"], "left": r["days_left"]})
    out = []
    for d in doms.values():
        topics = sorted(d["topics"].values(), key=lambda t: -len(t["items"]))
        for t in topics:
            t["fresh"] = sum(1 for i in t["items"] if i["fresh"])
        out.append({"id": d["id"], "title": d["title"], "summary": d["summary"], "topics": topics,
                    "count": sum(len(t["items"]) for t in topics), "fresh": sum(t["fresh"] for t in topics)})
    out.sort(key=lambda d: (d["id"] == 0, -d["count"]))
    last = db.one("SELECT at, stats FROM k_runs ORDER BY at DESC LIMIT 1")
    regions = db.query("""SELECT r, count(*) n FROM k_insights, jsonb_array_elements_text(regions) r
                          WHERE status IN ('live','contested') GROUP BY 1 ORDER BY 2 DESC LIMIT 16""")
    return {"domains": out, "total": len(rows),
            "refreshed": last["at"].isoformat() if last else None,
            "last_run": last["stats"] if last else None,
            "regions": [r["r"] for r in regions],
            "types": {k: v[0] for k, v in TYPES.items()}}


# ─────────────────────────────── analysis on demand ──────────────────────────
ANALYSIS_DAYS = 7          # rewrite after a week
ANALYSIS_NEW_SOURCES = 3   # ... or once this many new sources have arrived
ANALYSES_PER_DAY = 20      # the reader can open more; only this many are rewritten

_ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "now": {"type": "string", "description": "What is happening: 2-3 sentences, concrete, with numbers and dates"},
        "why": {"type": "string", "description": "Why: the mechanism, incentives and context behind it, 3-5 sentences"},
        "markets": {"type": "string", "description": "What it means for markets and business: which prices, rates, currencies, sectors or companies, in which direction and through what channel, 2-4 sentences"},
        "change": {"type": "string", "description": "What would change this view: the signposts to watch, 1-3 sentences"},
        "series": {"type": "array", "items": {"type": "string"}, "description": "0-2 instrument symbols from the list whose chart best shows this memory playing out"},
    },
    "required": ["now", "why", "markets", "change", "series"],
}


def analysis_stale(k: dict, n_sources: int) -> bool:
    if not k.get("analysis") or not k.get("analysis_at"):
        return True
    age = (datetime.now(timezone.utc) - k["analysis_at"]).days
    return age >= ANALYSIS_DAYS or n_sources >= (k.get("analysis_n") or 0) + ANALYSIS_NEW_SOURCES


def analyse(iid: int, force: bool = False) -> dict:
    """Write (or reuse) the deep analysis of one memory. Returns
    {"analysis": {...}, "fresh": bool, "capped": bool}."""
    from brain import router

    k = db.one("SELECT * FROM k_insights WHERE id=%s", (iid,))
    if not k:
        return {}
    n = db.one("SELECT count(*) n FROM k_sources WHERE insight_id=%s", (iid,))["n"]
    if not force and not analysis_stale(k, n):
        return {"analysis": k["analysis"], "fresh": False, "capped": False}
    today = db.one("SELECT count(*) n FROM k_insights WHERE analysis_at > now() - interval '24 hours'")["n"]
    if today >= ANALYSES_PER_DAY and not force:
        return {"analysis": k["analysis"], "fresh": False, "capped": True}

    # Bounded reading: the five newest sources' opening paragraphs.
    docs = db.query("""SELECT d.source, d.title, coalesce(d.published_at, d.fetched_at) AS at, left(d.body, 900) AS lead
                       FROM k_sources s JOIN documents d ON d.id=s.doc_id WHERE s.insight_id=%s
                       ORDER BY coalesce(d.published_at, d.fetched_at) DESC LIMIT 5""", (iid,))
    links = db.query("""SELECT o.claim FROM k_links l JOIN k_insights o ON o.id = CASE WHEN l.a=%s THEN l.b ELSE l.a END
                        WHERE (l.a=%s OR l.b=%s) AND o.status IN ('live','contested') ORDER BY l.p DESC LIMIT 6""",
                     (iid, iid, iid))
    try:
        from signals import storycharts

        catalogue = storycharts.instruments()
    except Exception:  # noqa: BLE001
        catalogue = []
    user = (f"Today is {datetime.now(timezone.utc):%d %B %Y}.\n\nMEMORY ({TYPES.get(k['kind'], ('',))[0]}): {k['claim']}\n"
            + (f"Why it matters: {k['why']}\n" if k["why"] else "")
            + (f"Reasoning so far: {k['reasoning']}\n" if k["reasoning"] else "")
            + (f"Evidence: {k['evidence']}\n" if k["evidence"] else "")
            + "\nSOURCES (newest first, opening paragraphs):\n"
            + "\n\n".join(f"- {d['at']:%d %b} · {d['source']}: {d['title']}\n  {(d['lead'] or '').strip()}" for d in docs)
            + ("\n\nCONNECTED MEMORIES:\n" + "\n".join(f"- {l['claim']}" for l in links) if links else "")
            + ("\n\nINSTRUMENTS you may name for the chart: " + ", ".join(catalogue) if catalogue else ""))
    try:
        payload, _ = router.complete_json(
            "premium", premium_site="map_analysis",
            system=("You are the senior analyst of a private macro newspaper. Write the analysis behind one "
                    "piece of knowledge for a reader who follows markets and business. Be specific: numbers, "
                    "names, dates, channels of transmission. Explain the world, never the sources. "
                    "No buy or sell advice."),
            user=user, schema=_ANALYSIS_SCHEMA, purpose="knowledge.analyse", max_tokens=1600)
    except Exception as exc:  # noqa: BLE001
        log.warning("analysis of memory %s failed: %s", iid, exc)
        return {"analysis": k["analysis"], "fresh": False, "capped": False, "error": str(exc)[:200]}
    series = [s for s in (payload.get("series") or []) if s in catalogue][:2]
    analysis = {key: (payload.get(key) or "").strip()[:1400] for key in ("now", "why", "markets", "change")}
    db.execute("UPDATE k_insights SET analysis=%s, analysis_at=now(), analysis_n=%s, series=%s WHERE id=%s",
               (json.dumps(analysis), n, series or None, iid))
    return {"analysis": analysis, "fresh": True, "capped": False}


def search(q: str, limit: int = 8) -> dict:
    """Words first (fast, exact), then meaning when words find little."""
    if len(q) < 2:
        return {"memories": [], "topics": [], "domains": []}
    like = f"%{q}%"
    mems = db.query("""SELECT k.id, k.claim, k.kind, t.title AS topic, coalesce(t.parent_id,0) AS domain_id
                       FROM k_insights k LEFT JOIN k_clusters t ON t.id=k.topic_id
                       WHERE k.status IN ('live','contested') AND (k.claim ILIKE %s OR k.why ILIKE %s)
                       ORDER BY k.confidence DESC LIMIT %s""", (like, like, limit))
    if len(mems) < 3:
        try:
            from memory import embed as emb

            v = emb.embed([q])[0]
            seen = {m["id"] for m in mems}
            for r in db.query("""SELECT k.id, k.claim, k.kind, t.title AS topic, coalesce(t.parent_id,0) AS domain_id
                                 FROM k_insights k LEFT JOIN k_clusters t ON t.id=k.topic_id
                                 WHERE k.status IN ('live','contested') AND k.embedding IS NOT NULL
                                 ORDER BY k.embedding <=> %s::vector LIMIT %s""", (_vec(v), limit)):
                if r["id"] not in seen:
                    mems.append(r)
        except Exception as exc:  # noqa: BLE001
            log.warning("map search by meaning failed: %s", exc)
    tops = db.query("""SELECT t.id, t.title, coalesce(t.parent_id,0) AS domain_id, array_length(t.members,1) AS n
                       FROM k_clusters t WHERE t.level=2 AND t.status='live' AND t.title ILIKE %s LIMIT 5""", (like,))
    doms = db.query("""SELECT id, title FROM k_clusters WHERE level=1 AND status='live' AND title ILIKE %s LIMIT 4""", (like,))
    return {"memories": mems[:limit], "topics": tops, "domains": doms}


def _chart_for(k: dict) -> dict | None:
    if not k.get("series"):
        return None
    from signals import storycharts

    syms = list(k["series"])
    return storycharts.build({"kind": "price" if len(syms) == 1 else "compare", "symbols": syms, "days": 180},
                             f"mem_{k['id']}")


def insight(iid: int) -> dict:
    k = db.one("""SELECT k.*, t.title AS topic, d.title AS domain, coalesce(d.id, 0) AS domain_id FROM k_insights k
                  LEFT JOIN k_clusters t ON t.id=k.topic_id LEFT JOIN k_clusters d ON d.id=t.parent_id
                  WHERE k.id=%s""", (iid,))
    if not k:
        return {}
    chain, cur = [], iid
    while len(chain) < 6:
        p = db.one("SELECT id, claim, status_note, status_at FROM k_insights WHERE superseded_by=%s", (cur,))
        if not p:
            break
        chain.append({"id": p["id"], "claim": p["claim"], "note": p["status_note"],
                      "when": f"{p['status_at']:%d %b}" if p["status_at"] else ""})
        cur = p["id"]
    conflict = db.one("SELECT id, claim, status FROM k_insights WHERE id=%s", (k["contradicts"],)) if k["contradicts"] else None
    links = db.query(
        """SELECT o.id, o.claim, t.title AS topic, d.title AS domain, coalesce(d.id, 0) AS domain_id, l.p FROM k_links l
           JOIN k_insights o ON o.id = CASE WHEN l.a=%s THEN l.b ELSE l.a END
           LEFT JOIN k_clusters t ON t.id = o.topic_id LEFT JOIN k_clusters d ON d.id = t.parent_id
           WHERE (l.a=%s OR l.b=%s) AND o.status IN ('live','contested') ORDER BY l.p DESC LIMIT 8""",
        (iid, iid, iid))
    # Sources are linked, not summarised: the newest few, the outlets, a count.
    srcs = db.query(
        """SELECT d.title, d.url, d.source, coalesce(d.published_at, d.fetched_at) AS at
           FROM k_sources s JOIN documents d ON d.id = s.doc_id WHERE s.insight_id=%s
           ORDER BY coalesce(d.published_at, d.fetched_at) DESC LIMIT 8""", (iid,))
    outlets = db.query("""SELECT d.source, count(*) AS n FROM k_sources s JOIN documents d ON d.id = s.doc_id
                          WHERE s.insight_id=%s GROUP BY 1 ORDER BY 2 DESC""", (iid,))
    stories = db.query("SELECT id, title FROM threads WHERE id = ANY(%s)", (k["thread_ids"] or [],))
    left = k["shelf_days"] - (datetime.now(timezone.utc) - k["last_confirmed"]).days
    return {
        "id": k["id"], "claim": k["claim"], "why": k["why"], "kind": k["kind"],
        "reasoning": k["reasoning"], "evidence": k["evidence"],
        "topic_id": k["topic_id"] or 0, "domain_id": k["domain_id"],
        "analysis": k.get("analysis"), "analysis_at": k.get("analysis_at"),
        "analysis_stale": analysis_stale(k, sum(o["n"] for o in outlets)),
        "chart": _chart_for(k),
        "source_count": sum(o["n"] for o in outlets),
        "outlets": [{"name": o["source"], "n": o["n"]} for o in outlets[:10]],
        "type": TYPES.get(k["kind"], (k["kind"],))[0], "status": k["status"], "note": k["status_note"],
        "confidence": round(k["confidence"] or 0, 2), "section": sections.title(k["section"] or "world"),
        "domain": k["domain"], "topic": k["topic"], "regions": k["regions"], "confirmations": k["confirmations"],
        "first_seen": f"{k['first_seen']:%d %b %Y}", "last_confirmed": f"{k['last_confirmed']:%d %b %Y}",
        "shelf_days": k["shelf_days"], "days_left": max(0, left), "replaced_by": k["superseded_by"],
        "history": chain,
        "conflict": {"id": conflict["id"], "claim": conflict["claim"], "status": conflict["status"]} if conflict else None,
        "links": [{"id": l["id"], "claim": l["claim"], "topic": l["topic"], "domain": l["domain"], "domain_id": l["domain_id"],
                   "where": " › ".join(x for x in (l["domain"], l["topic"]) if x)}
                  for l in links],
        "sources": [{"title": s["title"], "url": s["url"], "source": s["source"], "when": f"{s['at']:%d %b}"} for s in srcs],
        "stories": [{"id": s["id"], "title": s["title"]} for s in stories],
    }
