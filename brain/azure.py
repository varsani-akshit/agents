"""Where each Azure model lives.

Each model can have its own endpoint and key (models deployed in different
Foundry resources or regions). A model without its own falls back to the
shared AZURE_FOUNDRY_ENDPOINT / AZURE_FOUNDRY_API_KEY.

  slot        deployment name env      endpoint / key env
  DECISION    AZURE_DEPLOY_DECISION    AZURE_DECISION_ENDPOINT / AZURE_DECISION_API_KEY
  GPT55       AZURE_DEPLOY_GPT55       AZURE_GPT55_ENDPOINT / AZURE_GPT55_API_KEY
  GPT54_MINI  AZURE_DEPLOY_GPT54_MINI  AZURE_GPT54_MINI_ENDPOINT / …
  DEEPSEEK    AZURE_DEPLOY_DEEPSEEK    …
  MAVERICK    AZURE_DEPLOY_MAVERICK    …
  EMBED       AZURE_DEPLOY_EMBED       …

`scripts/keys.py` fills these in from the terminal.
"""
from __future__ import annotations

import os

SLOTS: dict[str, dict] = {
    "DECISION": {"name": "Decision (System 1)", "default": "Decision-1.1"},
    "GPT55": {"name": "GPT-5.5 (editor)", "default": "gpt-5.5"},
    "GPT54_MINI": {"name": "GPT-5.4 mini (System 2 judge)", "default": "gpt-5.4-mini"},
    "DEEPSEEK": {"name": "DeepSeek V3.2 (desks)", "default": "DeepSeek-V3.2"},
    "MAVERICK": {"name": "Llama 4 Maverick (extraction)", "default": "Llama-4-Maverick-17B-128E-Instruct-FP8"},
    "EMBED": {"name": "text-embedding-3 (embeddings)", "default": "text-embedding-3-large"},
}


def deployment(slot: str) -> str:
    return os.getenv(f"AZURE_DEPLOY_{slot}") or SLOTS[slot]["default"]


def slot_for(model: str) -> str | None:
    """The slot whose deployment is `model`, if any."""
    for slot in SLOTS:
        if deployment(slot) == model:
            return slot
    return None


def credentials(slot: str | None) -> tuple[str | None, str | None]:
    ep = key = None
    if slot:
        ep = os.getenv(f"AZURE_{slot}_ENDPOINT")
        key = os.getenv(f"AZURE_{slot}_API_KEY")
    return (ep or os.getenv("AZURE_FOUNDRY_ENDPOINT"), key or os.getenv("AZURE_FOUNDRY_API_KEY"))


def ready(model_or_slot: str | None = None) -> bool:
    slot = model_or_slot if model_or_slot in SLOTS else slot_for(model_or_slot or "")
    ep, key = credentials(slot)
    return bool(ep and key)


def resource_root(ep: str) -> str:
    """The resource origin from whatever form the portal shows: the resource
    endpoint, a project endpoint (…/api/projects/<name>), or one ending in
    /openai/v1, /openai, or a full …/providers/microsoft/v1/systemone URL."""
    ep = ep.rstrip("/")
    for marker in ("/providers/", "/api/projects/", "/openai"):
        if marker in ep:
            ep = ep.split(marker)[0]
    return ep


def openai_base(model: str) -> tuple[str, dict]:
    """(base URL of the OpenAI-compatible v1 route, auth headers) for a deployment."""
    ep, key = credentials(slot_for(model))
    if not ep or not key:
        raise KeyError(f"no Azure endpoint/key for {model}")
    ep = ep.rstrip("/")
    base = ep if ep.endswith("/openai/v1") else f"{resource_root(ep)}/openai/v1"
    return base, {"api-key": key}
