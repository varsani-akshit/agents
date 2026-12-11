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


def _split(body_html: str) -> tuple[str, str]:
    """The first paragraph and the rest: the strongest visual sits between them."""
    i = body_html.find("</p>")
    return (body_html[:i + 4], body_html[i + 4:]) if i != -1 else (body_html, "")


def spark_path(values: list[float], w: int = 120, h: int = 32) -> str:
    """An SVG polyline for a sparkline, drawn in the page's own units."""
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    step = w / (len(vals) - 1)
    return " ".join(f"{i * step:.1f},{h - 2 - (v - lo) / span * (h - 4):.1f}" for i, v in enumerate(vals))


def _story(s: dict, titles: dict) -> dict:
    tid = s.get("thread_id")
    body_html = _md(s.get("body"))
    first, rest = _split(body_html)
    return {
        **s,
        "body_html": body_html,
        "body_first": first,
        "body_rest": rest,
        "visuals": s.get("visuals") or ([s["chart_key"]] if s.get("chart_key") else []),
        "anchor": f"s{tid}" if tid else "s-" + re.sub(r"\W+", "-", (s.get("headline") or "")[:30].lower()),
        "story_title": titles.get(str(tid)) or titles.get(tid),
        "minutes": max(1, round(_depth_words(s) / 230)),
        # Papers written before summaries existed lead with the standfirst.
        "summary": s.get("summary") or s.get("standfirst") or "",
        "dek": s.get("standfirst") if s.get("summary") else "",
        "also": [a for a in s.get("also") or [] if (a.get("line") or "").strip()],
    }


def _depth_words(s: dict) -> int:
    return sum(len((s.get(k) or "").split()) for k in ("body", "why_it_matters", "markets", "connects", "what_next"))


def _quick_words(s: dict) -> int:
    """What the reader reads without opening anything."""
    return len(f'{s.get("headline", "")} {s.get("summary") or s.get("standfirst") or ""} {s.get("takeaway") or ""}'.split()) + sum(
        len((a.get("line") or "").split()) for a in s.get("also") or [])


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
    every = front + [x for s in secs for x in s["stories"]]
    quick = sum(_quick_words(x) for x in every) + sum(len((b.get("line") or "").split()) for s in secs for b in s["briefs"])
    full = sum(_depth_words(x) for x in every)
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
        "visuals": p.get("visuals") or {},
        "close": [{**c, "path": spark_path(c.get("spark") or [])} for c in p.get("close") or []],
        "close_note": p.get("close_note") or "",
        "minutes": max(3, round(quick / 230)),
        "minutes_full": max(5, round((quick + full) / 230)),
        "stories_n": len(every) + sum(len(x.get("also") or []) for x in every),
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


def _email_visual(key: str, m: dict, anchor: str) -> str:
    """A visual for the email: cards as inline HTML, charts as a link to the site."""
    box = f'margin:0 0 16px;padding:12px 14px;border:1px solid {RULE};border-radius:6px;font:14px/1.5 {_SANS};color:{INK}'
    if key in (m.get("charts") or {}):
        c = m["charts"][key]
        return (f'<p style="{box}"><strong>{html.escape(c.get("title") or "Chart")}</strong><br>'
                f'<span style="color:{MUTED}">{html.escape(c.get("subtitle") or "")}</span><br>'
                f'<a href="{SITE}/paper#{anchor}" style="color:{ACCENT}">See the chart on the site</a></p>')
    v = (m.get("visuals") or {}).get(key)
    if not v:
        return ""
    e, t = html.escape, f'<strong>{html.escape(v.get("title") or "")}</strong><br>'
    k = v.get("kind")
    if k == "number":
        inner = (f'<span style="color:{MUTED}">{e(v["title"])}</span><br>'
                 f'<span style="font:700 32px/1.2 {_SANS}">{e(v["value"])}</span><br>{e(v.get("label") or "")}'
                 + (f'<br><span style="color:{MUTED}">{e(v["context"])}</span>' if v.get("context") else ""))
    elif k == "compare":
        inner = t + "<br>".join(f'{e(i["label"])}: <strong>{i["value"]:g}{e(i.get("unit") or "")}</strong>' for i in v["items"])
    elif k == "chain":
        inner = t + " → ".join(f'<strong>{e(x["label"])}</strong>' for x in v["steps"])
    elif k == "timeline":
        inner = t + "<br>".join(f'<span style="color:{MUTED}">{e(x["when"])}</span> {e(x["what"])}' for x in v["events"])
    elif k == "scenarios":
        inner = t + "<br>".join(f'<strong>{e(r["name"])}</strong>{" (" + e(r["odds"]) + ")" if r.get("odds") else ""}: {e(r["what"])}'
                                for r in v["rows"])
    elif k == "image":
        inner = f'<img src="{SITE}{e(v["src"])}" alt="{e(v.get("alt") or "")}" width="600" style="width:100%;height:auto;border-radius:4px">'
    else:
        return ""
    return f'<div style="{box}">{inner}</div>'


