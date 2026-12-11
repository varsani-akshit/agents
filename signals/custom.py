"""Charts the reader builds: any series, transformed, as the chart he asks for.

A request is plain data, so a dashboard is just a saved list of them:

    {"series": ["GOLD", "DFII10"], "transform": "rebased", "type": "line",
     "period": "1y", "title": "optional"}

Series are Alfred's instruments, FRED series, or any Yahoo ticker (fetched
once, on demand). Transforms:

    level        the series as measured
    rebased      % change from the window start, so unlike levels can share an axis
    yoy          change over the past year (% for prices, points for rates)
    ratio        the first series divided by the second
    corr         rolling 60-session correlation of daily changes, two series
    zscore       distance from the past year's mean, in standard deviations
    performance  % change over the window, one bar per series

Types: line, bar (performance), scatter (daily changes of two series against
each other, with the fitted line), heatmap (the correlation matrix of three or
more). Every number in the result comes from code.
"""
from __future__ import annotations

import logging
import math

import numpy as np
import pandas as pd

import db

log = logging.getLogger("mia.custom")

TRANSFORMS = ("level", "rebased", "yoy", "ratio", "corr", "zscore", "performance")
TYPES = ("line", "bar", "scatter", "heatmap")
PERIODS = {"1m": 21, "3m": 63, "6m": 126, "1y": 252, "3y": 756, "5y": 1260, "10y": 2520}
MAX_SERIES = 8
PALETTE = ["#2563EB", "#F2652A", "#0D9488", "#7C3AED", "#D97706", "#DB2777", "#0F172A", "#65A30D"]
CORR_WINDOW = 60

# FRED series Alfred collects, named for people. (label, group, unit)
FRED = {
    "DGS1MO": ("US 1-month Treasury", "US rates", "%"), "DGS3MO": ("US 3-month Treasury", "US rates", "%"),
    "DGS1": ("US 1-year Treasury", "US rates", "%"), "DGS2": ("US 2-year Treasury", "US rates", "%"),
    "DGS10": ("US 10-year Treasury", "US rates", "%"), "DGS20": ("US 20-year Treasury", "US rates", "%"),
    "DGS30": ("US 30-year Treasury", "US rates", "%"), "DFII5": ("US 5-year real yield", "US rates", "%"),
    "DFII10": ("US 10-year real yield", "US rates", "%"), "T10Y2Y": ("10y minus 2y spread", "US rates", "%"),
    "T10Y3M": ("10y minus 3m spread", "US rates", "%"), "THREEFYTP10": ("10-year term premium", "US rates", "%"),
    "THREEFYTP5": ("5-year term premium", "US rates", "%"), "MORTGAGE30US": ("30-year mortgage rate", "US rates", "%"),
    "DFF": ("Fed funds rate", "Central banks", "%"), "FEDFUNDS": ("Fed funds (monthly)", "Central banks", "%"),
    "IORB": ("Interest on reserves", "Central banks", "%"), "SOFR": ("SOFR", "Central banks", "%"),
    "ECBDFR": ("ECB deposit rate", "Central banks", "%"), "WALCL": ("Fed balance sheet", "Central banks", "$m"),
    "WRESBAL": ("Bank reserves at the Fed", "Central banks", "$bn"), "RRPONTSYD": ("Fed reverse repo", "Central banks", "$bn"),
    "WTREGEN": ("Treasury General Account", "Central banks", "$m"),
    "T5YIE": ("5-year breakeven inflation", "Inflation", "%"), "T10YIE": ("10-year breakeven inflation", "Inflation", "%"),
    "T5YIFR": ("5y5y forward inflation", "Inflation", "%"), "CPIAUCSL": ("US CPI", "Inflation", "index"),
    "PCEPILFE": ("US core PCE prices", "Inflation", "index"),
    "UNRATE": ("US unemployment rate", "US economy", "%"), "ICSA": ("US jobless claims", "US economy", "claims"),
    "INDPRO": ("US industrial production", "US economy", "index"), "M2SL": ("US M2 money supply", "US economy", "$bn"),
    "WM2NS": ("US M2 (weekly)", "US economy", "$bn"), "CSUSHPINSA": ("US house prices (Case-Shiller)", "US economy", "index"),
    "GFDEBTN": ("US federal debt", "US economy", "$m"), "RRVRUSQ156N": ("US rental vacancy rate", "US economy", "%"),
    "NFCI": ("Financial conditions (Chicago Fed)", "Credit and stress", "index"),
    "BAMLC0A0CM": ("US investment-grade spread", "Credit and stress", "%"),
    "BAMLH0A0HYM2": ("US high-yield spread", "Credit and stress", "%"),
    "BAMLEMCBPIOAS": ("EM corporate spread", "Credit and stress", "%"), "VIXCLS": ("VIX (FRED)", "Credit and stress", "index"),
    "DCOILBRENTEU": ("Brent crude", "Commodities", "$"), "DCOILWTICO": ("WTI crude", "Commodities", "$"),
    "DEXCHUS": ("Yuan per dollar", "Currencies", ""), "DEXINUS": ("Rupees per dollar", "Currencies", ""),
    "DEXJPUS": ("Yen per dollar", "Currencies", ""), "DEXUSAL": ("Dollars per Australian dollar", "Currencies", ""),
    "DTWEXBGS": ("Broad dollar index", "Currencies", "index"),
    "IRLTLT01AUM156N": ("Australia 10-year yield", "World rates", "%"),
    "IRLTLT01DEM156N": ("Germany 10-year yield", "World rates", "%"),
    "IRLTLT01JPM156N": ("Japan 10-year yield", "World rates", "%"),
    "USEPUINDXD": ("US policy uncertainty", "Uncertainty", "index"), "EPUTRADE": ("Trade policy uncertainty", "Uncertainty", "index"),
    "GEPUCURRENT": ("Global policy uncertainty", "Uncertainty", "index"),
    "EUEPUINDXM": ("Europe policy uncertainty", "Uncertainty", "index"),
    "UKEPUINDXM": ("UK policy uncertainty", "Uncertainty", "index"),
    "INDEPUINDXM": ("India policy uncertainty", "Uncertainty", "index"),
    "WLEMUINDXD": ("Equity market uncertainty", "Uncertainty", "index"),
}
_CLASS = {"metal": "Metals", "energy": "Commodities", "commodity": "Commodities", "fx": "Currencies",
          "rate": "US rates", "crypto": "Crypto", "equity": "Equities", "sector": "Equities",
          "credit": "Credit and stress", "volatility": "Credit and stress", "real_estate": "Equities"}


