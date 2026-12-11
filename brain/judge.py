"""System 1: judgements, not prose.

Every narrow decision in the newspaper goes through here: is this article worth
the paper, which section, which thread, is it new, how big is this story, has a
signpost been hit. The answer is a number or a label, never a paragraph.

The judge is Decision-1 (brain/decide.py): one output token, ~$0.04 per
million input tokens, many questions per call. When it is unsure, or missing,
the same typed questions go to System 2 (the router's `judge` chain — GPT-5.4
mini first) through structured output. Decision-1 is a legacy deployment that
retires on 4 Feb 2027, so callers ask the *role*, never the model: a successor
slots in by configuration.

Three question types, one answer shape each:

  yesno(instructions)                    -> {"p": 0.0-1.0}
  choice(instructions, {label: meaning}) -> {"choice": label, "confidence": p, "probabilities": {...}}
  scale(instructions, [anchor, ...])     -> {"score": 0-10, "index": 0..n-1 (expected)}

Every answer is written to `judgements`. Two per cent of questions also keep
their text and definition, so `audit()` can have System 2 re-judge them and the
status page can show how often the two systems agree.
"""
from __future__ import annotations

import json
import logging
import os
import random
from typing import Any

import db
from brain import decide

log = logging.getLogger("mia.judge")

AUDIT_RATE = float(os.getenv("MIA_JUDGE_AUDIT_RATE", "0.02"))
# Yes/no answers inside this band, and choices below this confidence, go to
# System 2. Outside it, the cheap answer stands.
UNSURE_LOW, UNSURE_HIGH = 0.35, 0.65
UNSURE_CHOICE = 0.5
MAX_QUESTIONS = 24      # per Decision-1 call; larger sets are split


# ───────────────────────────────── questions ────────────────────────────────
def yesno(instructions: str) -> dict:
    return {"type": "noul", "instructions": instructions}


def choice(instructions: str, options: dict[str, str]) -> dict:
    return {"type": "choice", "instructions": instructions, "criteria": dict(options)}


def scale(instructions: str, anchors: list[str]) -> dict:
    """Ordered anchors, lowest first. The answer is scaled to 0-10."""
    return {"type": "score", "instructions": instructions, "criteria": list(anchors)}


# ───────────────────────────────── answers ──────────────────────────────────
def _normalise(q: dict, raw: dict) -> dict | None:
    if not raw:
        return None
    t = q["type"]
    if t == "noul":
        p = raw.get("noul", raw.get("p"))
        return None if p is None else {"p": float(p)}
    if t == "choice":
        c = raw.get("choice")
        if c not in q["criteria"]:
            return None
        return {"choice": c, "confidence": float(raw.get("confidence") or 0),
                "probabilities": raw.get("probabilities") or {}}
    if t == "score":
        n = len(q["criteria"])
        idx = raw.get("score")
        if idx is None:
            return None
        idx = float(idx)
        return {"index": idx, "score": round(10 * idx / max(n - 1, 1), 2)}
    return None


def _unsure(q: dict, a: dict | None) -> bool:
    if a is None:
        return True
    if q["type"] == "noul":
        return UNSURE_LOW <= a["p"] <= UNSURE_HIGH
    if q["type"] == "choice":
        return a["confidence"] < UNSURE_CHOICE
    return False   # a scale is already an expectation; there is no "unsure" to escalate


# ──────────────────────────────── System 2 ──────────────────────────────────
def _system2(state: str, questions: dict[str, dict], purpose: str) -> tuple[dict, str]:
    """The same typed questions, answered by a reasoning model in JSON."""
    from brain import router

    props, lines = {}, []
    for qid, q in questions.items():
        if q["type"] == "noul":
            props[qid] = {"type": "number", "description": "probability 0-1 that the answer is yes"}
            lines.append(f"- {qid} (yes/no, answer a probability 0-1): {q['instructions']}")
        elif q["type"] == "choice":
            props[qid] = {"type": "string", "enum": list(q["criteria"])}
            opts = "; ".join(f"{k} = {v}" for k, v in q["criteria"].items())
            lines.append(f"- {qid} (choose one of: {opts}): {q['instructions']}")
        else:
            n = len(q["criteria"])
            props[qid] = {"type": "integer", "minimum": 0, "maximum": n - 1}
            opts = "; ".join(f"{i} = {a}" for i, a in enumerate(q["criteria"]))
            lines.append(f"- {qid} (scale, answer the number: {opts}): {q['instructions']}")
    schema = {"type": "object", "properties": props, "required": list(props)}
    payload, spec = router.complete_json(
        "judge",
        system="You answer narrow questions about a text, exactly and without commentary. "
               "Judge only from the text given.",
        user=f"# Text\n{state[:20000]}\n\n# Questions\n" + "\n".join(lines),
        schema=schema, purpose=f"{purpose}.s2", max_tokens=400 + 40 * len(questions),
    )
    out = {}
    for qid, q in questions.items():
        v = payload.get(qid)
        if v is None:
            continue
        if q["type"] == "noul":
            out[qid] = {"p": max(0.0, min(1.0, float(v)))}
        elif q["type"] == "choice":
            if v in q["criteria"]:
                out[qid] = {"choice": v, "confidence": 1.0, "probabilities": {v: 1.0}}
        else:
            idx = float(v)
            out[qid] = {"index": idx, "score": round(10 * idx / max(len(q["criteria"]) - 1, 1), 2)}
    return out, spec


