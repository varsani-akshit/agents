"""The forecast ledger.

Every forecast the paper makes is a question with two to four scenarios, each
with a probability and the signposts that would show it is happening. Each
morning System 1 checks every open forecast's signposts against the news since
the last paper, the editor revises the odds with that evidence, and a forecast
that resolves is scored (Brier: 0 is perfect, 2 is as wrong as possible).
Over months, the ledger is how the reader learns whether to trust the paper.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone

import db
from brain import judge

log = logging.getLogger("mia.paper.forecasts")


def open_forecasts() -> list[dict]:
    return db.query("""SELECT f.*, t.title AS thread_title FROM forecasts f
                       LEFT JOIN threads t ON t.id = f.thread_id
                       WHERE f.status='open' ORDER BY f.created_at""")


def _normalise(scenarios: list[dict]) -> list[dict]:
    clean = [s for s in scenarios if s.get("name")]
    total = sum(max(float(s.get("p") or 0), 0) for s in clean) or 1.0
    for s in clean:
        s["p"] = round(max(float(s.get("p") or 0), 0) / total, 3)
        s["signposts"] = [x for x in (s.get("signposts") or []) if isinstance(x, str)][:4]
    return clean


def add(f: dict, edition_id: int | None) -> int | None:
    scen = _normalise(f.get("scenarios") or [])
    if len(scen) < 2 or not f.get("question"):
        return None
    try:
        rb = date.fromisoformat(str(f.get("resolve_by"))[:10]) if f.get("resolve_by") else None
    except ValueError:
        rb = None
    tid = f.get("thread_id")
    if tid and not db.one("SELECT 1 FROM threads WHERE id=%s", (tid,)):
        tid = None
    row = db.one(
        """INSERT INTO forecasts (thread_id, question, scenarios, resolve_by, edition_id, history)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
        (tid, f["question"][:400], json.dumps(scen), rb, edition_id,
         json.dumps([{"at": datetime.now(timezone.utc).isoformat(), "scenarios": scen,
                      "why": "first published"}])))
    return row["id"]


def update(u: dict) -> bool:
    row = db.one("SELECT scenarios, history FROM forecasts WHERE id=%s AND status='open'", (u.get("id"),))
    if not row:
        return False
    old = {s["name"]: s for s in row["scenarios"]}
    new = []
    for s in u.get("scenarios") or []:
        base = old.get(s.get("name"))
        if base:
            new.append({**base, "p": s.get("p", base["p"])})
    if len(new) != len(old):
        return False                      # the editor may move odds, not rename scenarios
    new = _normalise(new)
    hist = (row["history"] or []) + [{"at": datetime.now(timezone.utc).isoformat(),
                                      "scenarios": new, "why": (u.get("why") or "")[:500]}]
    db.execute("UPDATE forecasts SET scenarios=%s, history=%s WHERE id=%s",
               (json.dumps(new), json.dumps(hist), u["id"]))
    return True


def resolve(r: dict) -> float | None:
    row = db.one("SELECT scenarios, history FROM forecasts WHERE id=%s AND status='open'", (r.get("id"),))
    if not row:
        return None
    names = [s["name"] for s in row["scenarios"]]
    outcome = r.get("outcome")
    if outcome not in names:
        if outcome == "void":
            db.execute("UPDATE forecasts SET status='void', resolved_at=now() WHERE id=%s", (r["id"],))
        return None
    brier = round(sum((s["p"] - (1.0 if s["name"] == outcome else 0.0)) ** 2
                      for s in row["scenarios"]), 4)
    hist = (row["history"] or []) + [{"at": datetime.now(timezone.utc).isoformat(),
                                      "resolved": outcome, "why": (r.get("why") or "")[:500]}]
    db.execute("""UPDATE forecasts SET status='resolved', outcome=%s, brier=%s, history=%s,
                  resolved_at=now() WHERE id=%s""", (outcome, brier, json.dumps(hist), r["id"]))
    return brier


def check_signposts(since: datetime) -> list[dict]:
    """System 1: which signposts have the reports since `since` shown?

    The evidence is the forecast's own thread plus the strongest news of the
    window, so a signpost can be hit by a story the forecast was not filed under.
    """
    out = []
    for f in open_forecasts():
        lines = []
        if f["thread_id"]:
            lines += [r["line"] for r in db.query(
                """SELECT line FROM thread_events WHERE thread_id=%s AND happened > %s
                   ORDER BY happened LIMIT 20""", (f["thread_id"], since))]
        if not lines:
            out.append({"id": f["id"], "hits": [], "evidence": 0})
            continue
        qs, keys = {}, {}
        for si, s in enumerate(f["scenarios"]):
            for pi, sp in enumerate(s.get("signposts") or []):
                k = f"s{si}_{pi}"
                keys[k] = (s["name"], sp)
                qs[k] = judge.yesno(f"According to these reports, has the following happened: {sp}?")
        if not qs:
            continue
        a = judge.ask("\n".join(f"- {x}" for x in lines), qs, purpose="signpost",
                      subject=f"forecast:{f['id']}")
        hits = [{"scenario": keys[k][0], "signpost": keys[k][1], "p": round(v["p"], 2)}
                for k, v in a.items() if v.get("p", 0) >= 0.6]
        out.append({"id": f["id"], "hits": hits, "evidence": len(lines)})
    return out


def overdue() -> list[dict]:
    return db.query("""SELECT id, question, scenarios, resolve_by FROM forecasts
                       WHERE status='open' AND resolve_by IS NOT NULL AND resolve_by < current_date""")


def record() -> dict:
    row = db.one("""SELECT count(*) FILTER (WHERE status='open') AS open,
                           count(*) FILTER (WHERE status='resolved') AS resolved,
                           avg(brier) FILTER (WHERE status='resolved') AS brier
                    FROM forecasts""")
    return {"open": row["open"], "resolved": row["resolved"],
            "brier": round(float(row["brier"]), 3) if row["brier"] is not None else None}
