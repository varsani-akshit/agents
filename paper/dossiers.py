"""Living files: where each country stands, and each long theme.

A country's file tracks its position in the cycles the paper teaches through:
debt and credit, monetary policy, growth and inflation, the internal political
order, and its place in the external order. After each paper, the files for
the regions it touched are revised from that day's stories. Versions are kept,
so how a view changed over time is part of the record.
"""
from __future__ import annotations

import json
import logging

import db

log = logging.getLogger("mia.paper.dossiers")

COUNTRIES = {
    "country:US": "United States",
    "country:AU": "Australia",
    "country:IN": "India",
    "country:CN": "China",
    "country:EU": "Europe",
    "country:JP": "Japan",
}
REGION_KEYS = {"US": "country:US", "AU": "country:AU", "IN": "country:IN"}

CYCLES = ["debt_and_credit", "monetary", "growth_and_inflation", "internal_order", "external_order"]

_SCHEMA = {
    "type": "object",
    "properties": {
        "body": {"type": "string", "description": "the file in markdown, 250-450 words: where things stand, the key numbers with dates, what is changing, what to watch"},
        "cycles": {"type": "object", "properties": {c: {"type": "string"} for c in CYCLES},
                   "description": "one sentence each: the position in that cycle now and its direction"},
        "changed": {"type": "boolean", "description": "false if today's stories change nothing in the file"},
    },
    "required": ["body", "cycles", "changed"],
}


def latest(key: str) -> dict | None:
    return db.one("SELECT * FROM dossiers WHERE key=%s ORDER BY version DESC LIMIT 1", (key,))


def all_latest() -> list[dict]:
    return db.query("""SELECT DISTINCT ON (key) * FROM dossiers ORDER BY key, version DESC""")


def brief(keys: list[str] | None = None, chars: int = 900) -> str:
    """A compact view of the files, for prompts."""
    out = []
    for d in all_latest():
        if keys and d["key"] not in keys:
            continue
        cyc = "; ".join(f"{k}: {v}" for k, v in (d["cycles"] or {}).items())
        out.append(f"## {d['name']} (v{d['version']}, {d['created_at']:%d %b})\n{cyc}\n{d['body'][:chars]}")
    return "\n\n".join(out) or "(no files yet)"


def revise(key: str, stories: list[dict], edition_id: int | None) -> bool:
    """Revise one file from the day's stories that touch it."""
    from brain import router

    name = COUNTRIES.get(key, key.split(":", 1)[-1])
    prior = latest(key)
    payload, _ = router.complete_json(
        "desk",
        system=(
            "You keep a newspaper's living file on a country. The file says where the "
            "country stands in its debt and credit cycle, its monetary cycle, growth and "
            "inflation, its internal political order and its place in the world order, "
            "with the key numbers and their dates. Revise it from today's stories: keep "
            "what still holds, change what today's news changes, never invent figures. "
            "If there is no previous file, write the first one from what the stories and "
            "your general knowledge establish, marking any figure not in the stories as "
            "approximate."),
        user=json.dumps({"country": name,
                         "previous_file": prior["body"] if prior else None,
                         "previous_cycles": prior["cycles"] if prior else None,
                         "todays_stories": stories[:14]}, ensure_ascii=False, default=str),
        schema=_SCHEMA, purpose=f"paper.dossier.{key}", max_tokens=2500)
    if prior and not payload.get("changed", True):
        return False
    db.execute(
        """INSERT INTO dossiers (key, kind, name, body, cycles, version, edition_id)
           VALUES (%s,'country',%s,%s,%s,%s,%s)""",
        (key, name, payload["body"], json.dumps(payload.get("cycles") or {}),
         (prior["version"] + 1) if prior else 1, edition_id))
    return True