# ───────────────────────────────── ask ──────────────────────────────────────
def ask(state: str, questions: dict[str, dict], *, purpose: str,
        subject: str | None = None, escalate: bool = True) -> dict[str, dict]:
    """Answer every question about `state`. Returns {qid: answer}.

    Never raises for a model failure: a question nobody could answer is simply
    absent from the result, and callers treat absence as "no judgement".
    """
    answers: dict[str, dict] = {}
    model: dict[str, str] = {}
    escalated: set[str] = set()

    ids = list(questions)
    for i in range(0, len(ids), MAX_QUESTIONS):
        chunk = {k: questions[k] for k in ids[i:i + MAX_QUESTIONS]}
        try:
            raw = decide.ask(state, chunk, purpose=purpose)
            for qid, q in chunk.items():
                a = _normalise(q, raw.get(qid) or {})
                if a is not None:
                    answers[qid] = a
                    model[qid] = decide.deployment()
        except decide.DecisionError as exc:
            log.warning("%s: System 1 unavailable (%s); System 2 answers", purpose, str(exc)[:120])

    todo = {k: q for k, q in questions.items()
            if k not in answers or (escalate and _unsure(q, answers.get(k)))}
    if todo:
        try:
            s2, spec = _system2(state, todo, purpose)
            for qid, a in s2.items():
                answers[qid] = a
                model[qid] = spec
                escalated.add(qid)
        except Exception as exc:  # noqa: BLE001 - a judgement is optional, never fatal
            from brain import client

            if isinstance(exc, client.BudgetExceeded):
                raise
            log.warning("%s: System 2 failed too: %s", purpose, str(exc)[:160])

    _record(purpose, subject, questions, answers, model, escalated, state)
    return answers


def _record(purpose, subject, questions, answers, model, escalated, state) -> None:
    rows = []
    for qid, a in answers.items():
        sampled = random.random() < AUDIT_RATE
        rows.append((purpose, subject, qid, json.dumps(a), model.get(qid, "?"), qid in escalated,
                     json.dumps(questions[qid]) if sampled else None,
                     state[:6000] if sampled else None))
    if not rows:
        return
    try:
        db.executemany(
            """INSERT INTO judgements (purpose, subject, question, answer, model, escalated, qdef, state)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", rows)
    except Exception as exc:  # noqa: BLE001 - the ledger must not break the judgement
        log.warning("judgement not recorded: %s", exc)


# ───────────────────────────────── audit ────────────────────────────────────
def agrees(q: dict, a: dict, b: dict) -> bool:
    if q["type"] == "noul":
        return (a["p"] >= 0.5) == (b["p"] >= 0.5)
    if q["type"] == "choice":
        return a["choice"] == b["choice"]
    return abs(a["index"] - b["index"]) <= 1


def audit(limit: int = 60) -> dict:
    """Have System 2 re-judge the sampled System 1 answers. Nightly."""
    rows = db.query(
        """SELECT id, purpose, question, answer, qdef, state FROM judgements
           WHERE audit IS NULL AND state IS NOT NULL AND NOT escalated
             AND created_at > now() - interval '3 days'
           ORDER BY created_at DESC LIMIT %s""", (limit,))
    done = agree = 0
    for r in rows:
        q = r["qdef"]
        try:
            s2, spec = _system2(r["state"], {r["question"]: q}, "judge.audit")
        except Exception as exc:  # noqa: BLE001
            from brain import client

            if isinstance(exc, client.BudgetExceeded):
                break
            log.warning("audit of judgement %s failed: %s", r["id"], exc)
            continue
        b = s2.get(r["question"])
        if b is None:
            continue
        ok = agrees(q, r["answer"], b)
        db.execute("UPDATE judgements SET audit=%s WHERE id=%s",
                   (json.dumps({"answer": b, "model": spec, "agrees": ok}), r["id"]))
        done += 1
        agree += ok
    return {"audited": done, "agreed": agree,
            "rate": round(agree / done, 3) if done else None}


def agreement(days: int = 14) -> list[dict[str, Any]]:
    """Agreement between System 1 and System 2 by purpose, for the status page."""
    return db.query(
        """SELECT purpose, count(*) AS n,
                  round(avg(CASE WHEN (audit->>'agrees')::boolean THEN 1 ELSE 0 END)::numeric, 3) AS rate
           FROM judgements WHERE audit IS NOT NULL AND created_at > now() - make_interval(days => %s)
           GROUP BY purpose ORDER BY n DESC""", (days,))
