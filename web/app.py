"""Alfred dashboard — the reading surface for briefs, alerts, and Q&A.

Chat apps mangle tables and force charts into separate messages, so the
comprehensive brief needs a page. This serves rendered digests with their charts
drawn live in the browser, the world-model history, fired alerts, and an ask box,
so the whole two-way loop lives in one place.

Reads Postgres directly — no API layer between, because there is exactly one
consumer.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import markdown as md
from markupsafe import Markup
from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

import config
import db
from signals import chartdata
from web import auth

BASE = Path(__file__).resolve().parent
log = logging.getLogger("mia.web")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Optionally run the scheduler in-process, so one service does both jobs.

    Off by default: on a host that runs two services, or locally where launchd
    owns the scheduler, starting a second copy here would double every tick and
    write duplicate briefs.
    """
    from brain import observe

    observe.init("web")
    sched = None
    if os.getenv("MIA_EMBEDDED_SCHEDULER", "").lower() in ("1", "true", "yes"):
        from scheduler import build_background_scheduler

        sched = build_background_scheduler()
        sched.start()
        log.info("embedded scheduler started: %s",
                 ", ".join(j.id for j in sched.get_jobs()))
    try:
        yield
    finally:
        if sched:
            sched.shutdown(wait=False)


app = FastAPI(title="Alfred", docs_url=None, redoc_url=None, lifespan=lifespan)
templates = Jinja2Templates(directory=str(BASE / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

_MD = md.Markdown(extensions=["tables", "fenced_code", "attr_list", "sane_lists"])

_LIST_ITEM = re.compile(r"^(\s+)([-*+]|\d+[.)])\s")
# The model writes figures as image references; they become live chart mounts.
_CHART_REF = re.compile(r"!\[([^\]]*)\]\((?:\./)?charts/([A-Za-z0-9_\-]+)\.png\)")


# ──────────────────────────────── rendering ─────────────────────────────────
def normalise_list_indent(text: str) -> str:
    """Round sub-list indentation up to a multiple of four spaces.

    Python-Markdown needs four spaces to nest a list under an ordered item, and
    the model writes three (aligning under "1. "). With `sane_lists` the nested
    bullets then render as literal "- " inside the parent paragraph; without it
    they are silently promoted into the numbered list, which is worse — the
    sub-points become top-level findings and the structure of the argument is
    quietly rewritten.

    Fenced code blocks are left untouched, since indentation is content there.
    """
    out, in_fence = [], False
    for line in (text or "").split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out.append(line)
            continue
        m = None if in_fence else _LIST_ITEM.match(line)
        if m:
            depth = -(-len(m.group(1)) // 4)  # ceil to the next multiple of 4
            line = " " * (4 * depth) + line.lstrip()
        out.append(line)
    return "\n".join(out)


def mount_charts(text: str, pack: dict) -> tuple[str, list[str]]:
    """Swap chart image references for mount points the browser draws into.

    Titles come from the pack rather than the model's alt text, so a figure is
    always labelled with what it actually plots. A reference to a chart that was
    not rendered this cycle is dropped rather than left as a broken image.
    """
    used: list[str] = []

    def sub(m: re.Match) -> str:
        key = m.group(2)
        spec = pack.get(key)
        if not spec:
            return ""
        used.append(key)
        title = html.escape(spec.get("title") or m.group(1) or key)
        subtitle = html.escape(spec.get("subtitle") or "")
        return (
            f'<figure class="chart" data-chart="{html.escape(key)}">'
            f'<figcaption class="chart-head"><div class="t">{title}</div>'
            + (f'<div class="s">{subtitle}</div>' if subtitle else "")
            + '</figcaption><div class="chart-canvas"></div></figure>'
        )

    return _CHART_REF.sub(sub, text or ""), used


def wrap_tables(html_text: str) -> str:
    """Let wide tables scroll inside their own box instead of the page."""
    return html_text.replace("<table>", '<div class="tablewrap"><table>').replace(
        "</table>", "</table></div>")


_DEV_TITLE = re.compile(r"<p><strong>((?:(?!</?strong>).)+)</strong></p>")


def render_markdown(text: str, pack: dict | None = None) -> str:
    text, _ = mount_charts(text or "", pack or {})
    _MD.reset()
    html_text = wrap_tables(_MD.convert(normalise_list_indent(text)))
    # A bold line alone in its own paragraph is a development title — the
    # brief format's convention. Tagged here, deterministically, so CSS can
    # promote it without also catching paragraphs that merely open bold.
    return _DEV_TITLE.sub(r'<p class="devtitle"><strong>\1</strong></p>', html_text)


# ──────────────────────────────── formatting ────────────────────────────────
def _day_of(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _ago(dt: datetime) -> str:
    delta = datetime.now(timezone.utc) - dt.astimezone(timezone.utc)
    mins = int(delta.total_seconds() // 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins}m ago"
    if mins < 1440:
        return f"{mins // 60}h ago"
    return f"{mins // 1440}d ago"


# Server-side formats map to the Intl options local.js re-renders them with.
_TZ_FORMATS = {
    "%d %b %Y, %H:%M": "datetime",
    "%d %B %Y · %H:%M": "datetime",
    "%d %B %Y %H:%M": "datetime",
    "%d %b · %H:%M": "daytime",
    "%d %B %Y": "date",
    "%d %b %Y": "date",
    "%d %b": "dayshort",
    "%H:%M": "time",
}


def _utc(dt: datetime, fmt: str = "%d %b %Y, %H:%M") -> str:
    """Render a timestamp the reader's browser will convert to their own clock.

    Everything Alfred stores and reasons in is UTC, and it must stay that way —
    a brief covering "the last 12 hours" is meaningless if the boundary moves
    with whoever is reading. But a reader should not have to do the arithmetic:
    the markup carries the machine-readable instant plus a UTC fallback, and
    local.js rewrites the text to their timezone on load. Without JavaScript
    the UTC string still shows, correctly labelled.
    """
    utc = dt.astimezone(timezone.utc)
    kind = _TZ_FORMATS.get(fmt, "datetime")
    return Markup(
        f'<time datetime="{utc.isoformat()}" data-fmt="{kind}">'
        f'{utc.strftime(fmt)}</time>'
    )


def asset(path: str) -> str:
    """Static URL stamped with the file's modification time.

    Without this the browser keeps serving the JavaScript and CSS it cached
    before a change — locally that wastes debugging time chasing behaviour that
    is already fixed, and on a deploy it ships new HTML against old scripts,
    which is worse because the two disagree. The stamp changes only when the
    file does, so caching stays aggressive and correctness is not negotiable.
    """
    file = BASE / "static" / path.lstrip("/")
    try:
        return f"/static/{path.lstrip('/')}?v={int(file.stat().st_mtime)}"
    except OSError:
        return f"/static/{path.lstrip('/')}"


templates.env.globals["asset"] = asset

# The Alfred mark: an "A" whose crossbar is a rising price line that breaks
# out through the right leg and ends in a signal dot — the butler who reads
# the market for you. Drawn in currentColor so it takes the brand green.
LOGO_PATHS = (
    '<path d="M4.5 20.5 12 3.5l7.5 17" fill="none" stroke="currentColor" stroke-width="2.3" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    '<path d="M7.4 14.9l2.9-2.6 2.2 1.9 4.6-4.9" fill="none" stroke="currentColor" '
    'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
    '<circle cx="18.6" cy="8.6" r="1.75" fill="currentColor"/>'
)


def logo(size: int = 20, cls: str = "mark") -> Markup:
    return Markup(f'<svg class="{cls}" viewBox="0 0 24 24" width="{size}" height="{size}" '
                  f'role="img" aria-label="Alfred">{LOGO_PATHS}</svg>')


# Favicon: the mark in green on a near-black rounded tile.
FAVICON = ("data:image/svg+xml," + (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'>"
    "<rect width='24' height='24' rx='5.5' fill='%230B0D0C'/>"
    "<g transform='translate(1.6 1.4) scale(.86)' color='%2322C55E'>"
    + LOGO_PATHS.replace('"', "'") + "</g></svg>"))
templates.env.globals["logo"] = logo
templates.env.globals["FAVICON"] = FAVICON


templates.env.filters["ago"] = _ago
templates.env.filters["utc"] = _utc


# ──────────────────────────────── data access ───────────────────────────────
def latest_digest() -> dict | None:
    return db.one(
        "SELECT id, title, body, meta, created_at FROM analyses "
        "WHERE kind='digest' ORDER BY created_at DESC LIMIT 1"
    )


def digest_list(limit: int = 60) -> list[dict]:
    return db.query(
        """SELECT id, title, created_at, meta->>'regime' AS regime,
                  meta->>'model' AS model, meta->>'usd' AS usd
           FROM analyses WHERE kind='digest'
           ORDER BY created_at DESC LIMIT %s""",
        (limit,),
    )


def system_summary() -> dict:
    from brain import client

    counts = db.one(
        """SELECT (SELECT count(*) FROM documents) AS docs,
                  (SELECT count(*) FROM documents
                    WHERE fetched_at > now() - interval '24 hours') AS docs_24h,
                  (SELECT count(*) FROM analyses WHERE kind='digest') AS digests,
                  (SELECT count(*) FROM trigger_events
                    WHERE created_at > now() - interval '24 hours') AS triggers_24h,
                  (SELECT count(*) FROM entities) AS entities,
                  (SELECT count(*) FROM edges) AS edges"""
    )
    last_tick = db.one(
        "SELECT started_at, ok FROM job_runs WHERE job='tick' ORDER BY started_at DESC LIMIT 1"
    )
    return {
        "counts": counts,
        "last_tick": last_tick,
        "budget": client.budget_status(),
        "providers": client.spend_by_provider(),
    }


def page(request: Request, name: str, ctx: dict) -> HTMLResponse:
    """Render with the context every template's chrome expects."""
    ctx.setdefault("summary", system_summary())
    ctx.setdefault("charts_json", "{}")
    ctx["user"] = auth.current_user(request)
    ctx["is_admin"] = auth.is_admin(request)
    ctx["display_name"] = auth.display_name(request)
    ctx["first_name"] = auth.first_name(request)
    ctx["stocks_on"] = STOCKS_ON
    if ctx["is_admin"] and STOCKS_ON:
        row = db.one("SELECT count(*) AS n FROM ideas WHERE status IN ('open', 'filled')")
        ctx["nav_open_ideas"] = row and row["n"]
    return templates.TemplateResponse(request, name, ctx)


# ─────────────────────────── retired surfaces ───────────────────────────────
# Dec 2026: Alfred became a newspaper. The trade advisor's pages are hidden and
# refused, their data left as it was, so setting MIA_STOCKS=1 revives them.
STOCKS_ON = os.getenv("MIA_STOCKS", "0") == "1"
RETIRED_PATHS = ("/portfolio", "/ideas", "/simulations", "/markets", "/charts",
                 "/brokers", "/alerts", "/api/chart/stock", "/api/chart/setup",
                 "/api/chart/record")


def _retired(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in RETIRED_PATHS)


# ─────────────────────────────── auth gate ──────────────────────────────────
@app.middleware("http")
async def require_login(request: Request, call_next):
    # Admin surfaces are refused here rather than in each route, so a page
    # added later cannot forget to check. /status names the models and their
    # cost, /add changes what Alfred ingests: neither belongs to a reader.
    if (auth.current_user(request) and not auth.is_public(request.url.path)
            and not auth.is_active(request)):
        # A disabled account's open session ends here, on its next request.
        request.session.clear()
        return RedirectResponse("/login", status_code=303)
    if (auth.is_admin_path(request.url.path)
            and auth.current_user(request) and not auth.is_admin(request)):
        return RedirectResponse("/", status_code=303)
    if not STOCKS_ON and _retired(request.url.path):
        # The stock advisor is switched off, not deleted: its pages answer
        # with the paper until MIA_STOCKS=1 brings them back.
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "retired"}, 410)
        return RedirectResponse("/", status_code=303)
    if auth.is_public(request.url.path) or auth.current_user(request):
        # Starlette only re-issues the cookie when the session dict changes, so
        # a fixed max_age would expire 60 days after sign-in however often you
        # visit. Touching it on each request makes the window rolling: you stay
        # signed in indefinitely while you keep using it, and only a real 60-day
        # absence (or clearing cookies) logs you out.
        if not auth.is_public(request.url.path):
            request.session["seen"] = int(datetime.now(timezone.utc).timestamp())
        return await call_next(request)
    nxt = request.url.path
    if request.url.query:
        nxt += "?" + request.url.query
    return RedirectResponse(f"/login?next={nxt}", status_code=303)


# Registered *after* the gate above, deliberately. Starlette wraps the most
# recently added middleware outermost, so the session must be added last for
# `request.session` to exist by the time the gate reads it. Added first, the gate
# runs outside the session middleware and every request dies on
# "SessionMiddleware must be installed".
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.session_secret(),
    session_cookie="mia_session",
    # 60 days, refreshed on every request below, so regular use never expires.
    max_age=60 * 60 * 24 * 60,
    same_site="lax",
    # Marks the cookie Secure, so the browser will not send it over plain HTTP.
    # Off by default because that would break local development on http://; set
    # MIA_HTTPS_ONLY=1 wherever TLS actually terminates in front of the app.
    https_only=os.getenv("MIA_HTTPS_ONLY", "").lower() in ("1", "true", "yes"),
)


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    if auth.current_user(request):
        return RedirectResponse(next or "/", status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"next": next, "error": None})


@app.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    next: str = Form("/"),
):
    user = await asyncio.to_thread(auth.verify, username, password)
    if not user:
        return templates.TemplateResponse(
            request, "login.html",
            {"next": next, "error": "That username and password do not match."},
            status_code=401,
        )
    auth.login_session(request, user)
    # Only ever redirect within this site: an open redirect turns the login page
    # into a credible-looking way to bounce someone somewhere else.
    target = next if next.startswith("/") and not next.startswith("//") else "/"
    return RedirectResponse(target, status_code=303)


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ───────────────────────────────── routes ───────────────────────────────────
def _digest_page(request: Request, d: dict | None) -> HTMLResponse:
    pack = chartdata.load_pack(d["id"]) if d else {}
    # Briefs written before charts were stored fall back to the newest pack so
    # the figures still draw — but that pack is today's data under an older
    # brief, so the page says so rather than letting it pass as contemporaneous.
    stale = bool(d and not pack)
    if stale:
        pack = chartdata.latest_pack()
    from web import sharing

    share = sharing.for_analysis(d["id"]) if d and config.SHARING_ENABLED else None
    return page(request, "digest.html", {
        "digest": d,
        "share": share,
        "sharing_enabled": config.SHARING_ENABLED,
        "body_html": render_markdown(d["body"], pack) if d else "",
        "recent": digest_list(12),
        "charts_json": json.dumps(pack, default=str),
        "charts_stale": stale,
        "active": "brief",
    })


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    """The paper. (The old trading dashboard returns with MIA_STOCKS=1.)"""
    if STOCKS_ON and auth.is_admin(request) and request.query_params.get("view") == "today":
        from web import dashboard

        ctx = await asyncio.to_thread(dashboard.today)
        return page(request, "today.html", {**ctx, "active": "today"})
    return await _paper_page(request, None)