class BadRequest(ValueError):
    """The request cannot be charted; the message says why, for the reader."""


def catalogue() -> list[dict]:
    """Everything a chart may name, grouped for the picker."""
    out = [{"id": r["symbol"], "label": r["name"], "group": _CLASS.get(r["asset_class"], "Markets"),
            "rate": r["is_rate"]}
           for r in db.query("SELECT symbol, name, asset_class, is_rate FROM instruments ORDER BY asset_class, symbol")]
    have = {r["series_id"] for r in db.query("SELECT DISTINCT series_id FROM fred_series")}
    out += [{"id": k, "label": v[0], "group": v[1], "rate": v[2] == "%"} for k, v in FRED.items() if k in have]
    return out


def _is_rate(sid: str) -> bool:
    if sid in FRED:
        return FRED[sid][2] == "%"
    row = db.one("SELECT is_rate FROM instruments WHERE symbol=%s", (sid,))
    return bool(row and row["is_rate"])


def label(sid: str) -> str:
    if sid in FRED:
        return FRED[sid][0]
    row = db.one("SELECT name FROM instruments WHERE symbol=%s", (sid,))
    return (row and row["name"]) or sid


def _series(sid: str, days: int) -> pd.Series | None:
    if sid in FRED:
        rows = db.query("""SELECT ts, value FROM fred_series WHERE series_id=%s
                           AND ts > now() - make_interval(days => %s) ORDER BY ts""", (sid, int(days * 1.5) + 400))
        if not rows:
            return None
        return pd.Series([float(r["value"]) for r in rows], index=pd.to_datetime([r["ts"] for r in rows]), name=sid)
    from signals import storycharts

    s = storycharts.series(sid, days)
    return None if s is None else s.rename(sid)


def _changes(s: pd.Series, rate: bool) -> pd.Series:
    return s.diff() if rate else s.pct_change()


def _year_ago(s: pd.Series) -> pd.Series:
    """Each date's value a calendar year earlier, for daily and monthly series alike."""
    prior = s.dropna()
    return pd.Series(prior.reindex(s.index - pd.Timedelta(days=365), method="ffill").values, index=s.index)


def _clean(v) -> float | None:
    return None if v is None or (isinstance(v, float) and not math.isfinite(v)) else round(float(v), 4)


def normalise(req: dict) -> dict:
    """The request as it will be built: defaults filled, nonsense refused."""
    series = [str(s).strip().upper() for s in (req.get("series") or []) if str(s).strip()]
    series = list(dict.fromkeys(series))[:MAX_SERIES]
    if not series:
        raise BadRequest("Pick at least one series.")
    transform = req.get("transform") if req.get("transform") in TRANSFORMS else "level"
    kind = req.get("type") if req.get("type") in TYPES else "line"
    if kind == "bar":
        transform = "performance"
    if transform == "performance":
        kind = "bar"
    if transform in ("ratio", "corr") and len(series) != 2:
        raise BadRequest(f"{'A ratio' if transform == 'ratio' else 'A correlation'} needs exactly two series.")
    if kind == "scatter" and len(series) != 2:
        raise BadRequest("A scatter needs exactly two series.")
    if kind == "heatmap" and len(series) < 3:
        raise BadRequest("A correlation heatmap needs three series or more.")
    period = req.get("period") if req.get("period") in PERIODS else "1y"
    return {"series": series, "transform": transform, "type": kind, "period": period,
            "title": " ".join(str(req.get("title") or "").split())[:90]}


