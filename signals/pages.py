"""Alfred's data pages: standing dashboards he curates, each with a written read.

A page is a few headline numbers (KPI cards) and a set of charts, every one a
request to signals/custom.py so it is recomputed from data on load. Once a day
the desk reads the numbers behind each page and writes an overview plus a
short read under every chart. Code computes every figure the writer may use;
the model only explains them.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import db
from signals import custom

log = logging.getLogger("mia.pages")


def _c(cid, series, transform="level", kind="line", period="1y", title="", wide=False):
    return {"id": cid, "wide": wide, "req": {"series": series, "transform": transform, "type": kind,
                                             "period": period, "title": title}}


PAGES = [
    {"slug": "today", "title": "Markets today",
     "kpis": ["GOLD", "SILVER", "OIL", "COPPER", "DXY", "US10Y", "SPX", "BTC"],
     "charts": [
         _c("month", ["GOLD", "SILVER", "OIL", "COPPER", "DXY", "SPX", "NASDAQ", "EM", "BTC"], kind="bar", period="1m",
            title="The month in markets"),
         _c("year", ["GOLD", "SILVER", "OIL", "COPPER", "DXY", "SPX", "NASDAQ", "EM", "BTC"], kind="bar", period="1y",
            title="The year in markets"),
         _c("fear", ["VIX", "MOVE"], period="1y", title="Fear gauges: stocks and bonds"),
         _c("together", ["GOLD", "SILVER", "OIL", "COPPER", "DXY", "US10Y", "SPX", "BTC"], kind="heatmap",
            title="How they move together", wide=True),
     ]},
    {"slug": "metals", "title": "Gold and metals",
     "kpis": ["GOLD", "SILVER", "PLATINUM", "PALLADIUM", "COPPER", "GOLDMINERS"],
     "charts": [
         _c("gs", ["GOLD", "SILVER"], "rebased", title="Gold and silver"),
         _c("ratio", ["GOLD", "SILVER"], "ratio", period="5y", title="Gold to silver ratio"),
         _c("real", ["GOLD", "DFII10"], "corr", period="3y", title="Is gold still trading on real yields?"),
         _c("stretch", ["GOLD"], "zscore", title="How stretched is gold?"),
         _c("usd", ["DXY", "GOLD"], kind="scatter", title="Gold against the dollar, day by day"),
         _c("miners", ["GOLD", "GOLDMINERS", "SILVERMINERS"], "rebased", title="Miners against the metal"),
         _c("pgm", ["PLATINUM", "PALLADIUM"], "rebased", title="Platinum and palladium"),
     ]},
    {"slug": "energy", "title": "Energy and commodities",
     "kpis": ["OIL", "NATGAS", "COPPER", "WHEAT", "URANIUM"],
     "charts": [
         _c("crude", ["OIL", "DCOILBRENTEU"], title="Crude oil: WTI and Brent"),
         _c("gas", ["NATGAS"], title="US natural gas"),
         _c("cugold", ["COPPER", "GOLD"], "ratio", period="3y", title="Copper to gold: the growth signal"),
         _c("perf", ["OIL", "NATGAS", "COPPER", "WHEAT", "URANIUM", "PLATINUM", "ENERGY_EQ"], kind="bar", period="3m",
            title="Three months in commodities"),
         _c("wheat", ["WHEAT"], period="3y", title="Wheat"),
         _c("oileq", ["OIL", "ENERGY_EQ"], "rebased", title="Oil against energy shares"),
     ]},
    {"slug": "dollar", "title": "The dollar and currencies",
     "kpis": ["DXY", "EURUSD", "USDJPY", "USDINR", "AUDUSD", "USDCNY"],
     "charts": [
         _c("dxy", ["DXY"], title="The dollar index"),
         _c("broad", ["DTWEXBGS"], period="5y", title="The broad dollar, five years"),
         _c("perf", ["EURUSD", "GBPUSD", "AUDUSD", "USDJPY", "USDINR", "USDCNY", "USDMXN", "USDCHF"], kind="bar",
            period="3m", title="Three months in currencies"),
         _c("yen", ["USDJPY", "US10Y"], title="The yen and US yields"),
         _c("rupee", ["USDINR"], period="3y", title="Rupees per dollar"),
         _c("aud", ["AUDUSD", "COPPER"], "corr", period="3y", title="Is the Aussie still a copper trade?"),
     ]},
    {"slug": "rates", "title": "Rates and the Fed",
     "kpis": ["US2Y", "US10Y", "US30Y", "DFII10", "T10Y2Y", "DFF"],
     "charts": [
         _c("yields", ["US2Y", "US10Y", "US30Y"], title="US Treasury yields"),
         _c("curve", ["T10Y2Y", "T10Y3M"], period="5y", title="The yield curve"),
         _c("fed", ["DFF", "US2Y"], period="3y", title="Fed funds and what the market expects"),
         _c("real", ["DFII10"], period="3y", title="The 10-year real yield"),
         _c("tp", ["THREEFYTP10"], period="5y", title="The 10-year term premium"),
         _c("be", ["T5YIE", "T10YIE"], period="3y", title="Inflation the bond market expects"),
         _c("move", ["MOVE"], title="Bond market volatility"),
     ]},
    {"slug": "economy", "title": "Inflation and growth",
     "kpis": [],
     "charts": [
         _c("cpi", ["CPIAUCSL", "PCEPILFE"], "yoy", period="10y", title="US inflation: CPI and core PCE"),
         _c("jobs", ["UNRATE"], period="10y", title="US unemployment rate"),
         _c("claims", ["ICSA"], period="3y", title="Weekly jobless claims"),
         _c("ip", ["INDPRO"], "yoy", period="10y", title="Industrial production, year on year"),
         _c("m2", ["M2SL"], "yoy", period="10y", title="Money supply growth"),
         _c("homes", ["CSUSHPINSA"], "yoy", period="10y", title="House prices, year on year"),
         _c("mortgage", ["MORTGAGE30US"], period="5y", title="30-year mortgage rate"),
     ]},
    {"slug": "credit", "title": "Credit and stress",
     "kpis": ["VIX", "MOVE", "HYG", "IG"],
     "charts": [
         _c("spreads", ["BAMLH0A0HYM2", "BAMLC0A0CM"], period="5y", title="Corporate credit spreads"),
         _c("nfci", ["NFCI"], period="5y", title="Financial conditions"),
         _c("vix", ["VIX"], title="Equity volatility"),
         _c("hyg", ["HYG", "SPX"], "rebased", title="Junk bonds against stocks"),
         _c("em", ["BAMLEMCBPIOAS"], period="3y", title="Emerging-market corporate spread"),
         _c("epu", ["USEPUINDXD"], period="3y", title="US policy uncertainty"),
     ]},
    {"slug": "stocks", "title": "Stocks and crypto",
     "kpis": ["SPX", "NASDAQ", "RUSSELL", "BTC", "ETH"],
     "charts": [
         _c("us", ["SPX", "NASDAQ", "RUSSELL"], "rebased", title="US stocks: large, tech and small"),
         _c("sectors", ["TECH", "FINANCIALS", "ENERGY_EQ", "UTILITIES", "DEFENSE", "HOMEBUILDERS", "REIT"], kind="bar",
            period="3m", title="Three months in US sectors"),
         _c("world", ["SPX", "EUROPE", "JAPAN", "INDIA", "CHINA", "EM"], kind="bar", title="A year in world stocks"),
         _c("stretch", ["SPX"], "zscore", title="How stretched is the S&P 500?"),
         _c("crypto", ["BTC", "ETH"], "rebased", title="Bitcoin and ether"),
         _c("btcndq", ["BTC", "NASDAQ"], "corr", period="3y", title="Does bitcoin trade like tech?"),
     ]},
    {"slug": "world", "title": "World",
     "kpis": ["INDIA", "JAPAN", "EUROPE", "CHINA", "USDINR", "AUDUSD"],
     "charts": [
         _c("yields", ["US10Y", "IRLTLT01DEM156N", "IRLTLT01JPM156N", "IRLTLT01AUM156N"], period="5y",
            title="Ten-year yields: US, Germany, Japan, Australia"),
         _c("india", ["INDIA", "USDINR"], period="3y", title="India: stocks and the rupee"),
         _c("japan", ["JAPAN", "USDJPY"], period="3y", title="Japan: stocks and the yen"),
         _c("china", ["CHINA", "USDCNY"], period="3y", title="China: stocks and the yuan"),
         _c("epu", ["GEPUCURRENT", "EUEPUINDXM", "INDEPUINDXM"], period="10y", title="Policy uncertainty around the world"),
     ]},
]
BY_SLUG = {p["slug"]: p for p in PAGES}


# ───────────────────────────────── numbers ──────────────────────────────────
def kpis(symbols: list[str]) -> list[dict]:
    """Headline cards: last value, day and month change, a 30-session sparkline."""
    out = []
    for sym in symbols:
        s = custom._series(sym, 60)
        if s is None:
            continue
        s = s.dropna()
        # A repeated last close is a day with no market, not a day of no change.
        while len(s) > 2 and s.iloc[-1] == s.iloc[-2]:
            s = s.iloc[:-1]
        if len(s) < 22:
            continue
        rate = custom._is_rate(sym)
        last, prev, month = float(s.iloc[-1]), float(s.iloc[-2]), float(s.iloc[-22])
        ch = (lambda a, b: (a - b) * 100) if rate else (lambda a, b: (a / b - 1) * 100 if b else 0.0)
        out.append({"symbol": sym, "name": custom.label(sym).split(" (")[0], "last": round(last, 4), "rate": rate,
                    "unit": "bp" if rate else "%", "day": round(ch(last, prev), 2),
                    "month": round(ch(last, month), 2),
                    "spark": [round(float(x), 4) for x in s.iloc[-30:]], "asof": str(s.index[-1])[:10]})
    return out


def facts(spec: dict) -> dict:
    """What a chart shows, as numbers the writer may quote."""
    t = spec.get("type")
    out = {"title": spec.get("title"), "subtitle": spec.get("subtitle")}
    if t in ("line", "dual_line"):
        x = spec.get("x") or []
        for s in spec.get("series") or []:
            pts = [(d, v) for d, v in zip(x, s.get("data") or []) if v is not None]
            if not pts:
                continue
            vals = [v for _, v in pts]
            hi, lo = max(pts, key=lambda p: p[1]), min(pts, key=lambda p: p[1])
            out[s["name"]] = {"first": [pts[0][0], round(vals[0], 3)], "last": [pts[-1][0], round(vals[-1], 3)],
                              "high": [hi[0], round(hi[1], 3)], "low": [lo[0], round(lo[1], 3)],
                              "3 months ago": round(vals[-64], 3) if len(vals) > 64 else None}
    elif t == "bar_h":
        out["values"] = dict(zip(spec.get("categories") or [], spec.get("values") or []))
        out["unit"] = spec.get("unit")
    elif t == "heatmap":
        lab, cells = spec.get("xLabels") or [], spec.get("cells") or []
        pairs = sorted({(lab[i], lab[j], v) for i, j, v in cells if i < j and v is not None}, key=lambda p: p[2])
        out["most opposed"] = [f"{a}~{b} {v:+.2f}" for a, b, v in pairs[:3]]
        out["most alike"] = [f"{a}~{b} {v:+.2f}" for a, b, v in pairs[-3:]]
    elif t == "scatter":
        out["correlation"], out["slope"] = spec.get("r"), (spec.get("fit") or [None])[0]
    return out


def relations() -> list[dict]:
    """How markets are moving together now: every correlation chart and
    heatmap on the standing pages, reduced to its numbers. No model; it feeds
    the editor's Connections so a link can rest on a measured co-movement."""
    out = []
    for p in PAGES:
        for c in p["charts"]:
            if c["req"].get("type") != "heatmap" and c["req"].get("transform") != "corr":
                continue
            try:
                spec = custom.build(c["req"], f"rel-{p['slug']}-{c['id']}")
                out.append({"title": spec.get("title") or c["req"].get("title"), "facts": facts(spec)})
                if c["req"].get("type") == "heatmap":       # the last quarter beside the year: what changed
                    recent = custom.build({**c["req"], "period": "3m"}, f"rel-{p['slug']}-{c['id']}-3m")
                    out.append({"title": f"{out[-1]['title']} (last 3 months)", "facts": facts(recent)})
            except Exception as exc:  # noqa: BLE001 - one missing series never blocks the rest
                log.info("relations: %s skipped: %s", c["id"], exc)
    return out