@app.get("/paper", response_class=HTMLResponse)
async def paper_latest(request: Request):
    return await _paper_page(request, None)


@app.get("/paper/{edition_id}", response_class=HTMLResponse)
async def paper_one(request: Request, edition_id: int):
    return await _paper_page(request, edition_id)


async def _paper_page(request: Request, edition_id: int | None):
    from paper import render

    def build():
        eid = edition_id or render.latest_id()
        e = render.load(eid) if eid else None
        return render.model(e) if e else None

    p = await asyncio.to_thread(build)
    return page(request, "paper.html", {
        "p": p, "active": "paper", "writing": _WRITING.get("since"),
        "charts_json": json.dumps((p or {}).get("charts") or {}, default=str)})


@app.get("/map", response_class=HTMLResponse)
async def memory_map(request: Request):
    from paper import knowledge, sections

    return page(request, "map.html", {"active": "map",
                                      "sections": [(k, sections.title(k)) for k in sections.ORDER],
                                      "types": [(k, v[0]) for k, v in knowledge.TYPES.items()]})


@app.get("/api/mind")
async def api_mind(section: str = "", region: str = "", days: int = 0, status: str = "",
                   kind: str = "", q: str = "", conf: float = 0.0, history: int = 0, f: str = ""):
    from paper import knowledge

    try:
        filters = json.loads(f) if f else []
        filters = filters if isinstance(filters, list) else []
    except ValueError:
        filters = []
    out = await asyncio.to_thread(knowledge.tree, section[:200], region[:200], max(0, min(days, 365)),
                                  status[:20], kind[:80], q.strip()[:80], max(0.0, min(conf, 1.0)), bool(history),
                                  filters[:20])
    return JSONResponse(json.loads(json.dumps(out, default=str)))