def build(req: dict, key: str = "custom") -> dict:
    """A chart spec for the renderer. Raises BadRequest with a reason."""
    r = normalise(req)
    days = PERIODS[r["period"]]
    extra = 260 if r["transform"] in ("yoy", "zscore") else (CORR_WINDOW + 5 if r["transform"] == "corr" else 5)
    got = {}
    for sid in r["series"]:
        s = _series(sid, days + extra)
        if s is not None and len(s.dropna()) >= 5:
            got[sid] = s.dropna()
    missing = [s for s in r["series"] if s not in got]
    if not got or (r["transform"] in ("ratio", "corr") or r["type"] in ("scatter",)) and missing:
        raise BadRequest(f"No data for {', '.join(missing or r['series'])}.")
    frame = pd.DataFrame(got).sort_index().ffill()
    start = frame.index.max() - pd.Timedelta(days=int(days * 365 / 252))   # the window, in calendar time
    rates = {s: _is_rate(s) for s in frame.columns}
    names = {s: label(s) for s in frame.columns}
    window = f"{r['period']}"
    note = f" · no data for {', '.join(missing)}" if missing else ""

    if r["type"] == "heatmap":
        ch = pd.DataFrame({s: _changes(frame[s], rates[s]) for s in frame.columns}).loc[start:]
        c = ch.corr()
        cols = list(c.columns)
        cells = [[i, j, _clean(c.iloc[j, i])] for i in range(len(cols)) for j in range(len(cols))]
        return {"key": key, "type": "heatmap", "title": r["title"] or "How they move together",
                "subtitle": f"Correlation of daily changes over {window}{note}",
                "xLabels": cols, "yLabels": cols, "cells": cells, "min": -1, "max": 1, "unit": ""}

    if r["type"] == "scatter":
        a, b = list(frame.columns)
        ch = pd.DataFrame({a: _changes(frame[a], rates[a]), b: _changes(frame[b], rates[b])}).loc[start:].dropna()
        if len(ch) < 10:
            raise BadRequest("Too few overlapping days for a scatter.")
        scale = {s: (100.0 if rates[s] else 100.0) for s in (a, b)}   # bp for rates, % for prices
        xs, ys = ch[a] * scale[a], ch[b] * scale[b]
        slope, intercept = np.polyfit(xs, ys, 1)
        rho = float(np.corrcoef(xs, ys)[0, 1])
        return {"key": key, "type": "scatter", "title": r["title"] or f"{names[b]} against {names[a]}",
                "subtitle": f"Daily changes over {window} · correlation {rho:+.2f} · slope {slope:.2f}{note}",
                "points": [[_clean(x), _clean(y)] for x, y in zip(xs, ys)],
                "xName": f"{a} ({'bp' if rates[a] else '%'})", "yName": f"{b} ({'bp' if rates[b] else '%'})",
                "fit": [_clean(slope), _clean(intercept)], "r": _clean(rho)}

    if r["transform"] == "performance":
        rows = []
        for s in frame.columns:
            v = frame[s].loc[start:].dropna()
            if len(v) < 2:
                continue
            ch = (v.iloc[-1] - v.iloc[0]) * 100 if rates[s] else (v.iloc[-1] / v.iloc[0] - 1) * 100
            rows.append((s, ch))
        rows.sort(key=lambda t: t[1])
        unit = "bp" if all(rates[s] for s, _ in rows) else "%"
        return {"key": key, "type": "bar_h", "title": r["title"] or f"Performance over {window}",
                "subtitle": ("Change in basis points" if unit == "bp" else "% change (rates in bp)") + f" over {window}{note}",
                "categories": [s for s, _ in rows], "values": [round(v, 2) for _, v in rows],
                "notes": [names[s] for s, _ in rows], "unit": unit if unit == "bp" else "%", "signColour": True}

    t = r["transform"]
    if t == "level":
        out, unit, sub = frame, ("%" if all(rates.values()) else ""), "Level"
    elif t == "rebased":
        w = frame.loc[start:]
        out = pd.DataFrame({s: (w[s] - w[s].dropna().iloc[0]) * 100 if rates[s] else (w[s] / w[s].dropna().iloc[0] - 1) * 100
                            for s in w.columns})
        unit, sub = "%", "Change from the window start (% for prices, bp for rates)"
    elif t == "yoy":
        year_ago = {s: _year_ago(frame[s]) for s in frame.columns}
        out = pd.DataFrame({s: (frame[s] - year_ago[s]) if rates[s] else (frame[s] / year_ago[s] - 1) * 100
                            for s in frame.columns})
        unit, sub = "", "Change over the past year (% for prices, points for rates)"
    elif t == "ratio":
        a, b = list(frame.columns)
        out = pd.DataFrame({f"{a}/{b}": frame[a] / frame[b]})
        unit, sub = "", f"{names[a]} divided by {names[b]}"
    elif t == "corr":
        a, b = list(frame.columns)
        out = pd.DataFrame({f"{a}~{b}": _changes(frame[a], rates[a]).rolling(CORR_WINDOW).corr(_changes(frame[b], rates[b]))})
        unit, sub = "", f"Rolling {CORR_WINDOW}-session correlation of daily changes"
    else:   # zscore
        out = pd.DataFrame({s: (frame[s] - frame[s].rolling("365D", min_periods=10).mean())
                               / frame[s].rolling("365D", min_periods=10).std() for s in frame.columns})
        unit, sub = "σ", "Distance from the past year's mean, in standard deviations"
    out = out.loc[start:].dropna(how="all")
    if out.empty:
        raise BadRequest("Not enough history for that transform and period.")
    cols = list(out.columns)
    auto = {"ratio": lambda: f"{cols[0].replace('/', ' to ')} ratio",
            "corr": lambda: f"How {' and '.join(r['series'])} move together"}.get(t, lambda: " vs ".join(names.get(c, c) for c in cols))
    spec = {"key": key, "type": "line", "title": r["title"] or auto()[:90],
            "subtitle": f"{sub} · {window}{note}",
            "x": [d.strftime("%Y-%m-%d") for d in out.index],
            "series": [{"name": c, "data": [_clean(v) for v in out[c]], "color": PALETTE[i % len(PALETTE)]}
                       for i, c in enumerate(cols)],
            "yLabel": unit, "markZero": t in ("rebased", "yoy", "corr", "zscore")}
    # Two levels of very different size get an axis each rather than a flat line.
    if t == "level" and len(cols) == 2:
        m = [abs(out[c].dropna().median()) or 1 for c in cols]
        if max(m) / min(m) > 5 and rates[cols[0]] == rates[cols[1]] or rates[cols[0]] != rates[cols[1]]:
            spec["type"] = "dual_line"
            spec["series"][1]["axis"] = 1
            spec["yLabel"], spec["y2Label"] = cols[0], cols[1]
    return spec