def page(slug: str) -> dict | None:
    """A page with every chart built. A chart that cannot be drawn says why."""
    p = BY_SLUG.get(slug)
    if not p:
        return None
    charts = []
    for c in p["charts"]:
        try:
            spec = custom.build(c["req"], key=f"{slug}-{c['id']}")
            charts.append({"id": c["id"], "wide": c["wide"] or spec["type"] == "heatmap", "spec": spec})
        except custom.BadRequest as bad:
            charts.append({"id": c["id"], "wide": c["wide"], "error": str(bad), "title": c["req"]["title"]})
        except Exception as exc:  # noqa: BLE001 - one broken chart must not sink a page
            log.warning("page %s chart %s failed: %s", slug, c["id"], exc)
            charts.append({"id": c["id"], "wide": c["wide"], "error": "This chart could not be drawn.",
                           "title": c["req"]["title"]})
    return {"slug": slug, "title": p["title"], "kpis": kpis(p["kpis"]), "charts": charts}


# ─────────────────────────────────── the read ───────────────────────────────
_SCHEMA = {
    "type": "object",
    "properties": {
        "overview": {"type": "string"},
        "charts": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "read": {"type": "string"}}, "required": ["id", "read"]}},
    },
    "required": ["overview", "charts"],
}


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def cached(slug: str) -> dict | None:
    row = db.one("SELECT as_of, body, created_at FROM data_notes WHERE slug=%s ORDER BY as_of DESC LIMIT 1", (slug,))
    if not row:
        return None
    body = row["body"] if isinstance(row["body"], dict) else json.loads(row["body"])
    return {**body, "as_of": str(row["as_of"]), "fresh": str(row["as_of"]) == _today(),
            "written": row["created_at"].strftime("%d %b %H:%M UTC")}


