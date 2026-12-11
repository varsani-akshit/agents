"""System 2 writes the paper: research, section desks, the editor-in-chief.

  research  Gemini with Google Search, for the front-page stories only: the
            latest facts and the context the feeds miss.
  desk      DeepSeek V3.2, one per section, in parallel: each story's piece
            from its thread, timeline, sources and the living files.
  editor    GPT-5.5, once: the front page, Connections, Futures, the big
            picture and the watch list. The only premium call in the paper.

Every desk writes in one register — a serious paper written for one reader who
wants to understand, not to trade. No buy or sell advice anywhere.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import db
from brain import agent_gemini, router
from paper import dossiers, sections, threads

log = logging.getLogger("mia.paper.desks")

VOICE = """Write like the best of the Financial Times and The Economist, for one
reader who wants to understand the world and money, not to trade. Plain, exact,
unhurried English. Every claim specific: who, what, how much, when (with the
date). Explain the mechanism — why one thing leads to another — rather than
asserting that it does. Define a term the first time it matters. No hype, no
clichés, no "in a move that", no "amid". Numbers come from the material given;
never invent a figure, a quote or a source. Never recommend buying or selling
anything: this paper explains, it does not advise.

Every story is read through business and markets: what it does to prices,
rates, currencies, commodities, earnings, trade or capital flows, and through
what channel. Nature and climate appear only through their economic effects."""

_CHART = {
    "type": "object",
    "description": "optional: one chart from measured market data that would show this story; omit if none helps",
    "properties": {
        "kind": {"type": "string", "enum": ["price", "compare", "performance"]},
        "symbols": {"type": "array", "items": {"type": "string"}},
        "days": {"type": "integer"},
        "title": {"type": "string"},
        "why": {"type": "string"},
    },
}

_STORY = {
    "type": "object",
    "properties": {
        "thread_id": {"type": "integer"},
        "headline": {"type": "string", "description": "the development as a finding, under 14 words"},
        "standfirst": {"type": "string", "description": "one sentence that tells the reader why to read on"},
        "summary": {"type": "string", "description": "the story in 2-3 sentences, under 60 words: what happened with the key number and date, and why it matters. The reader who stops here must still have the news"},
        "takeaway": {"type": "string", "description": "one sentence under 25 words: what it means for markets or business, which way and through what channel"},
        "also": {"type": "array", "description": "other stories in the list that are facets of this same move, folded in here instead of written separately: one line each, under 25 words, with the number", "items": {
            "type": "object",
            "properties": {"thread_id": {"type": "integer"}, "line": {"type": "string"}},
            "required": ["thread_id", "line"]}},
        "body": {"type": "string", "description": "markdown, the piece itself: what happened, the facts and numbers with dates, the context from the story so far"},
        "why_it_matters": {"type": "string", "description": "2-3 sentences: the mechanism, and who and what it reaches"},
        "connects": {"type": "string", "description": "1-2 sentences linking it to other stories or to the past weeks, only where the link is real; empty otherwise"},
        "markets": {"type": "string", "description": "2-3 sentences: what it means for markets and business — which prices, rates, currencies, sectors or companies, which direction, through what channel. Explain; never advise"},
        "what_next": {"type": "string", "description": "1-2 sentences: what to watch and the paths it could take"},
        "chart": _CHART,
    },
    "required": ["thread_id", "headline", "summary", "takeaway", "standfirst", "body", "why_it_matters", "markets", "what_next"],
}


# ────────────────────────────────── material ────────────────────────────────
def material(t: dict, since: datetime, docs: int = 6) -> dict:
    """Everything a writer may use about one story."""
    srcs = db.query(
        """SELECT title, summary, source, url, coalesce(published_at, fetched_at) AS at
           FROM documents WHERE thread_id=%s AND adds_news
           ORDER BY source_tier, coalesce(published_at, fetched_at) DESC LIMIT %s""",
        (t["id"], docs))
    return {
        "thread_id": t["id"],
        "story": t["title"],
        "story_so_far": t.get("summary"),
        "regions": t.get("regions"),
        "section": t.get("section"),
        "since_last_paper": [f"{e['happened']:%d %b %H:%M} · {e['line']} ({e.get('source') or ''})"
                             for e in reversed(threads.timeline(t["id"], 10))
                             if e["happened"] > since],
        "earlier": [f"{e['happened']:%d %b} · {e['line']}"
                    for e in reversed(threads.timeline(t["id"], 16)) if e["happened"] <= since][-6:],
        "sources": [{"title": s["title"], "summary": s["summary"], "source": s["source"],
                     "url": s["url"], "at": f"{s['at']:%d %b %H:%M}"} for s in srcs],
        # Other stories that are this same move: written into this piece as
        # `also` lines, never as pieces of their own.
        "fold_in": [{"thread_id": f["id"], "story": f["title"], "latest": (f.get("summary") or "")[:500],
                     "since_last_paper": [e["line"] for e in reversed(threads.timeline(f["id"], 4))
                                          if e["happened"] > since]}
                    for f in t.get("facets") or []],
    }


def fold(stories: list[dict], by_thread: dict[int, dict]) -> list[dict]:
    """Keep only `also` lines for the stories grouped under each piece, and
    add a plain line for any the writer left out, so nothing grouped is lost."""
    for st in stories:
        lead = by_thread.get(st.get("thread_id")) or {}
        facets = {f["id"]: f for f in lead.get("facets") or []}
        kept = [a for a in st.get("also") or [] if a.get("thread_id") in facets and (a.get("line") or "").strip()]
        have = {a["thread_id"] for a in kept}
        kept += [{"thread_id": fid, "line": f["title"]} for fid, f in facets.items() if fid not in have]
        st["also"] = kept
    return stories


# ────────────────────────────────── research ────────────────────────────────
_RESEARCH = """You are a researcher for a morning newspaper. For the story below,
search the live web and report, as compact notes: (1) the latest facts — what
exactly happened, with numbers, dates and who said what; (2) the context a
reader needs — the background, the history, comparable past episodes; (3) the
range of informed views on what happens next. Prefer primary sources and wire
services. Only cite URLs you actually saw. Plain notes, no essay."""


def research(t: dict, since: datetime) -> dict:
    m = material(t, since, docs=4)
    result = agent_gemini.run_agent(
        system=_RESEARCH,
        user_message=json.dumps(m, ensure_ascii=False, default=str)
        + f"\n\nToday is {datetime.now(timezone.utc):%d %B %Y}.",
        model="gemini-flash-latest",
        purpose=f"paper.research.{t['id']}",
        max_turns=4, max_tokens=6000, effort="low", use_web_search=True)
    return {"thread_id": t["id"], "notes": (result.get("text") or "")[:9000],
            "citations": result.get("citations", [])[:12]}


# ─────────────────────────────── fallback column ────────────────────────────
_COLUMN = f"""You are the columnist of a personal morning newspaper. The Claude
overnight desk did not file tonight, so you write the column instead.

