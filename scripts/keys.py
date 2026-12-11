"""Paste each model's endpoint and key into .env, then test every model.

    .venv/bin/python scripts/keys.py            # local .env
    .venv/bin/python scripts/keys.py --check    # only test what is set

For each model it asks three things; press Enter to keep what is there.
Keys are read hidden and written only to .env (chmod 600). Nothing is printed
back but the last four characters.
"""
from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
sys.path.insert(0, str(ROOT))

GREEN, RED, DIM, BOLD, END = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"


def read_env() -> dict[str, str]:
    out = {}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_env(changes: dict[str, str]) -> None:
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    seen = set()
    for i, line in enumerate(lines):
        if "=" in line and not line.lstrip().startswith("#"):
            k = line.split("=", 1)[0].strip()
            if k in changes:
                lines[i] = f"{k}={changes[k]}"
                seen.add(k)
    new = [f"{k}={v}" for k, v in changes.items() if k not in seen]
    if new:
        lines += ["", "# ─── per-model Azure endpoints (scripts/keys.py) ───"] + new
    tmp = ENV.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(ENV)


def mask(v: str | None) -> str:
    return f"…{v[-4:]}" if v else "not set"


def ask_all() -> None:
    from brain.azure import SLOTS

    env = read_env()
    changes: dict[str, str] = {}
    print(f"\n{BOLD}Alfred — model endpoints and keys{END}")
    print(f"{DIM}Enter keeps the current value. Keys are hidden as you paste.{END}\n")
    shared_ep = env.get("AZURE_FOUNDRY_ENDPOINT")
    print(f"{BOLD}Shared Azure Foundry{END} (used by any model below left blank)")
    print(f"  endpoint now: {shared_ep or 'not set'}")
    v = input("  shared endpoint: ").strip()
    if v:
        changes["AZURE_FOUNDRY_ENDPOINT"] = v
    v = getpass.getpass(f"  shared key ({mask(env.get('AZURE_FOUNDRY_API_KEY'))}): ").strip()
    if v:
        changes["AZURE_FOUNDRY_API_KEY"] = v

    for slot, meta in SLOTS.items():
        dep_k, ep_k, key_k = f"AZURE_DEPLOY_{slot}", f"AZURE_{slot}_ENDPOINT", f"AZURE_{slot}_API_KEY"
        print(f"\n{BOLD}{meta['name']}{END}")
        dep_now = env.get(dep_k) or meta["default"]
        v = input(f"  deployment name [{dep_now}]: ").strip()
        changes[dep_k] = v or dep_now
        print(f"  endpoint now: {env.get(ep_k) or DIM + 'shared' + END}")
        v = input("  endpoint (Enter = keep/shared): ").strip()
        if v:
            changes[ep_k] = v
        v = getpass.getpass(f"  key ({mask(env.get(key_k)) if env.get(key_k) else 'shared'}): ").strip()
        if v:
            changes[key_k] = v

    print(f"\n{BOLD}Gemini{END}")
    v = getpass.getpass(f"  GEMINI_API_KEY ({mask(env.get('GEMINI_API_KEY'))}): ").strip()
    if v:
        changes["GEMINI_API_KEY"] = v

    write_env(changes)
    print(f"\n{GREEN}Saved to .env{END} ({len(changes)} values).\n")


def check() -> int:
    """One tiny call to every model; prints ok or the error."""
    from dotenv import load_dotenv

    load_dotenv(ENV, override=True)
    import httpx

    from brain import azure

    failures = 0
    print(f"{BOLD}Testing each model{END}")
    for slot, meta in azure.SLOTS.items():
        dep = azure.deployment(slot)
        label = f"  {meta['name']:<36} {dep:<40}"
        if not azure.ready(slot):
            print(f"{label} {DIM}no endpoint/key{END}")
            continue
        try:
            if slot == "DECISION":
                from brain import decide

                url, key = decide._target()
                r = httpx.post(url, headers={"api-key": key}, timeout=60, json={
                    "model": dep, "state": "The central bank raised interest rates.",
                    "questions": {"q": {"type": "noul", "instructions": "Is this about monetary policy?"}}})
                r.raise_for_status()
                ok = f"p={r.json()['answers']['q'].get('noul')}"
            elif slot == "EMBED":
                base, h = azure.openai_base(dep)
                r = httpx.post(f"{base}/embeddings", headers=h, timeout=60,
                               json={"model": dep, "input": ["test"], "dimensions": 1024})
                r.raise_for_status()
                ok = f"dim={len(r.json()['data'][0]['embedding'])}"
            else:
                base, h = azure.openai_base(dep)
                r = httpx.post(f"{base}/chat/completions", headers=h, timeout=120,
                               json={"model": dep, "max_completion_tokens": 400,
                                     "messages": [{"role": "user", "content": "Reply with the word ready."}]})
                r.raise_for_status()
                ok = (r.json()["choices"][0]["message"].get("content") or "").strip()[:20] or "(empty)"
            print(f"{label} {GREEN}ok{END} {DIM}{ok}{END}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            msg = getattr(getattr(exc, "response", None), "text", "") or str(exc)
            print(f"{label} {RED}failed{END} {msg[:160]}")
    key = os.getenv("GEMINI_API_KEY")
    if key:
        try:
            r = httpx.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={key}", timeout=30)
            r.raise_for_status()
            print(f"  {'Gemini':<36} {'(all models)':<40} {GREEN}ok{END}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"  {'Gemini':<36} {'':<40} {RED}failed{END} {str(exc)[:120]}")
    return failures


if __name__ == "__main__":
    if "--check" not in sys.argv:
        ask_all()
    sys.exit(1 if check() else 0)
