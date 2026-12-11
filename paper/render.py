"""The paper as a reader sees it: the page model, and the email.

The page itself is web/templates/paper.html; this module shapes an edition's
payload into what that template and the email both read, so the two never
disagree about what is in the paper.
"""
from __future__ import annotations

import html
import logging
import os
import re

import markdown as md

import db
from paper import sections

log = logging.getLogger("mia.paper.render")

SITE = os.getenv("MIA_SITE_URL", "https://alfred.akshit.fyi").rstrip("/")
REGION_NAMES = {"US": "United States", "AU": "Australia", "IN": "India"}


def _md(text: str | None) -> str:
    return md.markdown(text or "", extensions=["tables", "sane_lists"])


def latest_id() -> int | None:
    row = db.one("SELECT id FROM editions WHERE status='published' ORDER BY created_at DESC LIMIT 1")
    return row and row["id"]


def load(edition_id: int) -> dict | None:
    return db.one("SELECT * FROM editions WHERE id=%s", (edition_id,))


def _story(s: dict, titles: dict) -> dict:
    tid = s.get("thread_id")
    return {
        **s,
        "body_html": _md(s.get("body")),
        "anchor": f"s{tid}" if tid else "s-" + re.sub(r"\W+", "-", (s.get("headline") or "")[:30].lower()),
        "story_title": titles.get(str(tid)) or titles.get(tid),
        "minutes": max(1, round(len((s.get("body") or "").split()) / 230)),
    }


def model(edition: dict) -> dict:
    """Everything the page and the email render, in reading order."""
    p = edition["payload"]
    titles = p.get("thread_titles") or {}
    secs = []
    for key in sections.ORDER:
        s = (p.get("sections") or {}).get(key)
        if not s or not (s.get("stories") or s.get("briefs")):
            continue
        secs.append({"key": key, "title": s.get("title") or sections.title(key),
                     "stories": [_story(x, titles) for x in s.get("stories", [])],
                     "briefs": s.get("briefs", [])})
    front = [_story(x, titles) for x in p.get("front", [])]
    words = sum(len((x.get("body") or "").split()) for x in front) + sum(
        len((x.get("body") or "").split()) for s in secs for x in s["stories"])
    bp = p.get("big_picture") or None
    if bp:
        bp = {**bp, "body_html": _md(bp.get("body"))}
    futures = p.get("futures") or {}
    fc_ids = futures.get("new", [])
    open_fc = db.query(
        """SELECT f.id, f.question, f.scenarios, f.resolve_by, f.created_at, f.history,
                  t.title AS story FROM forecasts f LEFT JOIN threads t ON t.id=f.thread_id
           WHERE f.status='open' ORDER BY (f.id = ANY(%s)) DESC, f.created_at DESC LIMIT 12""",
        (fc_ids or [0],))
    for f in open_fc:
        f["is_new"] = f["id"] in fc_ids
        hist = f.get("history") or []
        prev = hist[-2]["scenarios"] if len(hist) >= 2 and "scenarios" in hist[-2] else None
        prev_p = {s["name"]: s["p"] for s in prev} if prev else {}
        for s in f["scenarios"]:
            s["pct"] = round(s["p"] * 100)
            s["delta"] = round((s["p"] - prev_p[s["name"]]) * 100) if s["name"] in prev_p else None
        f["why"] = hist[-1].get("why") if hist and not f["is_new"] else None
    versions = db.query("""SELECT id, version, created_at, trigger FROM editions
                           WHERE edition_date=%s AND status='published' ORDER BY version""",
                        (edition["edition_date"],))
    return {
        "id": edition["id"],
        "version": edition.get("version") or 1,
        "versions": versions,
        "date": edition["edition_date"],
        "title": p.get("title") or edition["title"],
        "standfirst": p.get("standfirst") or "",
        "front": front,
        "sections": secs,
        "briefing": p.get("briefing") or [],
        "connections": [{**c, "body_html": _md(c.get("body"))} for c in p.get("connections") or []],
        "big_picture": bp,
        "columns": [{**c, "body_html": _md(c.get("body"))} for c in p.get("columns") or []],
        "watch": p.get("watch") or [],
        "forecasts": open_fc,
        "record": futures.get("record") or {},
        "resolved": futures.get("resolved") or [],
        "charts": p.get("charts") or {},
        "minutes": max(5, round(words / 230)),
        "usd": edition.get("usd"),
        "errors": (p.get("meta") or {}).get("errors") or [],
        "regions": {REGION_NAMES[c]: ids for c, ids in (p.get("regions") or {}).items() if c in REGION_NAMES},
    }


