"""Multi-provider router for structured-JSON tasks.

Not every call needs the strongest model. Classification and edge extraction are
high-volume, narrow, schema-constrained tasks — a fast cheap model does them well;
the brief's single writer gets the best one. Routing by task requirement rather
than by preference keeps the running cost proportional to the value of each call.
Providers in use: Gemini (direct) and Azure AI Foundry.

Model specs are "provider:model", e.g.
    anthropic:claude-haiku-4-5
    gemini:gemini-flash-latest
    groq:openai/gpt-oss-20b
    openai:gpt-4o-mini

Every provider is normalised to the same contract: given a system prompt, a user
payload, and a JSON schema, return a parsed dict. Any provider failure falls back
to FALLBACK_SPEC (Gemini Flash) so a routing choice can never take the pipeline down.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import httpx

import config
import db
import health
from brain import spend

log = logging.getLogger("mia.llm")

# USD per million tokens (input, output). Used for the ledger; non-Anthropic
# providers are cheap enough that these are guardrails, not accounting.
PRICING: dict[str, tuple[float, float]] = {
    "gemini:gemini-flash-latest": (0.30, 2.50),
    "gemini:gemini-flash-lite-latest": (0.10, 0.40),
    "gemini:gemini-pro-latest": (1.25, 10.0),
    # Azure Foundry. Conservative estimates — the ledger treats these as
    # guardrails for the spend caps; Azure's invoice is the accounting.
    # Matched by model family, so a deployment named "gpt-5.5-prod" still
    # prices as GPT-5.5 rather than as an unknown.
    "azure:gpt-5.5": (5.0, 30.0),
    "azure:gpt-5.4-mini": (0.45, 3.60),
    "azure:deepseek-v3.2": (0.60, 1.70),
    "azure:llama-4-maverick": (0.35, 1.40),
}


class ProviderError(RuntimeError):
    pass


def parse_spec(spec: str) -> tuple[str, str]:
    """'gemini:gemini-flash-latest' -> ('gemini', 'gemini-flash-latest').

    A bare model name is assumed to be Anthropic, so existing config keeps working.
    """
    if ":" not in spec:
        return "anthropic", spec
    provider, _, model = spec.partition(":")
    return provider.strip().lower(), model.strip()


def price(spec: str, in_tok: int, out_tok: int) -> float:
    rate = PRICING.get(spec)
    if rate is None:
        provider, model = parse_spec(spec)
        rate = next((v for k, v in PRICING.items()
                     if k.startswith(provider + ":") and k.split(":", 1)[1] in model.lower()),
                    (5.0, 30.0))   # unknown: assume expensive, so the caps stay safe
    inp, out = rate
    return in_tok * inp / 1e6 + out_tok * out / 1e6


def available(spec: str) -> bool:
    provider, _ = parse_spec(spec)
    return bool(
        {
            "anthropic": config.ANTHROPIC_API_KEY,
            "gemini": os.getenv("GEMINI_API_KEY"),
            "groq": os.getenv("GROQ_API_KEY"),
            "openai": os.getenv("OPENAI_API_KEY"),
            "azure": _azure_ready(spec),
        }.get(provider)
    )


def _azure_ready(spec: str) -> bool:
    from brain import azure

    return azure.ready(parse_spec(spec)[1])


def _azure_base(model: str) -> tuple[str, dict]:
    """Azure Foundry's unified v1 route for one deployment (model = deployment
    name), with that model's own endpoint and key if it has them. See
    brain/azure.py. The older per-deployment `?api-version=` route rejects the
    newer model families, so it is not used."""
    from brain import azure

    return azure.openai_base(model)


# ───────────────────────────── schema translation ───────────────────────────
def _to_gemini_schema(schema: dict) -> dict:
    """JSON Schema -> Gemini's OpenAPI-flavoured dialect (uppercase type names)."""
    types = {
        "object": "OBJECT", "array": "ARRAY", "string": "STRING",
        "integer": "INTEGER", "number": "NUMBER", "boolean": "BOOLEAN",
    }
    out: dict[str, Any] = {}
    if "type" in schema:
        out["type"] = types.get(schema["type"], "STRING")
    if "enum" in schema:
        out["enum"] = schema["enum"]
    if "properties" in schema:
        out["properties"] = {k: _to_gemini_schema(v) for k, v in schema["properties"].items()}
    if "items" in schema:
        out["items"] = _to_gemini_schema(schema["items"])
    if "required" in schema:
        out["required"] = schema["required"]
    return out