def write(slug: str, built: dict | None = None) -> dict | None:
    """Write today's read of a page from its numbers, and keep it."""
    from brain import router
    from paper.desks import VOICE

    built = built or page(slug)
    if not built:
        return None
    numbers = {"headline numbers": [{k: c[k] for k in ("name", "last", "day", "month", "unit", "asof")}
                                    for c in built["kpis"]],
               "charts": [{"id": c["id"], **facts(c["spec"])} for c in built["charts"] if c.get("spec")]}
    if not numbers["charts"]:
        return None
    user = (f"Page: {built['title']}. Today is {datetime.now(timezone.utc):%A %d %B %Y}.\n\n"
            "Write the read for this page of charts.\n"
            "- overview: two or three short paragraphs (separate them with a blank line) on what these "
            "numbers say together today: the state of things, what changed lately, and why it matters for "
            "businesses and markets.\n"
            "- charts: for every chart id, two or three sentences: what the chart shows now and what it means. "
            "Lead with the point, not a description of the axes.\n"
            "Use only numbers given below, rounded sensibly, with their dates. Do not invent causes you cannot "
            "support; say what a move is consistent with. No advice to buy or sell, and never call anything "
            "cheap, expensive, undervalued or overvalued: a z-score is only distance from the past year's "
            "average. A positive correlation means two series move the same way, a negative one opposite "
            "ways; say which, and whether that is the usual relationship.\n\n"
            f"# Numbers\n{json.dumps(numbers, default=str)[:14000]}")
    payload, model = router.complete_json(
        "desk", system=VOICE + "\nYou are writing the notes under a page of market charts.",
        user=user, schema=_SCHEMA, purpose=f"data.page.{slug}", max_tokens=3500)
    reads = {str(c.get("id")): " ".join(str(c.get("read") or "").split())
             for c in payload.get("charts") or [] if isinstance(c, dict)}
    body = {"overview": str(payload.get("overview") or "").strip(),
            "charts": {k: v for k, v in reads.items() if v and k in {c["id"] for c in built["charts"]}},
            "model": model}
    db.execute("""INSERT INTO data_notes (slug, as_of, body) VALUES (%s, %s, %s)
                  ON CONFLICT (slug, as_of) DO UPDATE SET body=EXCLUDED.body, created_at=now()""",
               (slug, _today(), json.dumps(body)))
    return cached(slug)


def refresh_all() -> dict:
    """Write today's read of every page that lacks one. Run after the paper."""
    done = {}
    for p in PAGES:
        c = cached(p["slug"])
        if c and c["fresh"]:
            done[p["slug"]] = "fresh"
            continue
        try:
            done[p["slug"]] = "written" if write(p["slug"]) else "no data"
        except Exception as exc:  # noqa: BLE001
            log.warning("page %s read failed: %s", p["slug"], exc)
            done[p["slug"]] = f"failed: {exc}"
    return done