Choose ONE subject where deep research adds the most: a story whose mechanism
is misunderstood, a slow trend reaching a turning point, or a link between two
stories that others treat separately. The paper's front page is given; do not
simply retell it. Search the live web properly (primary sources, real numbers
with dates), then write 700-1,000 words: the mechanism, the history that
matters, two or three ways it could develop and what would show which is
happening. Cite sources inline as markdown links.

Return the column in markdown. The first line is the headline, starting "# ".

{VOICE}"""


def column(front: list[dict]) -> dict | None:
    """The column, written in-house: Gemini Pro with Google Search."""
    result = agent_gemini.run_agent(
        system=_COLUMN,
        user_message=f"Today: {datetime.now(timezone.utc):%A %d %B %Y}.\nToday's front page: "
        + "; ".join(t["title"] for t in front),
        model="gemini-pro-latest", purpose="paper.column",
        max_turns=6, max_tokens=12000, effort="medium", use_web_search=True)
    text = (result.get("text") or "").strip()
    if len(text) < 1500:
        return None
    first, _, rest = text.partition("\n")
    title = first.lstrip("# ").strip() if first.startswith("#") else "From the research desk"
    body = rest.strip() if first.startswith("#") else text
    return {"title": title[:200], "body": body, "by": "in-house"}


# ─────────────────────────────────── desks ──────────────────────────────────
def desk(section: str, stories: list[dict], briefs: list[dict], since: datetime,
         context: dict, front: list[str] | None = None) -> dict:
    """One section, written by DeepSeek. Returns {stories, briefs}."""
    title = sections.title(section)
    extra = ""
    if section in ("markets", "money"):
        extra = ("\n\n# Measured markets (authoritative numbers)\n"
                 + json.dumps(context.get("slim", {}), default=str)[:12000])
    if section == "markets":
        extra += ("\n\nThis section always opens with a markets wrap: what moved overnight "
                  "across stocks, bonds, currencies, commodities and crypto, and why, from the "
                  "measured data above. Give it thread_id 0 if no story covers it.")
    regions = sorted({r for s in stories + briefs for r in (s.get("regions") or [])})
    files = dossiers.brief([dossiers.REGION_KEYS[r] for r in regions if r in dossiers.REGION_KEYS], 600)
    user = f"""# Section: {title}