@app.get("/api/mind/fields")
async def api_mind_fields():
    from paper import knowledge

    return JSONResponse(await asyncio.to_thread(knowledge.fields))


@app.get("/api/mind/search")
async def api_mind_search(q: str = ""):
    """Search across the map: memories, topics and domains, by words."""
    from paper import knowledge

    return JSONResponse(json.loads(json.dumps(await asyncio.to_thread(knowledge.search, q.strip()[:80]), default=str)))


@app.get("/api/mind/insight/{iid}")
async def api_mind_insight(iid: int):
    from paper import knowledge

    d = await asyncio.to_thread(knowledge.insight, iid)
    if not d:
        return JSONResponse({"error": "not found"}, 404)
    return JSONResponse(json.loads(json.dumps(d, default=str)))


@app.post("/api/mind/insight/{iid}/analyse")
async def api_mind_analyse(iid: int, request: Request):
    """Write the deep analysis of a memory if it is missing or stale."""
    from brain import client, spend
    from paper import knowledge

    owner = auth.username_of(request)
    try:
        spend.guard(owner)
    except spend.OverBudget as over:
        return JSONResponse({"error": str(over)}, 402)
    client.AUTONOMOUS = False
    with spend.charged_to(owner):
        out = await asyncio.to_thread(knowledge.analyse, iid)
    if not out:
        return JSONResponse({"error": "not found"}, 404)
    k = await asyncio.to_thread(knowledge.insight, iid)
    return JSONResponse(json.loads(json.dumps({**out, "chart": k.get("chart")}, default=str)))


# ─────────────────────────────── data tab ───────────────────────────────────
@app.get("/data", response_class=HTMLResponse)
async def data_page(request: Request):
    """Dashboards the reader builds: any series, any transform, saved."""
    from signals import custom
    from signals import pages as pages_

    owner = auth.username_of(request) or "akshit"
    boards = await asyncio.to_thread(custom.dashboards, owner)
    cat = await asyncio.to_thread(custom.catalogue)
    pack = await asyncio.to_thread(chartdata.latest_pack)
    templates_ = [{"key": k, "title": v.get("title", k)} for k, v in pack.items()]
    return page(request, "data.html", {
        "active": "data",
        "data_json": json.dumps({"pages": [{"slug": p["slug"], "title": p["title"]} for p in pages_.PAGES],
                                 "boards": boards, "catalogue": cat, "templates": templates_,
                                 "transforms": list(custom.TRANSFORMS), "types": list(custom.TYPES),
                                 "periods": list(custom.PERIODS)}, default=str),
    })


@app.get("/api/data/page/{slug}")
async def api_data_page(slug: str):
    """One of Alfred's pages: headline numbers, charts, and today's read if written."""
    from signals import pages

    built = await asyncio.to_thread(pages.page, slug)
    if not built:
        return JSONResponse({"error": "no such page"}, 404)
    built["read"] = await asyncio.to_thread(pages.cached, slug)
    return JSONResponse(json.loads(json.dumps(built, default=str)))


@app.post("/api/data/page/{slug}/read")
async def api_data_page_read(slug: str, request: Request):
    """Write today's read of a page if it has none yet."""
    from brain import client, spend
    from signals import pages

    if slug not in pages.BY_SLUG:
        return JSONResponse({"error": "no such page"}, 404)
    have = await asyncio.to_thread(pages.cached, slug)
    if have and have["fresh"]:
        return JSONResponse(json.loads(json.dumps(have, default=str)))
    owner = auth.username_of(request)
    try:
        spend.guard(owner)
    except spend.OverBudget as over:
        return JSONResponse({"error": str(over)}, 402)
    client.AUTONOMOUS = False
    with spend.charged_to(owner):
        out = await asyncio.to_thread(pages.write, slug)
    return JSONResponse(json.loads(json.dumps(out or have or {"error": "nothing to read"}, default=str)))


@app.get("/api/series/catalogue")
async def api_series_catalogue():
    from signals import custom

    return JSONResponse(await asyncio.to_thread(custom.catalogue))


@app.post("/api/chart/custom")
async def api_chart_custom(request: Request):
    from signals import custom

    try:
        req = await request.json()
    except ValueError:
        return JSONResponse({"error": "send a JSON chart request"}, 400)
    try:
        spec = await asyncio.to_thread(custom.build, req if isinstance(req, dict) else {})
    except custom.BadRequest as bad:
        return JSONResponse({"error": str(bad)}, 400)
    return JSONResponse(json.loads(json.dumps(spec, default=str)))


def _board_owner(request: Request) -> str:
    return auth.username_of(request) or "akshit"


@app.get("/api/dashboards")
async def api_dashboards(request: Request):
    from signals import custom

    rows = await asyncio.to_thread(custom.dashboards, _board_owner(request))
    return JSONResponse(json.loads(json.dumps(rows, default=str)))


@app.post("/api/dashboards")
async def api_dashboard_create(request: Request):
    from signals import custom

    body = await request.json()
    name = " ".join(str(body.get("name") or "").split())[:60] or "Untitled"
    layout = custom.clean_layout(body.get("layout"))
    row = await asyncio.to_thread(db.one, """INSERT INTO dashboards (owner, name, layout) VALUES (%s,%s,%s)
                                              RETURNING id, name, layout, updated_at""",
                                  (_board_owner(request), name, json.dumps(layout)))
    return JSONResponse(json.loads(json.dumps(row, default=str)))


@app.put("/api/dashboards/{bid}")
async def api_dashboard_update(bid: int, request: Request):
    from signals import custom

    body = await request.json()
    sets, args = [], []
    if "name" in body:
        sets.append("name=%s")
        args.append(" ".join(str(body.get("name") or "").split())[:60] or "Untitled")
    if "layout" in body:
        sets.append("layout=%s")
        args.append(json.dumps(custom.clean_layout(body.get("layout"))))
    if not sets:
        return JSONResponse({"error": "nothing to change"}, 400)
    row = await asyncio.to_thread(db.one, f"""UPDATE dashboards SET {', '.join(sets)}, updated_at=now()
                                               WHERE id=%s AND owner=%s RETURNING id, name, layout, updated_at""",
                                  (*args, bid, _board_owner(request)))
    if not row:
        return JSONResponse({"error": "not found"}, 404)
    return JSONResponse(json.loads(json.dumps(row, default=str)))


@app.delete("/api/dashboards/{bid}")
async def api_dashboard_delete(bid: int, request: Request):
    row = await asyncio.to_thread(db.one, "DELETE FROM dashboards WHERE id=%s AND owner=%s RETURNING id",
                                  (bid, _board_owner(request)))
    return JSONResponse({"deleted": bool(row)}, 200 if row else 404)


_WRITING: dict = {}


@app.post("/paper/new")
async def paper_new(request: Request):
    """Owner only: write a new version of today's paper now, without emailing it."""
    import threading

    if not auth.is_admin(request):
        return RedirectResponse("/", status_code=303)
    if not _WRITING:
        _WRITING["since"] = datetime.now(timezone.utc).strftime("%H:%M UTC")

        def work():
            from brain import client
            from paper import edition

            client.AUTONOMOUS = False
            try:
                edition.run(dry=True, trigger="manual")
            except Exception:  # noqa: BLE001
                log.exception("manual edition failed")
            finally:
                _WRITING.clear()

        threading.Thread(target=work, daemon=True, name="edition-manual").start()
    return RedirectResponse("/", status_code=303)


@app.get("/papers", response_class=HTMLResponse)
async def papers(request: Request):
    rows = db.query("""SELECT id, edition_date, version, title, payload->>'standfirst' AS standfirst,
                              usd, seconds FROM editions WHERE status='published'
                       ORDER BY created_at DESC LIMIT 200""")
    return page(request, "papers.html", {"editions": rows, "active": "papers"})


