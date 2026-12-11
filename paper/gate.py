"""System 1's gate: every new article is judged before any model reads it.

One Decision-1 call per article asks seven questions at once: does it bear on
business and markets, can it name what it moves, is it opinion, which section, and does it concern each of the
reader's three priority regions. Articles that fail the gate are never
embedded, extracted or threaded, which is where most of the corpus's model
spend used to go.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor

import db
from brain import judge, observe
from paper import sections

log = logging.getLogger("mia.paper.gate")

KEEP = 0.5          # P(matters) and P(market link) at or above this pass
MARKET_FLOOR = 0.2  # a source of record is dropped only when surely irrelevant to markets
WORKERS = 6         # Decision-1 overloads above this, whatever its quota says
MAX_PER_RUN = 400
GROUP = 4           # articles per Decision-1 call (6 questions each)
FRESH_HOURS = 36    # older articles are settled, not judged

MATTERS = judge.yesno(
    "Does this affect businesses or markets: prices, interest rates, currencies, "
    "commodities, trade, or the earnings of a company or sector, directly or through "
    "policy, politics or geopolitics? Answer no for sport, celebrity, entertainment, "
    "lifestyle, local crime, product reviews, shopping deals, horoscopes, promotional "
    "content, routine price recaps that report no new information, and weather or "
    "natural events that do not disrupt supply, output or prices."
)
MARKET_LINK = judge.yesno(
    "Can you name a specific market, price, rate, currency, commodity, company or "
    "sector this news moves, and the channel through which it moves it? A storm that "
    "shuts refineries or a drought that cuts a harvest counts; a rainfall warning, a "
    "heatwave or a temperature record on its own does not."
)
OPINION = judge.yesno(
    "Is this mainly opinion, commentary, analysis or a forecast, rather than a report "
    "of something that happened, was decided or was announced?"
)


def questions(n: int = 1) -> dict[str, dict]:
    """The gate's questions for `n` articles in one state, ids prefixed a1_, a2_ …"""
    qs = {}
    for i in range(1, n + 1):
        about = f"Article {i}" if n > 1 else "this"
        qs[f"a{i}_matters"] = judge.yesno(f"About {about}: {MATTERS['instructions']}")
        qs[f"a{i}_market"] = judge.yesno(f"About {about}: {MARKET_LINK['instructions']}")
        qs[f"a{i}_opinion"] = judge.yesno(f"About {about}: {OPINION['instructions']}")
        qs[f"a{i}_section"] = judge.choice(
            f"Which section of a newspaper does {about} belong in?", sections.options())
        for code, name in sections.REGIONS.items():
            qs[f"a{i}_r_{code}"] = judge.yesno(
                f"Does {about} directly concern {name}, or materially affect its economy, "
                f"politics or people?")
    return qs


def keep_verdict(p_matters: float | None, p_market: float | None, tier: int | None) -> bool:
    """Both questions must pass. No judgement keeps the article (never lose a
    story to an outage); a source of record passes unless System 1 is sure it
    moves nothing."""
    if tier == 1:
        return p_market is None or p_market >= MARKET_FLOOR
    return (p_matters is None or p_matters >= KEEP) and (p_market is None or p_market >= KEEP)


def _one(doc: dict) -> str:
    return f"{doc['title']}\nSource: {doc['source']}\n{(doc.get('body') or '')[:1200]}"


def _state(docs: list[dict]) -> str:
    if len(docs) == 1:
        return _one(docs[0])
    return "\n\n".join(f"### Article {i}\n{_one(d)}" for i, d in enumerate(docs, 1))


def judge_group(docs: list[dict]) -> list[dict]:
    """Judge up to GROUP articles in one Decision-1 call; store each verdict."""
    # Every question may escalate when System 1 is unsure; in practice only
    # keep/drop is often unsure, and a wrong drop is the costly mistake.
    a = judge.ask(_state(docs), questions(len(docs)), purpose="gate",
                  subject="docs:" + ",".join(str(d["id"]) for d in docs), escalate=True)
    out = []
    for i, doc in enumerate(docs, 1):
        g = lambda k: a.get(f"a{i}_{k}") or {}  # noqa: E731
        p, m = g("matters").get("p"), g("market").get("p")
        keep = keep_verdict(p, m, doc.get("source_tier"))
        regions = [c for c in sections.REGIONS if (g(f"r_{c}").get("p") or 0) >= 0.5]
        section = g("section").get("choice")
        opinion = g("opinion").get("p")
        db.execute(
            """UPDATE documents SET gate=%s, gate_p=%s, section=%s, regions=%s, is_opinion=%s
               WHERE id=%s""",
            (keep, p, section, json.dumps(regions), None if opinion is None else opinion >= 0.5,
             doc["id"]))
        if not keep:
            # Out of the paper: mark it classified so extraction never spends on it.
            db.execute(
                """UPDATE documents SET urgency='Low', urgency_score=1, classified_at=now(),
                     summary=coalesce(summary, 'Gated out by System 1.')
                   WHERE id=%s AND classified_at IS NULL""", (doc["id"],))
        out.append({"id": doc["id"], "keep": keep, "section": section, "regions": regions})
    return out


def settle_old() -> int:
    """Articles too old for the morning paper are not worth a judgement: they
    keep whatever the old classifier decided (kept unless it said Low)."""
    return db.execute(
        """UPDATE documents SET gate = (classified_at IS NOT NULL AND urgency IS DISTINCT FROM 'Low')
           WHERE gate IS NULL AND coalesce(published_at, fetched_at) < now() - make_interval(hours => %s)""",
        (FRESH_HOURS,))


def run(limit: int = MAX_PER_RUN) -> dict:
    """Judge every recent article not yet judged, newest first."""
    settled = settle_old()
    docs = db.query(
        """SELECT id, title, left(body, 1200) AS body, source, source_tier FROM documents
           WHERE gate IS NULL
           ORDER BY coalesce(published_at, fetched_at) DESC LIMIT %s""", (limit,))
    if not docs:
        return {"judged": 0, "settled_old": settled}
    groups = [docs[i:i + GROUP] for i in range(0, len(docs), GROUP)]
    with observe.stage(f"gate({len(docs)})", kind="generic") as sp:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            results = [r for rs in observe.ctx_map(pool, _safe, groups) for r in rs]
        kept = sum(1 for r in results if r["keep"])
        out = {"judged": len(results), "kept": kept, "dropped": len(results) - kept,
               "settled_old": settled}
        sp.set_output(out)
    log.info("gate: %s", out)
    return out


def _safe(docs: list[dict]) -> list[dict]:
    from brain import client

    try:
        return judge_group(docs)
    except client.BudgetExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 - one bad group must not stop the gate
        log.warning("gate failed on docs %s: %s", [d["id"] for d in docs], exc)
        return []