Today: {datetime.now(timezone.utc):%A %d %B %Y}. The reader lives in Melbourne,
and cares most about the United States, Australia and India; the rest of the
world still matters.

# Stories to write in full (most important first)
{json.dumps([material(s, since) for s in stories], ensure_ascii=False, default=str)}

# Stories for one-line briefs
{json.dumps([{"thread_id": b["id"], "story": b["title"], "latest": b.get("summary", "")[:400]} for b in briefs], ensure_ascii=False, default=str)}

# Already on today's front page (do not write these again)
{json.dumps(front or [], ensure_ascii=False)}

# The living files on the countries these touch
{files}{extra}

Chart requests may name: {context.get('chart_catalogue', '')}

The reader wants the most news in the least time. Every story leads with its
summary (2-3 sentences) and takeaway (one line): most mornings that is all he
reads. The body, why it matters, what next and the connection sit under "Read
more" for when he wants depth: write them in full, as a complete piece that
explains, with every fact the material supports. Only the summary is short.

Some stories come with `fold_in`: other stories that are the same move (the
dollar rising, gold falling with it, an index dropping). Write the piece about
the move and its cause, and give each fold_in story one `also` line with its
number. Their facts also belong in the full body, each with its own paragraph
where it adds something: folding a story in must never lose its news. `also`
holds only those; leave it empty otherwise. A story that repeats
a front-page story is not written: if it adds a fact, make it a one-line brief.

Write each body at 180 words or more, with no upper limit: as long as the news
and the material genuinely support, longer when it folds other stories in. The
facts and numbers with dates, then the context and the mechanism. A thin story
gets a shorter piece, not padding. Write every story you are given that has real news; do not
drop one to save space. Write the briefs as
one sentence each, under 30 words, leading with what happened."""
    schema = {
        "type": "object",
        "properties": {
            "stories": {"type": "array", "items": _STORY},
            "briefs": {"type": "array", "items": {
                "type": "object",
                "properties": {"thread_id": {"type": "integer"}, "line": {"type": "string"}},
                "required": ["thread_id", "line"]}},
        },
        "required": ["stories", "briefs"],
    }
    payload, spec = router.complete_json(
        "desk", system=f"You are the {title} desk of a personal morning newspaper.\n\n{VOICE}",
        user=user, schema=schema, purpose=f"paper.desk.{section}", max_tokens=20000)
    payload["model"] = spec
    return payload


# ─────────────────────────────────── editor ─────────────────────────────────
_EDITOR = f"""You are the editor-in-chief of a personal morning newspaper written
for one reader in Melbourne. His aim: after reading you each morning, to be the
best-informed person he knows on the forces that move the world and money —
the internal political order and disorder of countries, the external order
between them, the debt, credit, money and fiscal cycles, interest rates,
companies, capital flows, technology, and acts of nature where they move
supply or prices. He cares most about
the United States, Australia and India, but the world matters.

You write four things only you can write, because only you see everything:

1. THE FRONT PAGE — the three to five stories that matter most today, in full
   (400 words of body or more each, as long as the story deserves, under a 2-3 sentence summary and a one-line
   takeaway that carry the news on their own; the full piece sits under Read
   more). A front story's `fold_in` stories are the same move: give each one
   `also` line with its number, and cover their facts in the body. For each: what happened, precisely; why it matters,
   by mechanism; what it means for markets and business; what it connects to across the paper and the past weeks; and
   what could follow, as paths not predictions. Use the research notes for
   facts and context the feeds missed.

2. CONNECTIONS — links across today's stories and the past weeks that an
   ordinary reader would miss. Candidate pairs have been screened as plausible;
   keep every link you can argue from the evidence, and state the evidence.
   Look widely: across sections, countries and asset classes, and in the
   measured relationships between markets (a correlation that has flipped or
   broken down is news). Most days have four to eight real links; a weak one
   is still worse than none.

3. FUTURES — the forecast ledger. Open forecasts come with the signposts the
   news has hit since yesterday: revise their odds where the evidence moved
   them (say why), resolve any whose question has been answered, and add at
   most three new forecasts for today's biggest uncertainties. A forecast is a
   checkable question with a date, two to four mutually exclusive scenarios
   whose probabilities sum to 1, and two or three concrete signposts each.

4. THE BIG PICTURE — one idea from a lasting framework (the long-term debt
   cycle, the internal order and disorder cycle, reserve-currency status,
   productivity and technology, the changing world order) taught through
   today's news in 250-400 words. Do not repeat one taught in the last week.

Plus the day's title and standfirst for the masthead, and the watch list:
the scheduled events of the coming days that matter, from the calendar given.

{VOICE}"""

_EDITOR_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "the day's headline for the masthead"},
        "standfirst": {"type": "string", "description": "two sentences: what today's paper is about"},
        "front": {"type": "array", "items": _STORY},
        "connections": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "thread_ids": {"type": "array", "items": {"type": "integer"}},
                "body": {"type": "string", "description": "markdown, 80-180 words: the link and why it matters"},
                "evidence": {"type": "string", "description": "the facts that support the link"},
            },
            "required": ["title", "thread_ids", "body", "evidence"]}},
        "forecasts_new": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "integer"},
                "question": {"type": "string"},
                "resolve_by": {"type": "string", "description": "YYYY-MM-DD"},
                "scenarios": {"type": "array", "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "p": {"type": "number"},
                                   "signposts": {"type": "array", "items": {"type": "string"}}},
                    "required": ["name", "p", "signposts"]}},
                "why": {"type": "string"},
            },
            "required": ["question", "resolve_by", "scenarios", "why"]}},
        "forecasts_update": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "integer"},
                           "scenarios": {"type": "array", "items": {
                               "type": "object",
                               "properties": {"name": {"type": "string"}, "p": {"type": "number"}},
                               "required": ["name", "p"]}},
                           "why": {"type": "string"}},
            "required": ["id", "scenarios", "why"]}},
        "forecasts_resolve": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "integer"}, "outcome": {"type": "string"},
                           "why": {"type": "string"}},
            "required": ["id", "outcome", "why"]}},
        "big_picture": {"type": "object", "properties": {
            "title": {"type": "string"}, "framework": {"type": "string"},
            "body": {"type": "string"}}, "required": ["title", "body"]},
        "watch": {"type": "array", "items": {
            "type": "object",
            "properties": {"when": {"type": "string"}, "what": {"type": "string"},
                           "why": {"type": "string"}},
            "required": ["when", "what", "why"]}},
    },
    "required": ["title", "standfirst", "front", "connections", "forecasts_new",
                 "forecasts_update", "forecasts_resolve", "big_picture", "watch"],
}


def editor(*, front: list[dict], research_notes: list[dict], headlines: list[dict],
           links: list[dict], forecasts: list[dict], signposts: list[dict],
           calendar: list[dict], recent_titles: list[str], recent_lessons: list[str],
           since: datetime, context: dict, outside: list[dict] | None = None) -> tuple[dict, str, float]:
    started = datetime.now(timezone.utc)
    user = f"""Today: {started:%A %d %B %Y}.

# Front-page stories, in order of System 1's ranking
{json.dumps([material(t, since) for t in front], ensure_ascii=False, default=str)}