@app.post("/api/paper/read")
async def paper_read(request: Request):
    try:
        b = await request.json()
        db.execute("INSERT INTO reads (edition_id, section, event, seconds) VALUES (%s,%s,%s,%s)",
                   (int(b.get("edition") or 0) or None, (b.get("section") or None),
                    str(b.get("event") or "open")[:20], b.get("seconds")))
    except Exception:  # noqa: BLE001 - a lost reading record is not worth an error
        pass
    return {"ok": True}


@app.post("/api/paper/contribution")
async def paper_contribution(request: Request):
    """A column or research notes from Alfred's Claude scheduled task.

    Authenticated by a bearer token (MIA_CONTRIBUTION_TOKEN) rather than a
    session; with no token configured the endpoint is closed. CLAUDE_TASK.md
    holds the task's instructions.
    """
    import hmac
    from zoneinfo import ZoneInfo

    token = os.getenv("MIA_CONTRIBUTION_TOKEN", "")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(given.encode(), token.encode()):
        return JSONResponse({"error": "unauthorised"}, 401)
    try:
        b = await request.json()
    except ValueError:
        return JSONResponse({"error": "body must be JSON"}, 400)
    kind = b.get("kind") if b.get("kind") in ("column", "notes") else None
    body = (b.get("body") or "").strip()
    if not kind or len(body) < 200:
        return JSONResponse({"error": "need kind 'column' or 'notes' and a body of 200+ characters"}, 400)
    for_date = datetime.now(ZoneInfo("Australia/Melbourne")).date()
    if datetime.now(ZoneInfo("Australia/Melbourne")).hour >= 8:
        for_date += timedelta(days=1)      # after the paper is out: it is for tomorrow's
    row = db.one("""INSERT INTO contributions (for_date, kind, title, body)
                    VALUES (%s,%s,%s,%s) RETURNING id""",
                 (for_date, kind, (b.get("title") or "")[:200] or None, body[:40000]))
    return {"ok": True, "id": row["id"], "for_date": str(for_date)}


@app.post("/api/paper/ask")
async def paper_ask(request: Request):
    """The side panel: a question asked while reading, grounded in the paper.

    The agent is the same one /ask uses (archive, memory, web search); the
    question arrives with the story being read and the paper's front page, so
    "what does this mean" has a "this".
    """
    from brain import client, spend
    from paper import render

    b = await request.json()
    q = (b.get("question") or "").strip()
    if not q:
        return JSONResponse({"error": "empty question"}, 400)
    owner = auth.username_of(request)
    try:
        spend.guard(owner)
    except spend.OverBudget as over:
        return JSONResponse({"error": str(over)}, 402)
    client.AUTONOMOUS = False

    e = render.load(int(b.get("edition") or 0)) if b.get("edition") else None
    context = ""
    if e:
        m = render.model(e)
        pieces = m["front"] + [s for sec in m["sections"] for s in sec["stories"]]
        story = next((s for s in pieces if s["anchor"] == b.get("story")), None)
        context = (f"The reader is reading Alfred's paper of {m['date']:%d %B %Y}, "
                   f"titled \"{m['title']}\". {m['standfirst']}\n"
                   f"Its front page: " + "; ".join(s.get("headline") or "" for s in m["front"]) + ".\n")
        if story:
            context += (f"\nThey are asking about this story:\n# {story.get('headline')}\n"
                        f"{story.get('body')}\nWhy it matters: {story.get('why_it_matters')}\n"
                        f"For markets: {story.get('markets') or ''}\n"
                        f"What next: {story.get('what_next')}\n")
    question = (f"{context}\nTheir question: {q}\n\nAnswer as the paper's analyst: explain, "
                f"connect to history and to other stories where it helps, and do not give "
                f"buy or sell advice.") if context else q
    try:
        from brain import ask as ask_mod

        with spend.charged_to(owner):
            result = await asyncio.to_thread(lambda: ask_mod.ask(question, owner=owner))
        answer = result.get("answer") or result.get("text") or ""
        if not answer.strip():
            return JSONResponse({"error": result.get("stopped") or "no answer"}, 500)
        return {"html": render_markdown(answer, result.get("charts") or {}),
                "charts": result.get("charts") or {}, "id": result.get("analysis_id")}
    except Exception as exc:  # noqa: BLE001
        log.exception("paper ask failed")
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"[:300]}, 500)


@app.get("/brief", response_class=HTMLResponse)
async def brief(request: Request):
    return _digest_page(request, latest_digest())


@app.get("/simulations", response_class=HTMLResponse)
async def simulations(request: Request, page_no: str = Query("1", alias="page")):
    """Every simulation run, newest first, and the latest one at a glance."""
    from web import dashboard

    ctx = await asyncio.to_thread(dashboard.sim_index, page_no)
    return page(request, "simulations.html", {**ctx, "active": "simulations"})


@app.get("/simulations/method", response_class=HTMLResponse)
async def simulations_method(request: Request):
    """How a simulation works and what each strategy is — the reference text."""
    from web import dashboard

    ctx = await asyncio.to_thread(dashboard.method)
    return page(request, "method.html", {**ctx, "active": "simulations"})


@app.get("/simulations/{run_id}", response_class=HTMLResponse)
async def simulation_run(request: Request, run_id: int, region: str = "", show: str = "",
                         page_no: str = Query("1", alias="page"),
                         per_page: str = Query("50")):
    """One run in full: the gate, the replays, every candidate."""
    from web import dashboard

    ctx = await asyncio.to_thread(
        lambda: dashboard.sim_run(run_id, region=region, show=show,
                                  page=page_no, per_page=per_page))
    if not ctx.get("run"):
        return RedirectResponse("/simulations", status_code=303)
    return page(request, "simulation_run.html", {**ctx, "active": "simulations"})


_SIM_LOCK = __import__("threading").Lock()


@app.post("/simulations/run")
async def simulations_run_now():
    """Start a run now, in the background; one at a time."""
    import threading

    def go():
        if not _SIM_LOCK.acquire(blocking=False):
            return
        try:
            from advisor import runs

            runs.run(trigger="manual")
        except Exception as exc:  # noqa: BLE001 - recorded on the run row
            log.warning("manual simulation run failed: %s", exc)
        finally:
            _SIM_LOCK.release()

    if not _SIM_LOCK.locked():
        threading.Thread(target=go, name="sim-run", daemon=True).start()
    return RedirectResponse("/simulations", status_code=303)


@app.get("/digest/{digest_id}", response_class=HTMLResponse)
async def one_digest(request: Request, digest_id: int):
    d = db.one(
        "SELECT id,title,body,meta,created_at FROM analyses WHERE id=%s AND kind='digest'",
        (digest_id,),
    )
    if not d:
        return RedirectResponse("/")
    return _digest_page(request, d)


@app.get("/digest/{digest_id}/research", response_class=HTMLResponse)
async def digest_research(request: Request, digest_id: int):
    """The brief's working papers: every pipeline stage, in full.

    What the Marshal prioritised, what each Scout found (with its quotes and
    sources), what each Analyst concluded, and what the Verifier checked —
    the evidence trail behind every sentence on the brief page.
    """
    d = db.one(
        "SELECT id,title,meta,created_at FROM analyses WHERE id=%s AND kind='digest'",
        (digest_id,),
    )
    if not d:
        return RedirectResponse("/")
    rows = db.query(
        """SELECT stage, beat, payload, usd, model, created_at
           FROM brief_runs WHERE analysis_id=%s ORDER BY id""",
        (digest_id,),
    )
    stages: dict = {"scout": {}, "analyst": {}}
    singles: dict = {}
    for r in rows:
        if r["stage"] in ("scout", "analyst"):
            stages[r["stage"]][r["beat"]] = r
        else:
            singles[r["stage"]] = r
    from brain.pipeline import beats as beats_mod

    # A beat that reported nothing is not a section — a heading over an empty
    # box reads as a broken page rather than as a quiet beat. The row appears
    # only when a scout found leads or an analyst produced findings.
    beat_rows = []
    for b in beats_mod.BEATS:
        s, a = stages["scout"].get(b["key"]), stages["analyst"].get(b["key"])
        leads = (s or {}).get("payload", {}).get("leads") or []
        findings = (a or {}).get("payload", {}).get("findings") or []
        if leads or findings:
            beat_rows.append({"beat": b, "scout": s if leads else None,
                              "analyst": a if findings else None})
    quiet = [b["section"] for b in beats_mod.BEATS
             if b["key"] not in {r["beat"]["key"] for r in beat_rows}
             and (stages["scout"].get(b["key"]) or stages["analyst"].get(b["key"]))]
    return page(request, "digest_research.html", {
        "digest": d,
        "beats": beat_rows,
        "marshal": singles.get("marshal"),
        "editor": singles.get("editor"),
        "verifier": singles.get("verifier"),
        "quiet": quiet,
        "active": "latest",
    })