def _coerce(payload: Any, schema: dict) -> dict:
    """Normalise provider quirks into the shape the caller declared.

    Two are common: a bare array returned where an object envelope was requested
    (Groq does this), and enum values in the wrong case (`high` for `High`).
    Neither is worth failing a batch over.
    """
    props = schema.get("properties", {})
    if isinstance(payload, list):
        array_keys = [k for k, v in props.items() if v.get("type") == "array"]
        payload = {array_keys[0]: payload} if array_keys else {"items": payload}
    if not isinstance(payload, dict):
        raise ProviderError(f"expected object, got {type(payload).__name__}")

    for key, spec in props.items():
        if spec.get("type") != "array" or key not in payload:
            continue
        item_props = spec.get("items", {}).get("properties", {})
        for row in payload[key]:
            if not isinstance(row, dict):
                continue
            for field, fspec in item_props.items():
                allowed = fspec.get("enum")
                val = row.get(field)
                if allowed and isinstance(val, str) and val not in allowed:
                    match = next((a for a in allowed if a.lower() == val.lower()), None)
                    if match:
                        row[field] = match
    return payload


class Salvaged(dict):
    """A reply that was cut off, kept up to its last complete list item."""
    kept = 0


def _extract_json(text: str) -> Any:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        # strict=False lets a raw line break inside a string through: models
        # write one now and then, and it is the reply's meaning that matters.
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        kept = _salvage(text)
        if kept is None:
            raise
        return kept


def _salvage(text: str) -> "Salvaged | None":
    """Recover a reply that stops mid-way, as Llama's occasionally do.

    Walks the text tracking strings and brackets, remembers the last point
    where an item of a top-level list was complete, cuts there and closes
    whatever is still open. A batch of twenty sorted articles cut off at the
    seventeenth keeps sixteen; the rest are simply still pending next run.
    Returns None when nothing whole can be kept, so the caller retries.
    """
    if not text.startswith("{"):
        return None
    stack: list[str] = []
    in_str = esc = False
    cut, closing = None, ""
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack:
                return None
            stack.pop()
            # an item of a list held directly by the top-level object just closed
            if len(stack) == 2 and stack[0] == "}" and stack[1] == "]":
                cut, closing = i + 1, "".join(reversed(stack))
    if cut is None:
        return None
    try:
        obj = json.loads(text[:cut] + closing, strict=False)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    out = Salvaged(obj)
    out.kept = sum(len(v) for v in obj.values() if isinstance(v, list))
    return out


# ─────────────────────────────── provider calls ─────────────────────────────
def _call_anthropic(model, system, user, schema, max_tokens) -> tuple[Any, int, int]:
    from brain import client as ac

    resp = ac.complete(
        model=model,
        purpose="_routed",
        system=system,
        messages=[{"role": "user", "content": user}],
        max_tokens=max_tokens,
        estimated_usd=0.01,
        output_config={"format": {"type": "json_schema", "schema": schema}},
        _skip_ledger=True,
    )
    return (
        _extract_json(ac.text_of(resp)),
        resp.usage.input_tokens or 0,
        resp.usage.output_tokens or 0,
    )


def _check(r: httpx.Response) -> None:
    """raise_for_status, with the provider's own explanation in the message:
    "400 Bad Request" alone hid that a model rejected one setting."""
    if r.status_code >= 400:
        raise httpx.HTTPStatusError(
            f"HTTP {r.status_code} from {r.request.url.host}: {r.text[:300].strip()}",
            request=r.request, response=r)


