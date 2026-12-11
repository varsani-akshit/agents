"""Microsoft Decision-1: a model that judges rather than writes.

Given a piece of text (the "state") and named questions, it returns numbers,
not prose: the probability a yes/no condition holds (`noul`), the chosen
option with a probability for each (`choice`), or a position on a scale
(`score`). One call can carry many questions. At about $0.04 per million
input tokens and one output token, it is the cheapest way to ask the same
narrow question of every article in the corpus — which is what news_match
does with the reader's holdings.

The route is not the OpenAI one: POST {resource}/providers/microsoft/v1/systemone
with {"model", "state", "questions": {id: {"type", "instructions", "criteria"?}}}.
That shape was established by probing the live endpoint; Microsoft had not
published a schema the docs search could find.
"""
from __future__ import annotations

import logging
import os
import random
import time

import httpx

import db
from brain import spend

log = logging.getLogger("mia.decide")

def deployment() -> str:
    from brain import azure

    return azure.deployment("DECISION")


# Kept for callers that read the name; resolved per call by deployment().
DEPLOYMENT = deployment()
USD_PER_M_INPUT = 0.05   # list price ~$0.04; rounded up so the caps stay safe


class DecisionError(RuntimeError):
    pass


def available() -> bool:
    from brain import azure

    return azure.ready("DECISION")


RETRIES = 4


def _target() -> tuple[str, str]:
    """(URL, key) for System 1: Decision's own endpoint if set, else the shared one.
    A full …/systemone URL is used as given."""
    from brain import azure

    ep, key = azure.credentials("DECISION")
    ep = (ep or "").rstrip("/")
    if ep.endswith("/systemone"):
        return ep, key
    return f"{azure.resource_root(ep)}/providers/microsoft/v1/systemone", key


def ask(state: str, questions: dict[str, dict], *, purpose: str, timeout: float = 60) -> dict:
    """Ask Decision-1 several questions about one text. Returns {id: answer}.

    A `noul` answer is {"noul": p}; a `choice` answer carries "choice",
    "confidence" and "probabilities". Raises DecisionError on any failure, so
    callers decide whether a missing judgement matters.
    """
    if not available():
        raise DecisionError("Azure is not configured")
    from brain import client

    client.check_budget(0.0005)
    # Decision-1 answers "server overloaded" (429) under bursts well inside the
    # deployment's quota. A short backoff almost always clears it, and is far
    # cheaper than handing the question to System 2.
    for attempt in range(RETRIES + 1):
        try:
            url, key = _target()
            r = httpx.post(url, timeout=timeout, headers={"api-key": key},
                           json={"model": deployment(), "state": state[:60000], "questions": questions})
        except httpx.HTTPError as exc:
            if attempt < RETRIES:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise DecisionError(f"{purpose}: {exc}") from exc
        if r.status_code in (429, 500, 502, 503) and attempt < RETRIES:
            wait = float(r.headers.get("retry-after") or 0) or (1.5 * 2 ** attempt + random.random())
            time.sleep(min(wait, 12))
            continue
        break
    if r.status_code != 200:
        raise DecisionError(f"{purpose}: HTTP {r.status_code} {r.text[:200]}")
    body = r.json()
    usage = body.get("usage") or {}
    itok, otok = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    usd = itok * USD_PER_M_INPUT / 1e6
    db.execute(
        """INSERT INTO api_calls (provider, model, purpose, input_tokens, output_tokens, usd, owner)
           VALUES ('azure', %s, %s, %s, %s, %s, %s)""",
        (deployment(), purpose, itok, otok, usd, spend.owner()))
    return body.get("answers") or {}