@app.get("/archive", response_class=HTMLResponse)
async def archive(request: Request):
    return page(request, "archive.html", {
        "digests": digest_list(100),
        "answers": db.query(
            """SELECT id,title,created_at,meta->>'usd' AS usd FROM analyses
               WHERE kind='answer' ORDER BY created_at DESC LIMIT 40"""
        ),
        "active": "archive",
    })


@app.get("/answer/{answer_id}", response_class=HTMLResponse)
async def one_answer(request: Request, answer_id: int):
    a = db.one(
        "SELECT id,title,body,meta,created_at,owner FROM analyses WHERE id=%s",
        (answer_id,))
    # Guessing an id must not reveal someone else's question. Unowned rows
    # predate ownership and belong to the founding account.
    if not a or (a.get("owner") or "akshit") != auth.username_of(request):
        return RedirectResponse("/ask")
    pack = chartdata.latest_pack()
    return page(request, "ask.html", {
        "answer": a,
        "answer_html": render_markdown(a["body"], pack),
        "question": (a["meta"] or {}).get("question", a["title"]),
        "conversations": conversation_list(auth.username_of(request)),
        "charts_json": json.dumps(pack, default=str),
        "budget": ask_budget(request),
        "active": "ask",
    })


def conversation_list(owner: str | None) -> list[dict]:
    """One user's past exchanges, quick and deep, newest first.

    A question is private to whoever asked it — briefs and market data are
    shared because they are the product, but nobody else's chat history is.
    """
    rows = db.query(
        """SELECT id, coalesce(meta->>'question', title) AS question,
                  created_at, 'quick' AS depth
           FROM analyses WHERE kind='answer' AND owner IS NOT DISTINCT FROM %(o)s
         UNION ALL
           SELECT id, question, created_at, 'deep' AS depth FROM research_notes
           WHERE owner IS NOT DISTINCT FROM %(o)s
           ORDER BY created_at DESC LIMIT 60""", {"o": owner}
    )
    for r in rows:
        r["url"] = (f"/research/{r['id']}" if r["depth"] == "deep"
                    else f"/answer/{r['id']}")
    return rows


def ask_budget(request: Request) -> dict | None:
    """What this reader has spent on Ask this month, or None if uncapped.

    None for an administrator, so the allowance is invisible to anyone who
    does not have one — a budget line on an unlimited account is noise that
    reads like a restriction.
    """
    from brain import spend

    who = auth.username_of(request)
    if not who:
        return None
    state = spend.status(who)
    return None if state["unlimited"] else state


@app.get("/ask", response_class=HTMLResponse)
async def ask_form(request: Request, q: str = "", depth: str = "quick"):
    return page(request, "ask.html", {
        "answer": None,
        "prefill": q[:400],
        "depth": depth if depth in ("quick", "deep") else "quick",
        "conversations": conversation_list(auth.username_of(request)),
        "budget": ask_budget(request),
        "active": "ask",
    })


@app.post("/api/ask")
async def api_ask(request: Request):
    """Answer a question and return rendered HTML.

    The chat view posts here so it can show the question immediately and hold
    a thinking state while the agent works — a full page round-trip would
    leave the reader on a frozen form for a minute or more.
    """
    from brain import client, spend

    payload = await request.json()
    q = (payload.get("question") or "").strip()
    if not q:
        return JSONResponse({"error": "empty question"}, 400)
    owner = auth.username_of(request)
    try:
        spend.guard(owner)
    except spend.OverBudget as over:
        # 402 rather than 403: this is not a permissions failure, and the chat
        # should say what was spent and when it comes back, not "denied".
        return JSONResponse({"error": str(over), "budget": over.state}, 402)
    depth = "deep" if payload.get("depth") == "deep" else "quick"
    # The composer offers a tier, never a model id: no vendor name is ever
    # shipped to the browser, and the routing can change without the UI lying.
    model = {"extended": "gemini-pro-latest"}.get(payload.get("model") or "", "")
    client.AUTONOMOUS = False  # interactive: may use the reserved budget

    try:
        with spend.charged_to(owner):
            if depth == "deep":
                from brain import research as research_mod

                result = await asyncio.to_thread(
                    lambda: research_mod.run(q, trigger="ask", owner=owner))
                if not result.get("note_id"):
                    return JSONResponse({"error": "research produced no note"}, 500)
                return {"id": result["note_id"], "depth": "deep",
                        "url": f"/research/{result['note_id']}",
                        "html": render_markdown(result["body"], chartdata.latest_pack())}

            from brain import ask as ask_mod

            result = await asyncio.to_thread(
                lambda: ask_mod.ask(q, model=model or None, owner=owner))
            if not result.get("analysis_id"):
                return JSONResponse(
                    {"error": result.get("stopped") or "no answer produced"}, 500)
            # `ask()` returns the prose under "answer"; reading "text" here shipped
            # an empty bubble to the chat on every quick question while the answer
            # itself saved correctly to the archive.
            answer = result.get("answer") or result.get("text") or ""
            if not answer.strip():
                return JSONResponse({"error": "the agent returned no answer"}, 500)
            # The standing macro pack plus anything the agent drew for this
            # answer, so a figure it built mounts through the same machinery.
            pack = chartdata.latest_pack() | (result.get("charts") or {})
            return {"id": result["analysis_id"], "depth": "quick",
                    "url": f"/answer/{result['analysis_id']}",
                    "charts": result.get("charts") or {},
                    "html": render_markdown(answer, pack)}
    except Exception as exc:  # noqa: BLE001
        log.exception("ask failed")
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"[:300]}, 500)


@app.post("/ask")
async def ask_submit(request: Request, question: str = Form(...),
                     model: str = Form(""), depth: str = Form("quick")):
    """One question surface, two depths. Quick is a single tool loop; deep is
    the same agent with the research machinery awake — parallel facet
    researchers and a synthesis — producing a stored note.

    The no-JavaScript path. It recorded no owner, so a question asked here
    landed in nobody's history and was charged to nobody — both fixed by
    taking the request and going through the same guard as the JSON route.
    """
    from brain import client, spend

    client.AUTONOMOUS = False  # interactive: may use the reserved budget
    q = question.strip()
    owner = auth.username_of(request)
    try:
        spend.guard(owner)
    except spend.OverBudget as over:
        return JSONResponse({"error": str(over), "budget": over.state}, 402)

    with spend.charged_to(owner):
        if depth == "deep":
            from brain import research as research_mod

            result = await asyncio.to_thread(
                lambda: research_mod.run(q, trigger="ask", owner=owner))
            if result.get("note_id"):
                return RedirectResponse(f"/research/{result['note_id']}",
                                        status_code=303)
            return JSONResponse({"error": "deep research produced no note"}, 500)

        from brain import ask as ask_mod

        result = await asyncio.to_thread(
            lambda: ask_mod.ask(q, model=model or None, owner=owner))
    if result.get("analysis_id"):
        return RedirectResponse(f"/answer/{result['analysis_id']}", status_code=303)
    return JSONResponse({"error": result.get("stopped") or "no answer produced"}, 500)


@app.get("/research", response_class=HTMLResponse)
async def research_form(q: str = ""):
    """Ask owns the question surface now; deep research is its second depth.
    Old links (and the dig-deeper buttons) land on Ask with deep preselected."""
    from urllib.parse import quote

    return RedirectResponse(f"/ask?depth=deep&q={quote(q[:400])}", status_code=307)


@app.get("/research/{note_id}", response_class=HTMLResponse)
async def research_note(request: Request, note_id: int):
    note = db.one("SELECT * FROM research_notes WHERE id=%s", (note_id,))
    if not note or (note.get("owner") or "akshit") != auth.username_of(request):
        return RedirectResponse("/ask")
    return page(request, "research.html", {
        "note": note,
        "body_html": render_markdown(note["body"], chartdata.latest_pack()),
        "history": db.query(
            """SELECT id, question, created_at, usd FROM research_notes
               WHERE owner IS NOT DISTINCT FROM %s
               ORDER BY created_at DESC LIMIT 25""",
            (auth.username_of(request),)),
        "active": "ask",
    })