# Research notes on them (live web)
{json.dumps(research_notes, ensure_ascii=False, default=str)[:40000]}

# Everything else in today's paper (for Connections)
{json.dumps(headlines, ensure_ascii=False, default=str)[:12000]}

# Candidate connections, screened as plausible by System 1
{json.dumps(links, ensure_ascii=False, default=str)[:8000]}

# Open forecasts, and the signposts hit since yesterday
{json.dumps([{"id": f["id"], "question": f["question"], "resolve_by": str(f["resolve_by"]),
              "scenarios": f["scenarios"], "story": f.get("thread_title")} for f in forecasts],
            ensure_ascii=False, default=str)[:12000]}
Signposts hit: {json.dumps(signposts, ensure_ascii=False, default=str)[:6000]}

# The living files
{dossiers.brief(chars=700)}

# Measured markets
{json.dumps(context.get('slim', {}), default=str)[:6000]}

# Measured relationships between markets (rolling correlations, now and earlier)
{json.dumps(context.get('relations', []), ensure_ascii=False, default=str)[:6000]}

# Calendar, the coming days
{json.dumps(calendar, ensure_ascii=False, default=str)[:5000]}

# Recent papers' titles (do not repeat yourself)
{json.dumps(recent_titles, ensure_ascii=False)}
# Big-picture lessons already taught this week
{json.dumps(recent_lessons, ensure_ascii=False)}

# From the overnight research desk (written independently, overnight)
{json.dumps(outside or [], ensure_ascii=False, default=str)[:30000] or "(nothing tonight)"}
Use its research where it adds facts or context; columns among it are printed
under their own heading, so do not repeat their argument.

Chart requests may name: {context.get('chart_catalogue', '')}"""
    payload, spec = router.complete_json(
        "premium", premium_site="paper_editor", system=_EDITOR, user=user,
        schema=_EDITOR_SCHEMA, purpose="paper.editor", max_tokens=24000)
    usd = db.one("""SELECT coalesce(sum(usd),0) s FROM api_calls
                    WHERE purpose LIKE 'paper.editor%%' AND created_at >= %s""", (started,))["s"]
    return payload, spec, float(usd)


# ───────────────────────────── connection screening ─────────────────────────
def screen_links(ranked: list[dict], top: int = 40, keep: int = 18) -> list[dict]:
    """Pairs among the top stories that System 1 finds plausibly linked.

    Pairs are proposed by code — different sections, related by vector
    similarity in a middle band (too similar is the same story; too far is
    noise) — and judged by Decision-1 before the editor ever sees them.
    """
    from brain import judge

    ids = [r["id"] for r in ranked[:top]]
    if len(ids) < 2:
        return []
    pairs = db.query(
        """SELECT a.id AS a, b.id AS b, a.title AS at, b.title AS bt,
                  a.summary AS asum, b.summary AS bsum, a.section AS asec, b.section AS bsec,
                  1 - (a.embedding <=> b.embedding) AS sim
           FROM threads a JOIN threads b ON a.id < b.id
           WHERE a.id = ANY(%s) AND b.id = ANY(%s)
             AND a.embedding IS NOT NULL AND b.embedding IS NOT NULL""", (ids, ids))
    pairs = [p for p in pairs if 0.45 <= p["sim"] <= 0.82 or p["asec"] != p["bsec"]]
    pairs.sort(key=lambda p: p["sim"], reverse=True)
    out = []
    for p in pairs[:40]:
        a = judge.ask(
            f"Story A: {p['at']}. {p['asum'][:500]}\n\nStory B: {p['bt']}. {p['bsum'][:500]}",
            {"link": judge.yesno(
                "Is there a plausible causal or economic link between story A and story B — "
                "one could affect the other, or both are driven by the same force? Answer no "
                "if they merely share a country or a topic.")},
            purpose="link", subject=f"threads:{p['a']}-{p['b']}")
        prob = (a.get("link") or {}).get("p") or 0
        if prob >= 0.6:
            out.append({"a": p["a"], "b": p["b"], "a_title": p["at"], "b_title": p["bt"],
                        "p": round(prob, 2)})
    out.sort(key=lambda x: x["p"], reverse=True)
    return out[:keep]