# ─────────────────────────────────── dashboards ─────────────────────────────
DEFAULT = {"name": "Commodities and the dollar", "layout": [
    {"req": {"series": ["GOLD", "SILVER"], "transform": "rebased", "type": "line", "period": "1y", "title": "Gold and silver"}},
    {"req": {"series": ["OIL", "COPPER"], "transform": "rebased", "type": "line", "period": "1y", "title": "Oil and copper"}},
    {"req": {"series": ["DXY"], "transform": "level", "type": "line", "period": "1y", "title": "The dollar index"}},
    {"req": {"series": ["US10Y", "US2Y"], "transform": "level", "type": "line", "period": "1y", "title": "US 10-year and 2-year yields"}},
    {"req": {"series": ["GOLD", "DFII10"], "transform": "corr", "type": "line", "period": "3y",
             "title": "Is gold still trading on real yields?"}},
    {"req": {"series": ["GOLD", "SILVER", "OIL", "COPPER", "DXY", "US10Y", "SPX", "BTC"], "transform": "level",
             "type": "heatmap", "period": "1y", "title": "How they move together"}, "wide": True},
]}


def dashboards(owner: str) -> list[dict]:
    rows = db.query("SELECT id, name, layout, updated_at FROM dashboards WHERE owner=%s ORDER BY created_at", (owner,))
    if not rows:
        import json

        db.execute("INSERT INTO dashboards (owner, name, layout) VALUES (%s,%s,%s)",
                   (owner, DEFAULT["name"], json.dumps(DEFAULT["layout"])))
        rows = db.query("SELECT id, name, layout, updated_at FROM dashboards WHERE owner=%s ORDER BY created_at", (owner,))
    return rows


def clean_layout(layout) -> list[dict]:
    """Only what a card can hold, so a dashboard is never stored half-broken."""
    out = []
    for item in (layout if isinstance(layout, list) else [])[:40]:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("template"), str):
            out.append({"template": item["template"][:60], "wide": bool(item.get("wide"))})
            continue
        try:
            out.append({"req": normalise(item.get("req") or {}), "wide": bool(item.get("wide"))})
        except BadRequest:
            continue
    return out