# How each Gemini model takes "do not reason first". Older Flash models want
# thinkingBudget 0; the 3.5 Lite family rejects that with a bare 400 and wants
# thinkingLevel instead, and the "-latest" aliases move between families
# without notice. So try the budget, fall back to the level on a 400, and
# remember which one the model took.
_THINKING: dict[str, dict] = {}


def _gemini_post(model: str, body: dict, timeout) -> httpx.Response:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    key = {"key": os.environ["GEMINI_API_KEY"]}
    gen = body.setdefault("generationConfig", {})
    if "thinkingConfig" in gen and model in _THINKING:
        gen["thinkingConfig"] = _THINKING[model]
    r = httpx.post(url, params=key, json=body, timeout=timeout)
    if r.status_code == 400 and "thinkingConfig" in gen and model not in _THINKING:
        gen["thinkingConfig"] = {"thinkingLevel": "low"}
        r = httpx.post(url, params=key, json=body, timeout=timeout)
        if r.status_code < 400:
            log.info("gemini %s takes thinkingLevel, not thinkingBudget", model)
            _THINKING[model] = gen["thinkingConfig"]
    _check(r)
    return r


def _call_gemini(model, system, user, schema, max_tokens) -> tuple[Any, int, int]:
    generation: dict[str, Any] = {
        "responseMimeType": "application/json",
        "responseSchema": _to_gemini_schema(schema),
        "maxOutputTokens": max_tokens,
        "temperature": 0,
    }
    # Thinking tokens are billed against maxOutputTokens, so a model that
    # reasons for 2,000 tokens leaves only 1,000 for the JSON and the object
    # arrives truncated mid-string. Flash models take thinkingBudget: 0 for
    # mechanical schema work; the Pro family rejects a zero budget outright
    # (400), so Pro requests leave the default and get a larger output budget
    # from their callers instead.
    if "pro" not in model:
        generation["thinkingConfig"] = {"thinkingBudget": 0}
    r = _gemini_post(model, {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"parts": [{"text": user}]}],
        "generationConfig": generation,
    }, timeout=180)
    data = r.json()
    cand = data["candidates"][0]
    if cand.get("finishReason") == "MAX_TOKENS":
        raise ProviderError(
            f"response hit maxOutputTokens ({max_tokens}); JSON would be truncated")
    parts = cand.get("content", {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts)
    usage = data.get("usageMetadata", {})
    return (
        _extract_json(text),
        usage.get("promptTokenCount", 0),
        usage.get("candidatesTokenCount", 0),
    )


def _call_openai_compatible(base: str, key: str, model, system, user, schema, max_tokens):
    r = httpx.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "max_tokens": max_tokens,
        },
        timeout=120,
    )
    r.raise_for_status()
    data = r.json()
    usage = data.get("usage", {})
    return (
        _extract_json(data["choices"][0]["message"]["content"]),
        usage.get("prompt_tokens", 0),
        usage.get("completion_tokens", 0),
    )


# Writes this long are streamed. Waiting for a whole 20,000-token reply in
# one read timed out the paper's editor at eleven minutes; streamed, the clock
# only measures silence, so a slow but working model is never cut off.
LONG_WRITE = 8000
STALL_SECONDS = 120


def _azure_stream(base: str, headers: dict, body: dict) -> tuple[str, str, dict]:
    """POST with stream=true; returns (text, finish_reason, usage)."""
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    parts, why, usage = [], "?", {}
    with httpx.stream("POST", f"{base}/chat/completions", headers=headers, json=body,
                      timeout=httpx.Timeout(STALL_SECONDS, connect=20)) as r:
        if r.status_code >= 400:
            r.read()
            _check(r)
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                ev = json.loads(data)
            except json.JSONDecodeError:
                continue
            if ev.get("usage"):
                usage = ev["usage"]
            for ch in ev.get("choices") or []:
                piece = (ch.get("delta") or {}).get("content")
                if piece:
                    parts.append(piece)
                if ch.get("finish_reason"):
                    why = ch["finish_reason"]
    return "".join(parts).strip(), why, usage


