"""Role-based model routing for the agent army.

Agents ask for a *role*, never a model. Each role is an escalation chain: the
first spec is the assignment, the rest are what a failure escalates to — a
provider error or malformed JSON moves one step up the chain rather than
silently degrading the answer. Chains deliberately cross providers, so no
single outage (Gemini quota, Azure hiccup) can take a pipeline down.

The premium tier is locked by call site, not convention: gpt-5.4 exists for
exactly the two single-writer moments a reader experiences — the Editor of a
brief and the Deep Researcher's synthesis. Any other caller asking for it gets
a ValueError at development time, which is how "use it sparingly" survives
future edits.
"""
from __future__ import annotations

import logging
import os
import time

from brain import client, llm

log = logging.getLogger("mia.router")


def _azure(env_key: str, default: str) -> str:
    return f"azure:{os.getenv(env_key, default)}"


def _roles() -> dict[str, list[str]]:
    """Roles, not models. Every chain ends on Gemini, so a missing or closed
    Azure account degrades the work to Gemini instead of failing it — the old
    account closed in September and classification simply stopped."""
    gpt55 = _azure("AZURE_DEPLOY_GPT55", "gpt-5.5")
    mini = _azure("AZURE_DEPLOY_GPT54_MINI", "gpt-5.4-mini")
    deepseek = _azure("AZURE_DEPLOY_DEEPSEEK", "DeepSeek-V3.2")
    maverick = _azure("AZURE_DEPLOY_MAVERICK", "Llama-4-Maverick-17B-128E-Instruct-FP8")
    return {
        # Mechanical bulk: triage, classification, dedupe. Cheapest first.
        "bulk": [maverick, "gemini:gemini-flash-latest"],
        # High-volume comprehension: article compression, entity extraction.
        "workhorse": [maverick, "gemini:gemini-flash-latest"],
        # Strict structured reasoning: the Verifier's claim audit.
        "reason": [mini, deepseek, "gemini:gemini-pro-latest"],
        # Grounded web search is a Gemini-only capability; no cross-provider
        # escape exists, so the chain stays within the family.
        "search": ["gemini:gemini-flash-latest", "gemini:gemini-flash-lite-latest"],
        # Interpretation: Analysts, Marshal, sub-researchers.
        "deep": ["gemini:gemini-pro-latest", deepseek, mini, "gemini:gemini-flash-latest"],
        # System 2 for System 1's questions: escalations when Decision-1 is
        # unsure, the whole set when it is down, and the daily audit.
        "judge": [mini, "gemini:gemini-flash-lite-latest", "gemini:gemini-flash-latest"],
        # Desk analysis and drafting for the paper: strong, cheap reasoning.
        "desk": [deepseek, "gemini:gemini-pro-latest", mini],
        # The two single-writer moments. See PREMIUM_SITES.
        "premium": [gpt55, "gemini:gemini-pro-latest"],
    }


PREMIUM_SITES = {"editor", "research_synthesis", "paper_editor", "chat_deep", "map_analysis"}


def chain_for(role: str, *, premium_site: str | None = None) -> list[str]:
    roles = _roles()
    if role not in roles:
        raise ValueError(f"unknown role '{role}' (have {sorted(roles)})")
    if role == "premium" and premium_site not in PREMIUM_SITES:
        raise ValueError(
            f"premium role is restricted to call sites {sorted(PREMIUM_SITES)}; "
            f"got {premium_site!r}. Use 'deep' instead."
        )
    return [s for s in roles[role] if llm.available(s)] or roles[role][:1]


def _same_again(exc: Exception) -> bool:
    """Whether a second try on the same model could go differently.

    Not for a content filter (Azure refuses the same war report every time)
    nor for a long call that timed out (a second wait of up to eleven minutes
    is what made the paper's editor late): those go to the next model."""
    text = str(exc).lower()
    return not any(k in text for k in ("content_filter", "filtered due to", "responsibleaipolicyviolation",
                                       "timed out", "timeout"))


def _pause(exc: Exception, attempt: int) -> None:
    """A rate limit or a busy server clears in seconds; retrying at once just
    hits it again and spills onto the next (often weaker) model. Llama on
    Azure returned 429 and 503 in bursts while the tick sorted articles."""
    text = str(exc)
    if attempt == 0 and any(code in text for code in ("429", "503", "Too Many Requests", "Service Unavailable")):
        time.sleep(4)


def complete_json(role: str, *, system: str, user: str, schema: dict,
                  purpose: str, max_tokens: int = 3000,
                  premium_site: str | None = None) -> tuple[dict, str]:
    """Schema-constrained completion on the role's chain.

    Returns (payload, spec_used) so callers can record which model answered.
    """
    last: Exception | None = None
    for spec in chain_for(role, premium_site=premium_site):
        # Two attempts per spec: a dropped connection is transient, and moving
        # straight to a different (often weaker) model over a network blip
        # trades answer quality for nothing.
        for attempt in range(2):
            try:
                payload = llm.complete_json(
                    spec, system=system, user=user, schema=schema,
                    purpose=purpose, max_tokens=max_tokens, fallback=spec,
                )
                return payload, spec
            except client.BudgetExceeded:
                raise   # a cap is a decision, not a fault to route around
            except Exception as exc:  # noqa: BLE001
                last = exc
                log.warning("%s: role=%s %s attempt %d failed (%s)",
                            purpose, role, spec, attempt + 1, str(exc)[:160])
                if _same_again(exc):
                    _pause(exc, attempt)
                else:
                    break       # the same model would refuse or stall again
    raise llm.ProviderError(f"{purpose}: role '{role}' exhausted its chain ({last})")


def complete_text(role: str, *, system: str, user: str, purpose: str,
                  max_tokens: int = 2000, premium_site: str | None = None,
                  ) -> tuple[str, str, float]:
    """Free-text completion on the role's chain.

    Returns (text, spec_used, usd).
    """
    last: Exception | None = None
    for spec in chain_for(role, premium_site=premium_site):
        for attempt in range(2):
            try:
                text, usd = llm.complete_text(
                    spec, system=system, user=user, purpose=purpose,
                    max_tokens=max_tokens, fallback=spec, with_cost=True,
                )
                return text, spec, usd
            except client.BudgetExceeded:
                raise   # a cap is a decision, not a fault to route around
            except Exception as exc:  # noqa: BLE001
                last = exc
                log.warning("%s: role=%s %s attempt %d failed (%s)",
                            purpose, role, spec, attempt + 1, str(exc)[:160])
                if _same_again(exc):
                    _pause(exc, attempt)
                else:
                    break       # the same model would refuse or stall again
    raise llm.ProviderError(f"{purpose}: role '{role}' exhausted its chain ({last})")