# ─────────────────────────────────── email ──────────────────────────────────
# Email clients ignore <style> blocks unevenly, so every rule is inline.
_SERIF = "Georgia, 'Times New Roman', serif"
_SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
INK, MUTED, RULE, ACCENT, PAPER = "#1a1a1a", "#5f6368", "#e4e0d8", "#9b2c2c", "#fbfaf7"


def _p(html_text: str) -> str:
    return (html_text.replace("<p>", f'<p style="margin:0 0 14px;font:17px/1.6 {_SERIF};color:{INK}">')
            .replace("<ul>", '<ul style="margin:0 0 14px;padding-left:20px">')
            .replace("<li>", f'<li style="margin:0 0 6px;font:16px/1.55 {_SERIF};color:{INK}">'))


def _kicker(text: str) -> str:
    return (f'<div style="font:600 11px/1 {_SANS};letter-spacing:.12em;text-transform:uppercase;'
            f'color:{ACCENT};margin:0 0 10px">{html.escape(text)}</div>')


def _email_story(s: dict, lead: bool = False) -> str:
    size = 30 if lead else 23
    out = [f'<h2 style="margin:0 0 8px;font:700 {size}px/1.2 {_SERIF};color:{INK}">'
           f'<a href="{SITE}/paper#{s["anchor"]}" style="color:{INK};text-decoration:none">'
           f'{html.escape(s.get("headline") or "")}</a></h2>']
    if s.get("standfirst"):
        out.append(f'<p style="margin:0 0 14px;font:italic 18px/1.45 {_SERIF};color:{MUTED}">'
                   f'{html.escape(s["standfirst"])}</p>')
    out.append(_p(s["body_html"]))
    for label, key in (("Why it matters", "why_it_matters"), ("For markets", "markets"), ("The connection", "connects"),
                       ("What next", "what_next")):
        if s.get(key):
            out.append(f'<p style="margin:0 0 10px;font:15px/1.55 {_SANS};color:{INK}">'
                       f'<strong>{label}.</strong> {html.escape(s[key])}</p>')
    return "".join(out)


