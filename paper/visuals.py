"""Visuals for the paper: planned for each story, built from evidence, checked.

The paper used to carry one chart per story at most, usually the same Fed and
gold lines every day. Now one System 2 call reads every story and picks the
one to three visuals that would explain *that story's argument*, from a fixed
grammar:

    chart       measured market data from our database (storycharts)
    number      one figure that carries the story, with its context
    compare     two to six figures side by side (bars)
    chain       the causal chain: A leads to B leads to C
    timeline    how we got here
    scenarios   the paths from here, with what would tell them apart
    figures     data we do not hold, found by grounded web search, cited
    simulation  code written for the question, run in our sandbox, as a fan
    image       an illustration for the hardest concept of the day (rare)

Numbers are never the planner's: a number or compare card must use figures
that appear in the story's own text; figures come with their sources;
simulations come from code that ran. Anything that fails its check is
dropped — a missing visual beats a wrong one.

Also here: the markets close, the standing strip of gold, silver, oil,
copper, the dollar, the 10-year, the S&P and bitcoin at the bottom of the paper.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path

import db
from brain import observe

log = logging.getLogger("mia.paper.visuals")

KINDS = ("chart", "number", "compare", "chain", "timeline", "scenarios", "figures", "simulation", "image")
PER_STORY = 3
MAX_FIGURES = 3          # grounded searches per paper
MAX_SIMULATIONS = 2      # sandbox runs per paper
MAX_CHARTS = 12
IMAGES_PER_DAY = 3
IMAGE_MONTHLY_USD = 10.0
IMAGE_USD = 0.04         # per image, Gemini flash image, conservative
IMAGE_MODEL = "gemini-3.1-flash-image"
GEN_DIR = Path(__file__).resolve().parent.parent / "web" / "static" / "gen"

CLOSE = [("GOLD", "Gold"), ("SILVER", "Silver"), ("OIL", "Oil"), ("COPPER", "Copper"),
         ("DXY", "Dollar index"), ("US10Y", "US 10-year"), ("SPX", "S&P 500"), ("BTC", "Bitcoin")]

_GRAMMAR = """Visual kinds (pick what explains the argument, not what decorates it):
- chart: measured market data. Fields: chart_kind (price | compare | performance), symbols, days. Only
  when the market's move is part of the story. Never repeat a chart another story already uses.
- number: the one figure that carries the story. Fields: value (exactly as written in the story),
  label, context (one line: compared with what).
- compare: two to six figures side by side, all in the same unit. Fields: items [{label, value (a number
  from the story), unit}].
- chain: the causal mechanism, three to six steps. Fields: steps [{label (under 7 words), detail (one line)}].
- timeline: how we got here, three to seven dated events. Fields: events [{when, what}].
- scenarios: two to four paths from here. Fields: rows [{name, odds (optional words like "likely"),
  what, signpost}].