# The charts page groups its figures under tabs; a 15-figure scroll is not a
# structure. Order within each tab is reading order.
CHART_TABS: list[tuple[str, list[str]]] = [
    ("Overview", ["regime_gauge", "returns_heatmap", "cross_asset_performance"]),
    ("Markets", ["normalised_performance", "global_equities", "drawdowns"]),
    ("Rates & credit", ["yield_curve", "net_liquidity", "real_yield_gold",
                        "credit_spreads", "macro_panel"]),
    ("FX", ["fx_performance"]),
    ("Correlations", ["rolling_correlations", "correlation_heatmap", "ratios"]),
]


@app.get("/markets", response_class=HTMLResponse)
async def markets_page(request: Request, ex: str = "US", sort: str = "change_pct",
                       days: int = 30, sector: str = ""):
    """The three covered exchanges, screenable. Live from the database on every
    request — this is a working surface, not a stored snapshot."""
    from brain import tools

    ex = ex.upper() if ex.upper() in ("US", "ASX", "NSE") else "US"
    snapshot = await asyncio.to_thread(
        tools.HANDLERS["market_snapshot"], exchange=ex, days=min(days, 90))
    screen = await asyncio.to_thread(
        tools.HANDLERS["screen_stocks"], exchange=ex, sector=sector or None,
        sort_by=sort, days=min(days, 365), limit=40)
    news = await asyncio.to_thread(
        tools.HANDLERS["stock_news"], exchange=ex, days=7, limit=14)
    sectors = db.query(
        """SELECT DISTINCT sector FROM securities
           WHERE exchange=%s AND sector IS NOT NULL ORDER BY sector""", (ex,))
    return page(request, "markets.html", {
        "ex": ex, "days": days, "sort": sort, "sector": sector,
        "snapshot": snapshot if "error" not in snapshot else None,
        "rows": screen.get("results", []),
        "news": news.get("items", []),
        "sectors": [r["sector"] for r in sectors],
        "markets": {"US": "United States", "ASX": "Australia", "NSE": "India"},
        "active": "markets",
    })


@app.get("/markets/{symbol}", response_class=HTMLResponse)
async def stock_page(request: Request, symbol: str):
    """One company: the measured profile, its price path, and its news file."""
    from brain import tools

    prof = await asyncio.to_thread(tools.HANDLERS["stock_profile"],
                                   symbol=symbol, days=365)
    if prof.get("error"):
        return RedirectResponse("/markets")
    sym = prof["security"]["symbol"]
    news = await asyncio.to_thread(tools.HANDLERS["stock_news"],
                                   symbol=sym, days=180, limit=30)
    return page(request, "stock.html", {
        "p": prof, "s": prof["security"], "news": news.get("items", []),
        "active": "markets",
    })


@app.get("/api/chart/stock/{symbol}")
async def api_stock_chart(symbol: str, days: int = 365):
    """Price path for one security, drawn by the same chart machinery."""
    from brain import tools

    prof = await asyncio.to_thread(tools.HANDLERS["stock_profile"],
                                   symbol=symbol, days=min(days, 2000))
    if prof.get("error") or not prof.get("series"):
        return JSONResponse({"error": "no data"}, 404)
    s = prof["security"]
    return {
        "key": f"stock:{s['symbol']}", "type": "line",
        "title": f"{s['name']} ({s['symbol']})",
        "subtitle": f"{s.get('currency') or ''} · last {prof['last']:,.2f} · "
                    f"{prof['change_pct']:+.1f}% over the window",
        "x": [p["d"] for p in prof["series"]],
        "yLabel": s.get("currency") or "",
        "series": [{"name": s["symbol"],
                    "data": [p["c"] for p in prof["series"]], "color": "#16A34A"}],
    }


@app.get("/api/chart/setup/{symbol}/{strategy}")
async def api_setup_chart(symbol: str, strategy: str, run_id: int = 0):
    """Candles for one setup, with its levels drawn on.

    Fetched when a row is opened rather than with the page: a run holds over a
    thousand candidates and nobody reads a thousand charts, so building them
    all would cost a thousand frame loads to show maybe three.
    """
    from advisor import charts as sim_charts

    levels = None
    if run_id:
        row = await asyncio.to_thread(
            db.one,
            """SELECT detail FROM sim_candidates
               WHERE run_id=%s AND symbol=%s AND strategy=%s LIMIT 1""",
            (run_id, symbol, strategy))
        d = (row or {}).get("detail") or {}
        if d.get("limit") is not None:
            levels = {"limit": d.get("limit"), "stop": d.get("stop"),
                      "target": d.get("target")}

    spec = await asyncio.to_thread(sim_charts.setup, symbol, strategy, levels=levels)
    if not spec:
        return JSONResponse({"error": "no bars for this name"}, 404)
    return spec


@app.get("/api/chart/record/{strategy}/{region}")
async def api_record_chart(strategy: str, region: str, run_id: int = 0, kind: str = "record"):
    """The strategy's own record, as the gate reads it."""
    from advisor import charts as sim_charts

    fn = sim_charts.exits if kind == "exits" else sim_charts.record
    spec = await asyncio.to_thread(fn, strategy, region, run_id or None)
    if not spec:
        return JSONResponse({"error": "no stored record"}, 404)
    return spec


@app.get("/charts", response_class=HTMLResponse)
async def charts_page(request: Request):
    """Every standing figure, tabbed, searchable, and live to the controls."""
    pack = chartdata.latest_pack()
    placed: set[str] = set()
    tabs = []
    for label, keys in CHART_TABS:
        specs = [{"key": k, "title": pack[k].get("title", k),
                  "subtitle": pack[k].get("subtitle", ""),
                  "rebuildable": k in chartdata._REBUILDABLE}
                 for k in keys if k in pack]
        placed.update(k for k in keys if k in pack)
        if specs:
            tabs.append({"label": label, "specs": specs})
    leftover = [{"key": k, "title": v.get("title", k), "subtitle": v.get("subtitle", ""),
                 "rebuildable": False}
                for k, v in pack.items() if k not in placed]
    if leftover:
        tabs.append({"label": "Other", "specs": leftover})
    return page(request, "charts.html", {
        "tabs": tabs,
        "priceable": chartdata.PRICEABLE,
        "currencies": list(chartdata.CURRENCIES),
        "periods": list(chartdata.PERIODS),
        "charts_json": json.dumps(pack, default=str),
        "active": "charts",
    })


@app.get("/alerts", response_class=HTMLResponse)
async def alerts(request: Request, page_no: str = Query("1", alias="page")):
    from web import paging

    events_page = paging.slice_query(
        """SELECT id, rule, severity, symbol, detail, created_at, notified_at
           FROM trigger_events ORDER BY created_at DESC, id DESC""",
        "SELECT count(*) AS n FROM trigger_events", page=page_no)
    events = events_page.rows
    written = {
        (a["meta"] or {}).get("event_id"): a
        for a in db.query(
            "SELECT title, body, meta, created_at FROM analyses WHERE kind='alert' "
            "ORDER BY created_at DESC LIMIT 100"
        )
    }
    for e in events:
        e["text"] = (written.get(e["id"]) or {}).get("body")
    return page(request, "alerts.html",
                {"events": events, "events_page": events_page, "active": "alerts"})


@app.get("/world", response_class=HTMLResponse)
async def world(request: Request):
    versions = db.query(
        "SELECT version, regime, created_at FROM world_model ORDER BY version DESC LIMIT 40"
    )
    current = db.one("SELECT * FROM world_model ORDER BY version DESC LIMIT 1")
    return page(request, "world.html", {
        "current": current,
        "current_html": render_markdown(current["body"], {}) if current else "",
        "versions": versions,
        "active": "world",
    })


@app.get("/status", response_class=HTMLResponse)
async def status(request: Request):
    """Uptime: every part of Alfred, its state now and its last 90 days."""
    return page(request, "status.html", {"active": "status"})


@app.get("/api/status")
async def api_status(days: int = 90):
    import health

    return await asyncio.to_thread(health.overview, max(7, min(days, 120)))