def email_html(m: dict) -> str:
    rule = f'<hr style="border:0;border-top:1px solid {RULE};margin:32px 0">'
    parts = [
        f'<div style="background:{PAPER};padding:24px 0">'
        f'<div style="max-width:660px;margin:0 auto;padding:0 20px">',
        f'<div style="text-align:center;border-bottom:3px double {INK};padding-bottom:14px;margin-bottom:22px">'
        f'<div style="font:700 13px/1 {_SANS};letter-spacing:.3em;color:{INK}">ALFRED</div>'
        f'<div style="font:12px/1.4 {_SANS};color:{MUTED};margin-top:6px">'
        f'{m["date"]:%A %d %B %Y} · {m["minutes"]} minute read · '
        f'<a href="{SITE}/paper" style="color:{MUTED}">read on the site</a></div></div>',
        f'<h1 style="margin:0 0 10px;font:700 36px/1.12 {_SERIF};color:{INK}">{html.escape(m["title"])}</h1>',
        f'<p style="margin:0 0 26px;font:19px/1.5 {_SERIF};color:{MUTED}">{html.escape(m["standfirst"])}</p>',
    ]
    for i, s in enumerate(m["front"]):
        parts.append(_kicker("Front page") if i == 0 else rule)
        parts.append(_email_story(s, lead=i == 0))
    if m["connections"]:
        parts.append(rule + _kicker("Connections"))
        for c in m["connections"]:
            parts.append(f'<h3 style="margin:0 0 6px;font:700 19px/1.3 {_SERIF};color:{INK}">'
                         f'{html.escape(c["title"])}</h3>' + _p(c["body_html"]))
    for sec in m["sections"]:
        parts.append(rule + _kicker(sec["title"]))
        for s in sec["stories"]:
            parts.append(f'<h3 style="margin:0 0 6px;font:700 20px/1.3 {_SERIF}">'
                         f'<a href="{SITE}/paper#{s["anchor"]}" style="color:{INK};text-decoration:none">'
                         f'{html.escape(s.get("headline") or "")}</a></h3>'
                         f'<p style="margin:0 0 16px;font:16px/1.5 {_SERIF};color:{MUTED}">'
                         f'{html.escape(s.get("standfirst") or "")}</p>')
        for b in sec["briefs"]:
            parts.append(f'<p style="margin:0 0 8px;font:15px/1.5 {_SANS};color:{INK}">· {html.escape(b.get("line") or "")}</p>')
    for c in m["columns"]:
        parts.append(rule + _kicker("Column")
                     + f'<h3 style="margin:0 0 8px;font:700 22px/1.3 {_SERIF};color:{INK}">{html.escape(c["title"])}</h3>'
                     + _p(c["body_html"]))
    if m["forecasts"]:
        parts.append(rule + _kicker("Futures"))
        for f in m["forecasts"][:6]:
            odds = " · ".join(f'{html.escape(s["name"])} <strong>{s["pct"]}%</strong>'
                              + (f' ({s["delta"]:+d})' if s.get("delta") else "")
                              for s in f["scenarios"])
            parts.append(f'<p style="margin:0 0 4px;font:600 16px/1.4 {_SERIF};color:{INK}">'
                         f'{"New · " if f["is_new"] else ""}{html.escape(f["question"])}</p>'
                         f'<p style="margin:0 0 14px;font:14px/1.5 {_SANS};color:{MUTED}">{odds}</p>')
    if m["big_picture"]:
        bp = m["big_picture"]
        parts.append(rule + _kicker("The big picture")
                     + f'<h3 style="margin:0 0 8px;font:700 22px/1.3 {_SERIF};color:{INK}">{html.escape(bp.get("title") or "")}</h3>'
                     + _p(bp["body_html"]))
    if m["watch"]:
        parts.append(rule + _kicker("The week ahead"))
        for w in m["watch"]:
            parts.append(f'<p style="margin:0 0 8px;font:15px/1.5 {_SANS};color:{INK}">'
                         f'<strong>{html.escape(w.get("when") or "")}</strong> — {html.escape(w.get("what") or "")}. '
                         f'<span style="color:{MUTED}">{html.escape(w.get("why") or "")}</span></p>')
    if m["briefing"]:
        parts.append(rule + _kicker("Also today"))
        for b in m["briefing"][:20]:
            parts.append(f'<p style="margin:0 0 6px;font:14px/1.5 {_SANS};color:{INK}">· {html.escape(b.get("line") or b.get("title") or "")}</p>')
    parts.append(f'<p style="margin:36px 0 0;font:12px/1.5 {_SANS};color:{MUTED};text-align:center">'
                 f'Alfred explains; it does not advise. Ask about any story at '
                 f'<a href="{SITE}/paper" style="color:{MUTED}">{SITE.split("//")[-1]}</a>.</p>')
    parts.append("</div></div>")
    return "".join(parts)


def email_text(m: dict) -> str:
    lines = [m["title"], m["standfirst"], ""]
    for s in m["front"]:
        lines += [s.get("headline") or "", s.get("standfirst") or "", ""]
    for sec in m["sections"]:
        lines.append(sec["title"].upper())
        lines += [f"- {s.get('headline')}" for s in sec["stories"]]
        lines += [f"- {b.get('line')}" for b in sec["briefs"]]
        lines.append("")
    lines.append(f"Read the paper: {SITE}/paper")
    return "\n".join(lines)


def email(edition_id: int) -> str | None:
    from notify import email as mail

    e = load(edition_id)
    m = model(e)
    msg_id = mail.send(f"{m['title']} — Alfred, {m['date']:%a %d %b}", email_text(m),
                       html=email_html(m), key=f"edition-{edition_id}")
    if msg_id:
        db.execute("UPDATE editions SET emailed_at=now() WHERE id=%s", (edition_id,))
    return msg_id