def _call_azure_json(model, system, user, schema, max_tokens):
    """Azure Foundry chat completion returning schema-shaped JSON.

    `response_format: json_object` is honoured by the GPT deployments but not
    reliably by the open-weight ones (Maverick, gpt-oss), which instead get the
    schema spelled out in the system prompt. Either way the reply is parsed and
    coerced, and a malformed reply raises — which is what lets the role router
    escalate a tier instead of accepting a silently broken answer.
    The GPT-5 family rejects both `max_tokens` and non-default temperature, so
    the request uses `max_completion_tokens` and sets no temperature at all.
    """
    base, headers = _azure_base(model)
    body: dict[str, Any] = {
        "model": model,
        "max_completion_tokens": max_tokens,
        "messages": [
            {"role": "system",
             "content": system + "\n\nReturn ONLY valid JSON matching this schema, "
                        "no prose, no code fences:\n" + json.dumps(schema)},
            {"role": "user", "content": user},
        ],
    }
    if model.startswith("gpt-"):
        body["response_format"] = {"type": "json_object"}
    if max_tokens >= LONG_WRITE:
        text, why, u = _azure_stream(base, headers, body)
    else:
        r = httpx.post(f"{base}/chat/completions", headers=headers, json=body,
                       timeout=httpx.Timeout(300, connect=20))
        _check(r)
        d = r.json()
        u = d.get("usage", {})
        choice = d["choices"][0]
        text = (choice["message"].get("content") or "").strip()
        why = choice.get("finish_reason") or "?"
    if not text:
        raise ProviderError(f"empty completion (finish_reason {why}; reasoning may have consumed the budget)")
    try:
        payload = _extract_json(text)
    except json.JSONDecodeError as exc:
        # Say why the reply ended, so a cut-off is told apart from bad JSON.
        raise ProviderError(f"unreadable JSON ({exc}); reply ended with finish_reason {why} "
                            f"after {len(text)} characters: …{text[-80:]!r}") from exc
    if isinstance(payload, Salvaged):
        payload.why = why
    return payload, u.get("prompt_tokens", 0), u.get("completion_tokens", 0)