@app.post("/api/heartbeat")
async def api_heartbeat(request: Request):
    """Another agent reporting in, so this page can watch it too.

    Bearer MIA_STATUS_TOKEN; body {"group", "component", "state": ok|warn|fail,
    "detail", "ms"}. With no token configured the endpoint is closed.
    """
    import hmac

    import health

    token = os.getenv("MIA_STATUS_TOKEN", "")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(given.encode(), token.encode()):
        return JSONResponse({"error": "unauthorised"}, 401)
    try:
        b = await request.json()
    except ValueError:
        return JSONResponse({"error": "body must be JSON"}, 400)
    grp, comp = (b.get("group") or "").strip()[:80], (b.get("component") or "").strip()[:120]
    if not grp or not comp:
        return JSONResponse({"error": "group and component are required"}, 400)
    if grp in health.GROUPS:
        return JSONResponse({"error": "that group belongs to Alfred"}, 400)
    ms = b.get("ms")
    health.record(grp, comp, b.get("state") or "ok", float(ms) if isinstance(ms, (int, float)) else None,
                  str(b.get("detail") or "")[:500])
    return {"ok": True}


@app.get("/status/system", response_class=HTMLResponse)
async def status_system(request: Request):
    import data
    from brain import extract, llm
    from ingest import feeds

    return page(request, "status_system.html", {
        "sources": feeds.source_health(),
        "feeds": data.freshness(),
        "routing": llm.routing_table(),
        "graph": extract.graph_stats(),
        "jobs": db.query(
            """SELECT job, started_at, finished_at, ok, left(coalesce(error,''),160) AS error
               FROM job_runs ORDER BY started_at DESC LIMIT 30"""
        ),
        "embedding": db.query(
            """SELECT coalesce(embed_model, '(not embedded)') AS model, count(*) AS docs
               FROM documents GROUP BY 1 ORDER BY 2 DESC"""
        ),
        "briefs": db.query(
            """SELECT id, created_at, meta->>'model' AS model,
                      (meta->>'words')::int AS words,
                      (meta->>'usd')::numeric AS usd,
                      jsonb_array_length(coalesce(meta->'citations','[]'::jsonb)) AS cites
               FROM analyses WHERE kind='digest'
               ORDER BY created_at DESC LIMIT 12"""
        ),
        "spend": db.query(
            """SELECT provider, model,
                      regexp_replace(purpose,':turn[0-9]+','') AS purpose,
                      count(*) AS calls, round(sum(usd)::numeric,4) AS usd
               FROM api_calls GROUP BY 1,2,3 ORDER BY sum(usd) DESC LIMIT 20"""
        ),
        # The army at a glance: each agent's most recent run and 24h record.
        "army": db.query(
            """SELECT agent,
                      max(started_at) AS last_run,
                      count(*) FILTER (WHERE started_at > now() - interval '24 hours') AS runs_24h,
                      count(*) FILTER (WHERE status='error'
                                       AND started_at > now() - interval '24 hours') AS errors_24h,
                      (array_agg(status ORDER BY started_at DESC))[1] AS last_status
               FROM agent_runs GROUP BY agent ORDER BY max(started_at) DESC"""
        ),
        "active": "status",
    })


@app.get("/api/latest")
async def api_latest():
    """JSON for whatever notifier ends up delivering the ping."""
    d = latest_digest()
    if not d:
        return JSONResponse({"error": "no digest yet"}, 404)
    meta = d["meta"] or {}
    return {
        "id": d["id"],
        "title": d["title"],
        "created_at": d["created_at"].isoformat(),
        "regime": meta.get("regime"),
        "model": meta.get("model"),
        "usd": meta.get("usd"),
        "body": d["body"],
    }


# ─────────────────────────── live chart + graph APIs ────────────────────────
@app.get("/api/chart/price")
async def api_price_chart(symbol: str, days: str = "1y", ccy: str = "USD",
                          compare: str = ""):
    """A single instrument, window and display currency, computed on request.

    The Charts tab is a live surface — unlike a brief's stored pack, these
    figures answer to the reader's controls, so they come fresh from Postgres
    every call. `compare` overlays up to three further symbols, rebased.
    """
    n = chartdata.PERIODS.get(days)
    if not n:
        return JSONResponse({"error": f"period must be one of {list(chartdata.PERIODS)}"}, 400)
    others = [s.strip().upper() for s in compare.split(",") if s.strip()]
    spec = await asyncio.to_thread(
        chartdata.price_history, symbol.upper(), n, ccy.upper(), others)
    if not spec:
        return JSONResponse({"error": "no data for that combination"}, 404)
    return spec


@app.get("/api/chart/{key}")
async def api_chart(key: str, days: str = ""):
    """A standing figure, optionally over a chosen window."""
    n = chartdata.PERIODS.get(days)
    if n and key in chartdata._REBUILDABLE:
        spec = await asyncio.to_thread(chartdata.rebuild, key, n)
        if spec:
            return spec
    spec = chartdata.latest_pack().get(key)
    return spec or JSONResponse({"error": "unknown chart"}, 404)


@app.get("/api/graph")
async def api_graph(days: int = 7, limit: int = 220,
                    urgency: str = "Medium", q: str = "", concept: str = ""):
    """The knowledge graph: documents, the concepts they mention, and the links."""
    from memory import graph as kg

    return await asyncio.to_thread(
        kg.build, min(days, 120), min(limit, 600), urgency, q.strip(),
        concept.strip())


@app.get("/api/graph/document/{doc_id}")
async def api_graph_document(doc_id: int):
    """One document with its nearest neighbours, for the detail panel."""
    from memory import graph as kg

    doc = db.one(
        """SELECT id, title, url, source, source_tier, urgency, summary,
                  left(body, 1200) AS excerpt, entities, themes, fetched_at
           FROM documents WHERE id = %s""",
        (doc_id,),
    )
    if not doc:
        return JSONResponse({"error": "not found"}, 404)
    doc["fetched_at"] = doc["fetched_at"].isoformat()
    neighbours = await asyncio.to_thread(kg.neighbours, doc_id)
    for n in neighbours:
        n["fetched_at"] = n["fetched_at"].isoformat()
        n["similarity"] = round(float(n["similarity"]), 3)
    return {"document": doc, "neighbours": neighbours}


@app.get("/graph", response_class=HTMLResponse)
async def graph_page(request: Request, concept: str = "", q: str = ""):
    """The map. `concept` deep-links from a brief straight into the
    neighbourhood of one idea."""
    counts = db.one(
        """SELECT (SELECT count(*) FROM documents) AS documents,
                  (SELECT count(*) FROM doc_links) AS links,
                  (SELECT count(*) FROM entities) AS entities,
                  (SELECT count(*) FROM securities) AS securities"""
    )
    return page(request, "graph.html", {
        "counts": counts, "concept": concept[:120], "q": q[:120],
        "active": "graph"})


# ───────────────────────────── knowledge library ────────────────────────────
@app.get("/add", response_class=HTMLResponse)
async def add_form(request: Request):
    from web import library

    return page(request, "add.html", {
        "result": None, "recent_docs": library.recent(), "active": "add",
    })


@app.post("/add", response_class=HTMLResponse)
async def add_submit(
    request: Request,
    content: str = Form(...),
    title: str = Form(""),
    note: str = Form(""),
):
    from web import library

    result = await asyncio.to_thread(library.add, content, title.strip(), note.strip())
    return page(request, "add.html", {
        "result": result, "recent_docs": library.recent(), "active": "add",
    })


# ──────────────────────────────── portfolio ────────────────────────────────
# Notices are looked up by key, never echoed from the URL: a crafted link must
# not be able to put words on the owner's portfolio page.
_PORTFOLIO_NOTICES = {
    "kite": "Zerodha connected for today.",
    "refreshed": "Pulled every connected broker.",
    "kite_keys": "Kite API keys are not set in .env.",
    "kite_state": "That login link did not match this session — try again.",
    "kite_cancelled": "Zerodha login was cancelled.",
    "kite_refused": "Zerodha refused the login. The logs have the reason.",
    "webull_keys": "Webull API keys are not set in .env.",
    "webull_started": "Request sent — approve it in the Webull app now.",
    "webull_running": "A Webull request is already waiting — approve that one.",
}