def _email_story(s: dict, lead: bool = False, m: dict | None = None) -> str:
    size = 30 if lead else 23
    out = [f'<h2 style="margin:0 0 8px;font:700 {size}px/1.2 {_SERIF};color:{INK}">'
           f'<a href="{SITE}/paper#{s["anchor"]}" style="color:{INK};text-decoration:none">'
           f'{html.escape(s.get("headline") or "")}</a></h2>']
    if s.get("summary"):
        out.append(f'<p style="margin:0 0 14px;font:17px/1.55 {_SANS};color:{INK}">{html.escape(s["summary"])}</p>')
    if m and s.get("visuals"):
        out.extend(_email_visual(k, m, s["anchor"]) for k in s["visuals"][:1])
    if s.get("takeaway"):
        out.append(f'<p style="margin:0 0 10px;font:15px/1.5 {_SANS};color:{INK}">'
                   f'<strong>For markets.</strong> {html.escape(s["takeaway"])}</p>')
    for a in s.get("also") or []:
        out.append(f'<p style="margin:0 0 6px;font:14px/1.5 {_SANS};color:{MUTED}">· {html.escape(a["line"])}</p>')
    out.append(f'<p style="margin:8px 0 0;font:14px/1.4 {_SANS}"><a href="{SITE}/paper#{s["anchor"]}" '
               f'style="color:{MUTED}">Read more · {s.get("minutes", 1)} min</a></p>')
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
        parts.append(_email_story(s, lead=i == 0, m=m))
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
                         f'<p style="margin:0 0 8px;font:16px/1.5 {_SERIF};color:{INK}">'
                         f'{html.escape(s.get("summary") or "")}</p>'
                         + (f'<p style="margin:0 0 16px;font:14px/1.5 {_SANS};color:{MUTED}"><strong>For markets.</strong> '
                            f'{html.escape(s["takeaway"])}</p>' if s.get("takeaway") else ""))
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
    if m.get("close"):
        parts.append(rule + _kicker("Markets close"))
        rows = []
        for c in m["close"]:
            level = f"{c['last']:.2f}%" if c["rate"] else f"{c['last']:,.2f}"
            move = f"{c['day']:+.0f}{c['unit']}" if c["rate"] else f"{c['day']:+.2f}{c['unit']}"
            colour = "#15803d" if c["day"] > 0 else "#b91c1c" if c["day"] < 0 else MUTED
            rows.append(f'<tr><td style="padding:5px 0;font:14px/1.4 {_SANS};color:{INK}">{html.escape(c["name"])}</td>'
                        f'<td style="padding:5px 8px;font:600 14px/1.4 {_SANS};text-align:right">{level}</td>'
                        f'<td style="padding:5px 0;font:14px/1.4 {_SANS};text-align:right;color:{colour}">{move}</td></tr>')
        cells = "".join(rows)
        parts.append(f'<table style="width:100%;border-collapse:collapse;margin:0 0 12px">{cells}</table>')
        if m.get("close_note"):
            parts.append(f'<p style="margin:0 0 14px;font:16px/1.55 {_SERIF};color:{INK}">{html.escape(m["close_note"])}</p>')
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