- figures: data we do not hold (e.g. tariff rates by country, a company's revenue by segment).
  Fields: question (precise, answerable with 3-10 numbers), unit. A researcher fetches cited numbers.
- simulation: a question best answered by running numbers (a rate path, a scenario's impact on a price,
  a Monte Carlo of a series). Fields: question, symbols (series it needs, from the instrument list),
  horizon (e.g. "12 months"). A quant writes and runs the code.
- image: only for a concept hard to picture (at most one in the whole paper). Fields: prompt (a plain
  description of the concept to illustrate, no text in the image), alt."""

_VISUAL = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "title": {"type": "string", "description": "short title, a finding where possible"},
        "why": {"type": "string", "description": "one line: what the reader should take from it"},
        "chart_kind": {"type": "string", "enum": ["price", "compare", "performance"]},
        "symbols": {"type": "array", "items": {"type": "string"}},
        "days": {"type": "integer"},
        "value": {"type": "string"}, "label": {"type": "string"}, "context": {"type": "string"},
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "label": {"type": "string"}, "value": {"type": "number"}, "unit": {"type": "string"}}}},
        "steps": {"type": "array", "items": {"type": "object", "properties": {
            "label": {"type": "string"}, "detail": {"type": "string"}}}},
        "events": {"type": "array", "items": {"type": "object", "properties": {
            "when": {"type": "string"}, "what": {"type": "string"}}}},
        "rows": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "odds": {"type": "string"}, "what": {"type": "string"},
            "signpost": {"type": "string"}}}},
        "question": {"type": "string"}, "unit": {"type": "string"}, "horizon": {"type": "string"},
        "prompt": {"type": "string"}, "alt": {"type": "string"},
    },
    "required": ["kind", "title"],
}

_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "stories": {"type": "array", "items": {
            "type": "object",
            "properties": {"ref": {"type": "string"},
                           "visuals": {"type": "array", "items": _VISUAL}},
            "required": ["ref", "visuals"]}},
        "markets_close": {"type": "string", "description": "120-200 words: what the closing numbers say "
                          "together and why, tied to today's stories. Explain, never advise."},
    },
    "required": ["stories", "markets_close"],
}


# ───────────────────────────────── checks ───────────────────────────────────
_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _numbers_in(text: str) -> set[str]:
    """Every number in a text, normalised (no thousands commas, no trailing zeros)."""
    out = set()
    for m in _NUM.findall(text or ""):
        n = m.replace(",", "")
        try:
            f = float(n)
        except ValueError:
            continue
        out.add(_norm(f))
    return out


def _norm(f: float) -> str:
    return f"{f:.4f}".rstrip("0").rstrip(".")


def _in_text(value, numbers: set[str]) -> bool:
    if isinstance(value, (int, float)):
        return _norm(float(value)) in numbers
    found = _NUM.findall(str(value or ""))
    return bool(found) and all(_norm(float(x.replace(",", ""))) in numbers for x in found)


def _clip(s, n: int) -> str:
    return " ".join(str(s or "").split())[:n]


def check(v: dict, story_text: str) -> dict | None:
    """A card visual made safe, or None. Charts, figures, simulations and images
    are checked where they are built."""
    kind = v.get("kind")
    title, why = _clip(v.get("title"), 90), _clip(v.get("why"), 180)
    nums = _numbers_in(story_text)
    if kind == "number":
        if not v.get("value") or not _in_text(v["value"], nums):
            return None
        return {"kind": kind, "title": title, "why": why, "value": _clip(v["value"], 24),
                "label": _clip(v.get("label"), 80), "context": _clip(v.get("context"), 160)}
    if kind == "compare":
        items = [{"label": _clip(i.get("label"), 40), "value": float(i["value"]), "unit": _clip(i.get("unit"), 8)}
                 for i in v.get("items") or []
                 if isinstance(i.get("value"), (int, float)) and math.isfinite(i["value"])
                 and i.get("label") and _in_text(i["value"], nums)]
        if items:   # bars share one scale: keep the items in the commonest unit
            units = [i["unit"].strip().lower() for i in items]
            common = max(set(units), key=units.count)
            items = [i for i, u in zip(items, units) if u == common]
        if not 2 <= len(items) <= 6:
            return None
        return {"kind": kind, "title": title, "why": why, "items": items}
    if kind == "chain":
        steps = [{"label": _clip(s.get("label"), 60), "detail": _clip(s.get("detail"), 160)}
                 for s in v.get("steps") or [] if s.get("label")]
        return {"kind": kind, "title": title, "why": why, "steps": steps} if 3 <= len(steps) <= 6 else None
    if kind == "timeline":
        ev = [{"when": _clip(e.get("when"), 24), "what": _clip(e.get("what"), 160)}
              for e in v.get("events") or [] if e.get("when") and e.get("what")]
        return {"kind": kind, "title": title, "why": why, "events": ev} if 3 <= len(ev) <= 8 else None
    if kind == "scenarios":
        rows = [{"name": _clip(r.get("name"), 60), "odds": _clip(r.get("odds"), 24),
                 "what": _clip(r.get("what"), 200), "signpost": _clip(r.get("signpost"), 160)}
                for r in v.get("rows") or [] if r.get("name") and r.get("what")]
        return {"kind": kind, "title": title, "why": why, "rows": rows} if 2 <= len(rows) <= 4 else None
    return None


def _finite_list(xs, n: int | None = None) -> list[float] | None:
    try:
        out = [float(x) for x in xs]
    except (TypeError, ValueError):
        return None
    if not out or not all(math.isfinite(x) for x in out) or (n is not None and len(out) != n):
        return None
    return out


def _label(a) -> str:
    """An axis label people can read: 1000000000.0 becomes 1bn."""
    try:
        f = float(str(a).replace(",", ""))
    except ValueError:
        return str(a)[:16]
    for div, suf in ((1e12, "tn"), (1e9, "bn"), (1e6, "m"), (1e3, "k")):
        if abs(f) >= div:
            return f"{f / div:g}{suf}"
    return f"{f:g}"


def fan_spec(key: str, out: dict, title: str, why: str) -> dict | None:
    """A simulation's printed JSON as a fan chart, or None if it is malformed."""
    x = [_label(a) for a in (out.get("x") or [])][:400]
    if len(x) < 3:
        return None
    bands = {b: _finite_list(out.get(b), len(x)) for b in ("p05", "p25", "p50", "p75", "p95")}
    if any(v is None for v in bands.values()):
        return None
    for i in range(len(x)):
        col = [bands[b][i] for b in ("p05", "p25", "p50", "p75", "p95")]
        if col != sorted(col):
            return None                      # percentiles out of order: the code is wrong
    unit = _clip(out.get("unit"), 8)
    series = [
        {"name": "95th", "data": [round(v, 4) for v in bands["p95"]], "color": "#94A3B8", "dashed": True, "width": 1},
        {"name": "75th", "data": [round(v, 4) for v in bands["p75"]], "color": "#475569", "dashed": True, "width": 1.2},
        {"name": "Median", "data": [round(v, 4) for v in bands["p50"]], "color": "#F2652A", "width": 2.2},
        {"name": "25th", "data": [round(v, 4) for v in bands["p25"]], "color": "#475569", "dashed": True, "width": 1.2},
        {"name": "5th", "data": [round(v, 4) for v in bands["p05"]], "color": "#94A3B8", "dashed": True, "width": 1},
    ]
    note = _clip(out.get("note"), 160)
    return {"key": key, "type": "line", "title": title, "x": x, "series": series, "yLabel": unit,
            "subtitle": "Simulated paths: median, middle half and 90% range" + (f" · {note}" if note else "")
                        + (f" · {why}" if why else ""), "story": True, "sim": True}


def figures_spec(key: str, items: list[dict], title: str, unit: str, why: str) -> dict | None:
    rows = []
    for i in items[:12]:
        v = i.get("value")
        if not isinstance(v, (int, float)) or not math.isfinite(v) or not i.get("label") or not i.get("source"):
            continue
        rows.append((_clip(i["label"], 32), float(v), _clip(i["source"], 200)))
    if len(rows) < 3:
        return None
    rows.sort(key=lambda r: r[1])
    hosts = sorted({re.sub(r"^www\.", "", re.sub(r"^https?://([^/]+).*$", r"\1", s)) for _, _, s in rows})
    return {"key": key, "type": "bar_h", "title": title, "categories": [r[0] for r in rows],
            "values": [round(r[1], 4) for r in rows], "notes": [r[2] for r in rows],
            "unit": _clip(unit, 8), "signColour": False, "colour": "#0F172A",
            "subtitle": (why + " · " if why else "") + "Source: " + ", ".join(hosts[:4]),
            "sources": [r[2] for r in rows], "story": True}


# ───────────────────────────────── builders ─────────────────────────────────
def _figures(key: str, v: dict) -> dict | None:
    from brain import agent_gemini

    q = _clip(v.get("question"), 300)
    if not q:
        return None
    res = agent_gemini.run_agent(
        system=("You are a data researcher. Search the web first, always, then answer with numbers you "
                "found in sources you actually read. "
                "Reply with JSON only: {\"items\": [{\"label\": short name under 20 characters, \"value\": number, "
                "\"source\": url}], "
                "\"unit\": str}. 3 to 10 items, one number each, every one with the URL it came from. "
                "If you cannot find sourced numbers, reply {\"items\": []}."),
        user_message=f"{q}\nToday is {datetime.now(timezone.utc):%d %B %Y}.",
        model="gemini-flash-latest", purpose="paper.visual.figures",
        max_turns=4, max_tokens=4000, effort="low", use_web_search=True)
    # Grounding cites each page it read; its title is the site's domain. A
    # number whose source was not among them was not found by searching.
    cited = {str(c.get("title") or "").lower().removeprefix("www.") for c in res.get("citations") or []}
    if not cited:
        return None
    text = res.get("text") or ""
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        return None
    items = [i for i in data.get("items") or [] if isinstance(i, dict)
             and any(h and h in str(i.get("source") or "").lower() for h in cited)]
    return figures_spec(key, items, _clip(v.get("title"), 90),
                        data.get("unit") or v.get("unit") or "", _clip(v.get("why"), 140))


_SIM_SYSTEM = """You write short Python for a sandbox with pandas and numpy (no network,
12 seconds). `series(name)` returns a daily pandas Series for the listed instruments.
Answer the question with a simulation and print exactly one JSON object:
{"x": [period labels], "p05": [...], "p25": [...], "p50": [...], "p75": [...], "p95": [...],
 "unit": "%"|"$"|"bp"|..., "note": "one line on the method and its main assumption"}
Every list the same length (6 to 60 points), percentiles in order at each point. x holds short
human labels ("Mar 27", "M6", "$2bn"), not raw numbers or timestamps.
Calibrate from the data (volatility, drift) rather than inventing parameters; state any
assumption in note. Use a fixed random seed. Reply with the code only."""


def _simulate(key: str, v: dict, instruments: list[str]) -> dict | None:
    from brain import router, sandbox

    syms = [s for s in (v.get("symbols") or []) if s in instruments][:4]
    q = _clip(v.get("question"), 400)
    if not q:
        return None
    user = f"Question: {q}\nHorizon: {_clip(v.get('horizon'), 40) or '12 months'}\nSeries available: {syms or 'none'}"
    for attempt in range(2):
        code, _, _ = router.complete_text("desk", system=_SIM_SYSTEM, user=user,
                                          purpose="paper.visual.simulation", max_tokens=2500)
        code = re.sub(r"^```\w*\n|```\s*$", "", code.strip(), flags=re.M)
        run = sandbox.run(code, syms)
        if run["ok"]:
            try:
                out = json.loads(run["stdout"].strip().splitlines()[-1])
            except (ValueError, IndexError):
                out = None
            spec = fan_spec(key, out or {}, _clip(v.get("title"), 90), _clip(v.get("why"), 140)) if out else None
            if spec:
                spec["code"] = code[:6000]
                return spec
            err = "the printed JSON was missing, malformed or had percentiles out of order"
        else:
            err = run["error"]
        user += f"\n\nYour previous code failed: {err}\nFix it."
    return None


def images_left() -> int:
    today = db.one("""SELECT count(*) n FROM api_calls WHERE purpose='paper.visual.image'
                      AND created_at > now() - interval '24 hours'""")["n"]
    month = float(db.one("""SELECT coalesce(sum(usd),0) s FROM api_calls WHERE purpose='paper.visual.image'
                            AND created_at > now() - interval '30 days'""")["s"])
    return max(0, min(IMAGES_PER_DAY - today, int((IMAGE_MONTHLY_USD - month) // IMAGE_USD)))


def _image(key: str, v: dict) -> dict | None:
    import httpx

    from brain import client, spend

    prompt = _clip(v.get("prompt"), 600)
    if not prompt or images_left() <= 0:
        return None
    client.check_budget(IMAGE_USD)
    r = httpx.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{IMAGE_MODEL}:generateContent",
        params={"key": os.environ["GEMINI_API_KEY"]}, timeout=90,
        json={"contents": [{"parts": [{"text":
              "An editorial illustration for a financial newspaper. Clean, flat, restrained palette of "
              "slate, white and one orange accent. No text, letters, numbers or logos anywhere in the image. "
              f"Concept: {prompt}"}]}],
              "generationConfig": {"responseModalities": ["IMAGE"]}})
    db.execute("""INSERT INTO api_calls (provider,model,purpose,input_tokens,output_tokens,usd,owner)
                  VALUES ('gemini',%s,'paper.visual.image',0,0,%s,%s)""", (IMAGE_MODEL, IMAGE_USD, spend.owner()))
    r.raise_for_status()
    parts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
    blob = next((p["inlineData"] for p in parts if p.get("inlineData")), None)
    if not blob or not blob.get("data"):
        return None
    raw = base64.b64decode(blob["data"])
    ext = "png" if "png" in (blob.get("mimeType") or "png") else "jpg"
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{datetime.now(timezone.utc):%Y%m%d}-{hashlib.sha1(raw).hexdigest()[:12]}.{ext}"
    (GEN_DIR / name).write_bytes(raw)
    return {"kind": "image", "title": _clip(v.get("title"), 90), "why": _clip(v.get("why"), 180),
            "src": f"/static/gen/{name}", "alt": _clip(v.get("alt") or v.get("prompt"), 200)}


# ───────────────────────────────── markets close ────────────────────────────
def markets_close() -> list[dict]:
    """The standing strip: last, day and month change, a 30-session sparkline."""
    from signals import storycharts

    rates = storycharts._rates()
    out = []
    for sym, name in CLOSE:
        s = storycharts.series(sym, 45)
        if s is None:
            continue
        # The daily frame is forward-filled over holidays; a repeated last
        # close is not a day of no change, it is a day with no market.
        while len(s) > 2 and s.iloc[-1] == s.iloc[-2]:
            s = s.iloc[:-1]
        if len(s) < 22:
            continue
        last, prev, month = float(s.iloc[-1]), float(s.iloc[-2]), float(s.iloc[-22])
        rate = sym in rates
        day = (last - prev) * 100 if rate else (last / prev - 1) * 100
        mon = (last - month) * 100 if rate else (last / month - 1) * 100
        out.append({"symbol": sym, "name": name, "last": round(last, 4), "rate": rate,
                    "day": round(day, 2), "month": round(mon, 2), "unit": "bp" if rate else "%",
                    "spark": [round(float(x), 4) for x in s.iloc[-30:]],
                    "asof": str(s.index[-1])[:10]})
    return out


# ───────────────────────────────── planning ─────────────────────────────────
def _story_text(s: dict) -> str:
    return " ".join(str(s.get(k) or "") for k in ("headline", "standfirst", "body", "why_it_matters", "markets"))


def plan(stories: list[dict], close: list[dict], instruments: list[str]) -> dict:
    from brain import router

    listing = [{"ref": f"s{i}", "headline": s.get("headline"), "standfirst": s.get("standfirst"),
                "body": (s.get("body") or "")[:1600], "for_markets": s.get("markets"),
                "desk_chart_idea": s.get("chart")} for i, s in enumerate(stories)]
    user = (f"Today: {datetime.now(timezone.utc):%A %d %B %Y}.\n\n{_GRAMMAR}\n\n"
            f"Instruments a chart or simulation may name: {', '.join(instruments)}\n\n"
            f"Rules:\n- Return an entry for EVERY story, s0 to s{len(stories) - 1}. Front-page stories (s0-s3) "
            "get two or three visuals; every other story gets one or two.\n"
            "- The strongest visual comes first: it sits under the first paragraph.\n"
            "- Explain first, decorate never. Most stories are best served by a chain (the mechanism), "
            "scenarios (the paths), a number or a compare card. A chart only when the market move is "
            "itself part of the story; at most eight charts in the paper and never two showing the same "
            "symbols. desk_chart_idea is a hint, not an instruction.\n"
            "- figures (up to three): where the story needs a set of 3-10 comparable numbers in one unit "
            "that we do not hold (tariff rates by country, revenue by segment, output by producer). Never "
            "for lists of names, maps or anything not numeric.\n"
            "- simulation: the paper should carry one or two. Pick the stories whose question turns on a "
            "path or a distribution (a policy-rate path, a price under a scenario, the odds of a level "
            "being reached) and name the series it needs.\n"
            "- At most one image in the whole paper.\n"
            "- Number and compare cards use only numbers written in that story, exactly as written. "
            "If the story has no such number, choose another kind.\n\n"
            f"# Closing numbers for the markets close\n{json.dumps(close, default=str)[:3000]}\n\n"
            f"# Stories\n{json.dumps(listing, ensure_ascii=False, default=str)}")
    payload, _ = router.complete_json(
        "desk", system=("You are the graphics editor of a personal financial newspaper. You decide "
                        "which visuals explain each story best. You never invent numbers."),
        user=user, schema=_PLAN_SCHEMA, purpose="paper.visual.plan", max_tokens=9000)
    return payload


def build(stories: list[dict], deadline_s: float = 240) -> dict:
    """Plan and build the visuals for every story, in place.

    Sets s["visuals"] = [key, ...] on each story and returns
    {"charts": {...}, "visuals": {...}, "close": [...], "close_note": str}.
    Charts go to the chart renderer; cards, figures and images to visuals.js.
    """
    from signals import storycharts

    instruments = storycharts.instruments()
    close = []
    try:
        close = markets_close()
    except Exception as exc:  # noqa: BLE001
        log.warning("markets close failed: %s", exc)
    with observe.stage(f"visuals({len(stories)})", kind="generic") as sp:
        try:
            planned = plan(stories, close, instruments)
        except Exception as exc:  # noqa: BLE001
            from brain import client

            if isinstance(exc, client.BudgetExceeded):
                raise
            log.warning("visual plan failed: %s", exc)
            return {"charts": {}, "visuals": {}, "close": close, "close_note": ""}

        by_ref = {p.get("ref"): (p.get("visuals") or [])[:PER_STORY] for p in planned.get("stories") or []}
        charts, visuals, jobs, seen_charts = {}, {}, [], set()
        quota = {"figures": MAX_FIGURES, "simulation": MAX_SIMULATIONS, "image": min(1, images_left())}
        n = 0
        for i, s in enumerate(stories):
            s["visuals"] = []
            text = _story_text(s)
            for v in by_ref.get(f"s{i}", []):
                kind = v.get("kind")
                n += 1
                key = f"v{n}"
                if kind == "chart":
                    sig = (v.get("chart_kind"), tuple(sorted(v.get("symbols") or [])))
                    if sig in seen_charts or len(charts) >= MAX_CHARTS or not v.get("symbols"):
                        continue
                    seen_charts.add(sig)
                    spec = storycharts.build({"kind": v.get("chart_kind"), "symbols": v.get("symbols"),
                                              "days": v.get("days") or 126, "title": v.get("title"),
                                              "why": v.get("why")}, key)
                    if spec:
                        charts[key] = spec
                        s["visuals"].append(key)
                elif kind in quota:
                    if quota[kind] <= 0:
                        continue
                    quota[kind] -= 1
                    s["visuals"].append(key)               # placeholder; dropped below if it fails
                    jobs.append((key, kind, v, s))
                else:
                    card = check(v, text)
                    if card:
                        visuals[key] = card
                        s["visuals"].append(key)

        # The slow ones in parallel, each bounded; a late one is simply absent.
        def run(job):
            key, kind, v, _ = job
            try:
                if kind == "figures":
                    return key, "chart", _figures(key, v)
                if kind == "simulation":
                    return key, "chart", _simulate(key, v, instruments)
                return key, "visual", _image(key, v)
            except Exception as exc:  # noqa: BLE001
                from brain import client

                if isinstance(exc, client.BudgetExceeded):
                    return key, None, None
                log.warning("visual %s (%s) failed: %s", key, kind, exc)
                return key, None, None

        if jobs:
            ex = ThreadPoolExecutor(max_workers=6)
            futs = [observe.ctx_submit(ex, run, j) for j in jobs]
            wait(futs, timeout=deadline_s)
            ex.shutdown(wait=False, cancel_futures=True)
            for f in futs:
                if f.done() and not f.exception():
                    key, where, spec = f.result()
                    if spec and where == "chart":
                        charts[key] = spec
                    elif spec and where == "visual":
                        visuals[key] = spec
        for s in stories:
            s["visuals"] = [k for k in s["visuals"] if k in charts or k in visuals]
        sp.set_output({"charts": len(charts), "cards": len(visuals),
                       "kinds": sorted({(visuals.get(k) or {}).get("kind", "chart") for s in stories for k in s["visuals"]})})
    return {"charts": charts, "visuals": visuals, "close": close,
            "close_note": _clip(planned.get("markets_close"), 1600)}