@app.get("/portfolio", response_class=HTMLResponse)
async def portfolio(request: Request, notice: str = ""):
    from brokers import portfolio as pf

    def gather():
        verdicts = holding_verdicts()
        out = []
        for name, mod in pf.ADAPTERS.items():
            data = pf.latest(name)
            for ln in (data or {}).get("lines") or []:
                ln["do"] = verdicts.get(ln["symbol"]) or {"verb": "Hold", "why": ""}
            out.append({"status": mod.status(), "data": data,
                        "totals": pf.totals(data["lines"]) if data else {}})
        return out

    brokers = await asyncio.to_thread(gather)
    return page(request, "portfolio.html", {
        "brokers": brokers,
        "waiting": any((b["status"].get("attempt") or {}).get("state") == "waiting"
                       for b in brokers),
        "notice": _PORTFOLIO_NOTICES.get(notice, ""),
        "active": "portfolio",
    })


@app.get("/ideas", response_class=HTMLResponse)
async def ideas(request: Request, page_no: str = Query("1", alias="page")):
    """Every idea sent and what became of it. The evidence that decides which
    strategies may send any is on /simulations."""
    from advisor import ledger
    from web import paging

    def gather():
        ideas_page = paging.slice_query(
            "SELECT * FROM ideas ORDER BY created_at DESC, id DESC",
            "SELECT count(*) AS n FROM ideas", page=page_no)
        rows = ideas_page.rows
        regions = db.query("SELECT region, stats->>'passed' AS passed FROM portfolio_backtests")
        run = db.one("""SELECT id, started_at FROM sim_runs WHERE finished_at IS NOT NULL
                        AND error IS NULL ORDER BY started_at DESC LIMIT 1""")
        cands = db.query("""SELECT region, symbol, strategy, kind, passed_gate, score, detail
                            FROM sim_candidates WHERE run_id = %s AND kind = 'signal'
                            ORDER BY passed_gate DESC, score DESC LIMIT 15""",
                         (run["id"],)) if run else []
        from advisor import story

        return (ideas_page, ledger.scoreboard(),
                {r["region"]: r["passed"] == "true" for r in regions},
                run, story.attach(cands), story.scorecard())

    ideas_page, board, sending, run, cands, calls = await asyncio.to_thread(gather)
    return page(request, "ideas.html", {
        "ideas": ideas_page.rows, "ideas_page": ideas_page, "board": board,
        "sending": sending, "run": run, "cands": cands,
        "calls": calls, "active": "ideas"})


def holding_verdicts() -> dict[str, dict]:
    """One instruction per holding, keyed by the broker's symbol.

    Sell when an exit is due on it; Review when it sits below its trailing
    stop; Add when a strategy that passed the gate just signalled it; else
    Hold, with the level that would change that.
    """
    from advisor import bare, bars, scan
    from advisor.strategies import indicators

    out: dict[str, dict] = {}
    held = bars.holdings()
    for t, h in held.items():
        df = bars.load(t, years=2)
        if len(df) < 260:
            continue
        r = scan.holding_risk(t, indicators(df), h)
        if r["core"]:
            tr = r["trim"]
            out[bare(t)] = ({"verb": "Trim", "tone": "", "why": f"core, but stretched: up to {tr['units']} "
                                                              f"units, buy back near {tr['rebuy']:,.2f}"}
                            if tr else {"verb": "Core", "tone": "ok",
                                        "why": "held long-term; not sold on a stop"})
            continue
        out[bare(t)] = ({"verb": "Review", "tone": "bad",
                         "why": f"below its stop {r['stop']:,.2f}"} if r["below_stop"] else
                        {"verb": "Hold", "tone": "", "why": f"stop {r['stop']:,.2f}"})
    run = db.one("""SELECT id FROM sim_runs WHERE finished_at IS NOT NULL AND error IS NULL
                    ORDER BY started_at DESC LIMIT 1""")
    if run:
        for c in db.query("""SELECT symbol, detail FROM sim_candidates WHERE run_id=%s
                             AND kind='signal' AND passed_gate""", (run["id"],)):
            d = c["detail"]
            out[bare(c["symbol"])] = {"verb": "Add", "tone": "ok",
                                      "why": f"{d.get('label')}: limit {d.get('limit'):,.2f}, "
                                             f"stop {d.get('stop'):,.2f}"}
    for e in db.query("SELECT symbol, detail FROM scan_candidates WHERE kind='exit'"):
        out[bare(e["symbol"])] = {"verb": "Sell", "tone": "bad", "why": "exit due at the next open"}
    return out


@app.post("/portfolio/refresh")
async def portfolio_refresh():
    from brokers import portfolio as pf

    await asyncio.to_thread(pf.pull_all)
    return RedirectResponse("/portfolio?notice=refreshed", status_code=303)


@app.post("/brokers/webull/connect")
async def webull_connect():
    """Ask Webull for a token; the page then waits for approval in the app."""
    from brokers import webull

    if not webull.configured():
        return RedirectResponse("/portfolio?notice=webull_keys", status_code=303)
    started = webull.start_connect()
    return RedirectResponse(
        "/portfolio?notice=" + ("webull_started" if started else "webull_running"),
        status_code=303)


@app.get("/brokers/kite/login")
async def kite_login(request: Request):
    """Off to Zerodha's own login page, carrying a one-time state value.

    The state comes back untouched in the redirect and must match the session.
    Without it, anyone could send the owner a callback link carrying *their*
    request token and quietly connect their own Kite account in its place.
    """
    import secrets as _secrets
    from urllib.parse import quote

    from brokers import kite

    if not kite.configured():
        return RedirectResponse("/portfolio?notice=kite_keys", status_code=303)
    state = _secrets.token_urlsafe(16)
    request.session["kite_state"] = state
    return RedirectResponse(
        kite.login_url() + "&redirect_params=" + quote(f"state={state}"), status_code=303)


@app.get("/brokers/kite/callback")
async def kite_callback(request: Request, request_token: str = "", status: str = "",
                        state: str = ""):
    from brokers import kite, portfolio as pf

    expected = request.session.pop("kite_state", None)
    if not expected or state != expected:
        return RedirectResponse("/portfolio?notice=kite_state", status_code=303)
    if status != "success" or not request_token:
        return RedirectResponse("/portfolio?notice=kite_cancelled", status_code=303)
    try:
        await asyncio.to_thread(kite.exchange, request_token)
    except Exception as exc:  # noqa: BLE001 - shown to the owner, not swallowed
        log.warning("kite exchange failed: %s", exc)
        return RedirectResponse("/portfolio?notice=kite_refused", status_code=303)
    await asyncio.to_thread(pf.pull, "kite")
    return RedirectResponse("/portfolio?notice=kite", status_code=303)


# ─────────────────────────────── share links ───────────────────────────────
@app.post("/digest/{digest_id}/share")
async def create_share(request: Request, digest_id: int):
    from web import sharing

    if not config.SHARING_ENABLED:
        return JSONResponse({"error": "sharing is switched off"}, 403)
    exists = db.one("SELECT id FROM analyses WHERE id=%s AND kind='digest'", (digest_id,))
    if not exists:
        return JSONResponse({"error": "no such brief"}, 404)
    user = auth.current_user(request) or {}
    token = await asyncio.to_thread(sharing.create, digest_id, user.get("username"))
    return {"token": token, "url": f"{request.base_url}s/{token}".replace("http://", "https://", 1)
            if request.url.scheme == "https" else f"{request.base_url}s/{token}"}


@app.post("/digest/{digest_id}/unshare")
async def revoke_share(request: Request, digest_id: int):
    from web import sharing

    link = await asyncio.to_thread(sharing.for_analysis, digest_id)
    if link:
        await asyncio.to_thread(sharing.revoke, link["token"])
    return {"revoked": bool(link)}


@app.get("/s/{token}", response_class=HTMLResponse)
async def shared_brief(request: Request, token: str):
    """A single brief, to someone with no account.

    Deliberately its own template with no navigation: the recipient sees this
    brief and nothing else — no archive, no other briefs, no Ask box, no route
    back into the dashboard.
    """
    from web import sharing

    # Switched off, every link reads as missing — including ones minted before.
    row = (await asyncio.to_thread(sharing.resolve, token)
           if config.SHARING_ENABLED else None)
    if not row:
        return templates.TemplateResponse(
            request, "share_missing.html", {"charts_json": "{}"}, status_code=404)

    pack = chartdata.load_pack(row["id"]) or chartdata.latest_pack()
    return templates.TemplateResponse(request, "share.html", {
        "digest": row,
        "body_html": render_markdown(row["body"], pack),
        "charts_json": json.dumps(pack, default=str),
    })


@app.get("/healthz")
async def healthz():
    try:
        db.one("SELECT 1 AS ok")
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)}, 503)