# ───────────────────────────────── public API ───────────────────────────────
def complete_json(
    spec: str,
    *,
    system: str,
    user: str,
    schema: dict,
    purpose: str,
    max_tokens: int = 3000,
    fallback: str | None = None,
) -> dict:
    """Run a schema-constrained completion on the routed provider.

    Falls back to `fallback` (default: the configured Anthropic classify model)
    on any provider error, so a routing decision cannot break the pipeline.
    """
    from brain import client as _budget

    # Checked once, before any provider is tried, so a cap stops the work
    # rather than being retried down every fallback.
    _budget.check_budget(price(spec, (len(system) + len(user)) // 4, max_tokens // 2))
    fallback = fallback or config.FALLBACK_SPEC
    attempts = [spec] + ([fallback] if fallback != spec else [])

    last: Exception | None = None
    for attempt in attempts:
        if not available(attempt):
            log.debug("provider for %s unavailable, skipping", attempt)
            continue
        provider, model = parse_spec(attempt)
        t0 = time.monotonic()
        try:
            if provider == "anthropic":
                payload, itok, otok = _call_anthropic(model, system, user, schema, max_tokens)
            elif provider == "gemini":
                payload, itok, otok = _call_gemini(model, system, user, schema, max_tokens)
            elif provider == "groq":
                payload, itok, otok = _call_openai_compatible(
                    "https://api.groq.com/openai/v1", os.environ["GROQ_API_KEY"],
                    model, system, user, schema, max_tokens,
                )
            elif provider == "openai":
                payload, itok, otok = _call_openai_compatible(
                    "https://api.openai.com/v1", os.environ["OPENAI_API_KEY"],
                    model, system, user, schema, max_tokens,
                )
            elif provider == "azure":
                payload, itok, otok = _call_azure_json(model, system, user, schema, max_tokens)
            else:
                raise ProviderError(f"unknown provider '{provider}'")

            usd = price(attempt, itok, otok)
            db.execute(
                """INSERT INTO api_calls
                     (provider,model,purpose,input_tokens,output_tokens,usd,owner)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (provider, model, purpose, itok, otok, usd, spend.owner()),
            )
            from brain import observe

            observe.record_llm(spec=attempt, purpose=purpose, input_tokens=itok,
                               output_tokens=otok, usd=usd,
                               prompt={"system_instruction": system, "query": user},
                               completion=payload)
            if attempt != spec:
                log.warning("%s fell back to %s", spec, attempt)
            log.info("%s via %s: $%.5f (in=%s out=%s)", purpose, attempt, usd, itok, otok)
            if isinstance(payload, Salvaged):
                # Keep a cut-off reply only if every required part arrived; a
                # paper section missing its briefs is retried, not accepted.
                missing = [k for k in schema.get("required", []) if k not in payload]
                if missing:
                    raise ProviderError(f"reply cut off before {', '.join(missing)}")
                health.record(health.MODELS, health.model_name(attempt), "warn", (time.monotonic() - t0) * 1000,
                              f"{purpose}: reply cut off (finish_reason {getattr(payload, 'why', '?')}); "
                              f"kept {payload.kept} complete items, the rest wait for the next run")
            else:
                health.record(health.MODELS, health.model_name(attempt), "ok", (time.monotonic() - t0) * 1000)
            return _coerce(payload, schema)

        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("%s failed on %s: %s", purpose, attempt, str(exc)[:200])
            health.record(health.MODELS, health.model_name(attempt), "fail", (time.monotonic() - t0) * 1000,
                          f"{purpose}: {str(exc)[:300]}")

    raise ProviderError(f"all providers failed for {purpose}: {last}")


def _qualify(model: str) -> str:
    """Attach the provider a bare model id actually belongs to.

    Assuming Anthropic here mislabelled `gpt-5.1` as `anthropic:gpt-5.1` in the
    status table and attributed its spend to the wrong provider.
    """
    if ":" in model:
        return model
    if model.startswith(("gpt-", "o3", "o4")):
        return f"openai:{model}"
    if model.startswith("gemini"):
        return f"gemini:{model}"
    return f"anthropic:{model}"


def routing_table() -> list[dict]:
    """What each task is currently routed to — surfaced by `mia status`."""
    from brain import router

    rows = [
        {"task": "classify", "spec": config.CLASSIFY_SPEC, "why": "high volume, narrow schema"},
        {"task": "extract_edges", "spec": config.EXTRACT_SPEC, "why": "high volume, narrow schema"},
        {"task": "alert", "spec": _qualify(config.ALERT_SPEC), "why": "user-facing prose"},
        {"task": "ask", "spec": _qualify(config.ASK_MODEL), "why": "interactive tool loop"},
    ]
    try:
        for role in ("bulk", "workhorse", "reason", "search", "deep"):
            rows.append({"task": f"role:{role}", "spec": " → ".join(router.chain_for(role)),
                         "why": "escalation chain"})
        rows.append({"task": "role:premium", "spec": " → ".join(
            router.chain_for("premium", premium_site="editor")),
            "why": "editor + research synthesis only"})
    except Exception:  # noqa: BLE001 — status must render even if a key is missing
        pass
    return rows


# ───────────────────────────── plain-text completion ────────────────────────
def _text_anthropic(model, system, user, max_tokens):
    from brain import client

    resp = client.complete(model=model, purpose="_routed", system=system,
                           messages=[{"role": "user", "content": user}],
                           max_tokens=max_tokens, estimated_usd=0.005,
                           _skip_ledger=True)
    return (client.text_of(resp), resp.usage.input_tokens, resp.usage.output_tokens)


def _text_gemini(model, system, user, max_tokens):
    # Non-streaming: the API sends nothing until the whole completion exists,
    # so the read timeout must cover full generation. Pro writing a long brief
    # comfortably exceeds three minutes; 180s here made the premium fallback
    # fail exactly when it was needed.
    r = _gemini_post(model, {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"parts": [{"text": user}]}],
        "generationConfig": {"maxOutputTokens": max_tokens},
    }, timeout=httpx.Timeout(600, connect=20))
    d = r.json()
    parts = (d.get("candidates") or [{}])[0].get("content", {}).get("parts", []) or []
    text = "".join(p.get("text", "") for p in parts).strip()
    u = d.get("usageMetadata", {})
    return (text, u.get("promptTokenCount", 0),
            u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0))


def _text_openai_compatible(base, key, model, system, user, max_tokens):
    r = httpx.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "max_completion_tokens": max_tokens,
              "messages": [{"role": "system", "content": system},
                           {"role": "user", "content": user}]},
        timeout=180,
    )
    r.raise_for_status()
    d = r.json()
    text = (d["choices"][0]["message"].get("content") or "").strip()
    u = d.get("usage", {})
    return text, u.get("prompt_tokens", 0), u.get("completion_tokens", 0)


def complete_text(
    spec: str,
    *,
    system: str,
    user: str,
    purpose: str,
    max_tokens: int = 800,
    fallback: str | None = None,
    with_cost: bool = False,
) -> str | tuple[str, float]:
    """Free-text completion on the routed provider, with the same fallback rules.

    Exists because callers that wanted plain prose were parsing a spec for its
    model name and then calling the Anthropic client regardless — so pointing a
    task at Gemini sent a Gemini model id to Anthropic and 404'd.
    """
    from brain import client as _budget

    # Checked once, before any provider is tried, so a cap stops the work
    # rather than being retried down every fallback.
    _budget.check_budget(price(spec, (len(system) + len(user)) // 4, max_tokens // 2))
    fallback = fallback or config.FALLBACK_SPEC
    attempts = [spec] + ([fallback] if fallback != spec else [])
    last: Exception | None = None
    for attempt in attempts:
        if not available(attempt):
            continue
        provider, model = parse_spec(attempt)
        t0 = time.monotonic()
        try:
            if provider == "anthropic":
                text, itok, otok = _text_anthropic(model, system, user, max_tokens)
            elif provider == "gemini":
                text, itok, otok = _text_gemini(model, system, user, max_tokens)
            elif provider in ("groq", "openai"):
                base, key = (("https://api.groq.com/openai/v1", "GROQ_API_KEY")
                             if provider == "groq"
                             else ("https://api.openai.com/v1", "OPENAI_API_KEY"))
                text, itok, otok = _text_openai_compatible(
                    base, os.environ[key], model, system, user, max_tokens)
            elif provider == "azure":
                base, headers = _azure_base(model)
                r = httpx.post(
                    f"{base}/chat/completions", headers=headers,
                    json={"model": model, "max_completion_tokens": max_tokens,
                          "messages": [{"role": "system", "content": system},
                                       {"role": "user", "content": user}]},
                    timeout=300,
                )
                _check(r)
                d = r.json()
                text = (d["choices"][0]["message"].get("content") or "").strip()
                u = d.get("usage", {})
                itok, otok = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
            else:
                raise ProviderError(f"unknown provider '{provider}'")
            if not text:
                raise ProviderError("empty completion")
            db.execute(
                """INSERT INTO api_calls
                     (provider,model,purpose,input_tokens,output_tokens,usd,owner)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (provider, model, purpose, itok, otok, price(attempt, itok, otok),
                 spend.owner()),
            )
            from brain import observe

            observe.record_llm(spec=attempt, purpose=purpose, input_tokens=itok,
                               output_tokens=otok, usd=price(attempt, itok, otok),
                               prompt={"system_instruction": system, "query": user},
                               completion=text)
            health.record(health.MODELS, health.model_name(attempt), "ok", (time.monotonic() - t0) * 1000)
            # Callers that report cost had to query api_calls afterwards, and
            # the one that did not simply reported zero.
            return (text, price(attempt, itok, otok)) if with_cost else text
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("%s via %s failed: %s", purpose, attempt, exc)
            health.record(health.MODELS, health.model_name(attempt), "fail", (time.monotonic() - t0) * 1000,
                          f"{purpose}: {str(exc)[:300]}")
    raise ProviderError(f"{purpose}: all providers failed ({last})")
