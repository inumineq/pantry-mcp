"""Web-dashboard: server-renderet Jinja2 med HTMX, mobil først.

Dashboardet er et tyndt lag over `pantry_mcp.services`: hver side kalder services direkte, og alle
skrivninger bruger `source="dashboard"`. Undtagelsen er historikken, der læser hændelsesloggen med
to rene SELECT-forespørgsler, fordi ingen service viser loggen endnu.

Adgang (`PANTRY_DASHBOARD_AUTH`):
- `token` (standard): samme bearer som API'et, eller cookien fra `/login?token=…`. Er der intet
  `PANTRY_TOKEN`, gælder samme regel som for API'et: kun localhost.
- `none`: åbent. Kun tilladt, når serveren lytter på 127.0.0.1 bag en proxy (Tailscale Serve), så
  adgangen til tailnettet er adgangskontrollen.

CSRF: dashboardet har ingen login-formular, så alle POST kræver en `Origin` (eller `Referer`) fra
samme vært. Cookien er desuden `SameSite=Lax`. Siderne må ikke vises i en frame.
"""

import hashlib
import hmac
import sqlite3
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from pantry_mcp import __version__
from pantry_mcp.config import Settings
from pantry_mcp.domain import Ambiguous, EventType, PantryError, Source
from pantry_mcp.services import baseline, imports, matching, meals, off, stock

PREFIX = "/dashboard"
STATIC = "/static"
AUTH_MODES = ("token", "none")
LOOPBACK = "127.0.0.1"
COOKIE = "pantry_dashboard"
COOKIE_MAX_AGE = 400 * 24 * 3600  # browsere giver højst 400 dage
SOON_DAYS = 3
HISTORY_LIMIT = 100
DISCARD_REASONS = ("Udløbet", "Blev dårlig", "For meget")
UNITS = ("stk", "pakke", "portion", "g", "kg", "ml", "dl", "l")
SRC = Source.DASHBOARD

PACKAGE = Path(__file__).parent
templates = Jinja2Templates(directory=PACKAGE / "templates")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "media-src 'self' blob: mediastream:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


# --- Montering og konfiguration ------------------------------------------------------------


def is_dashboard_path(path: str) -> bool:
    """Stier, dashboardet selv beskytter. `AccessGuard` lader dem passere."""
    return (
        path in ("/", "/login", PREFIX)
        or path.startswith(PREFIX + "/")
        or path.startswith(STATIC + "/")
    )


def check_settings(settings: Settings) -> None:
    from pantry_mcp.app import UnsafeConfig  # app importerer dette modul

    if settings.dashboard_auth not in AUTH_MODES:
        raise UnsafeConfig(
            f"PANTRY_DASHBOARD_AUTH er {settings.dashboard_auth!r}. Brug en af: {', '.join(AUTH_MODES)}."
        )
    if settings.dashboard_auth == "none" and settings.host != LOOPBACK:
        raise UnsafeConfig(
            f"PANTRY_DASHBOARD_AUTH=none kræver PANTRY_HOST={LOOPBACK} bag en proxy som Tailscale Serve; "
            f"ellers er dashboardet åbent for alle, der kan nå {settings.host}."
        )


def mount(app: FastAPI, settings: Settings) -> None:
    """Montér dashboardet og /static. Kaldes før MCP-appen monteres på `/`."""
    app.state.dashboard_settings = settings
    app.include_router(public)
    app.include_router(router)
    app.mount(STATIC, StaticFiles(directory=PACKAGE / "static"), name="static")
    app.add_exception_handler(_Denied, _denied)


# --- Adgang og CSRF ------------------------------------------------------------------------


class _Denied(Exception):
    def __init__(self, status: int, title: str, message: str):
        self.status, self.title, self.message = status, title, message


def _session_value(token: str) -> str:
    """Cookiens værdi: afledt af tokenet, så tokenet aldrig ligger i cookien, og et nyt token logger alle ud."""
    return hmac.new(token.encode(), b"pantry-dashboard-v1", hashlib.sha256).hexdigest()


def _bearer_ok(header: str | None, token: str) -> bool:
    scheme, _, supplied = (header or "").partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(supplied.strip().encode(), token.encode())


async def require_access(request: Request) -> None:
    settings: Settings = request.app.state.dashboard_settings
    if settings.dashboard_auth == "none":
        return
    if settings.token is None:
        from pantry_mcp.app import AccessGuard  # app importerer dette modul

        if not AccessGuard._local(request.scope):
            raise _Denied(403, "Ingen adgang", "Uden PANTRY_TOKEN kan dashboardet kun åbnes på serveren selv.")
        return
    if _bearer_ok(request.headers.get("authorization"), settings.token):
        return
    cookie = request.cookies.get(COOKIE)
    if cookie and hmac.compare_digest(cookie.encode(), _session_value(settings.token).encode()):
        return
    raise _Denied(
        401, "Log ind",
        "Åbn login-linket (/login?token=…) på denne telefon én gang. Linket får du af den, der har sat Pantry op.",
    )


async def same_origin(request: Request) -> None:
    """CSRF-værn: en POST skal komme fra en side på samme vært."""
    origin = request.headers.get("origin") or request.headers.get("referer")
    hosts = {h for h in (request.headers.get("host"), request.headers.get("x-forwarded-host")) if h}
    netloc = urlsplit(origin).netloc if origin and origin != "null" else ""
    if not netloc or netloc not in hosts:
        raise _Denied(403, "Afvist", "Handlingen kom ikke fra dashboardet selv og er ikke udført.")


async def _denied(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, _Denied)
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
    return _page(request, "message.html", status=exc.status, headers=headers, title=exc.title, message=exc.message)


async def _conn(request: Request) -> AsyncIterator[sqlite3.Connection]:
    """Som `app.db_conn`: forbindelsen, mens databaselåsen holdes."""
    async with request.app.state.db_lock:
        yield request.app.state.conn


Conn = Annotated[sqlite3.Connection, Depends(_conn)]
public = APIRouter(include_in_schema=False)
router = APIRouter(prefix=PREFIX, include_in_schema=False, dependencies=[Depends(require_access)])
writes = [Depends(same_origin)]


# --- Visning -------------------------------------------------------------------------------


def num(x: float | None) -> str:
    """2.0 → "2", 0.5 → "0,5"."""
    if x is None:
        return ""
    x = round(float(x), 3)
    return f"{x:g}" if x.is_integer() else f"{x:g}".replace(".", ",")


def short_date(value: str | None) -> str:
    if not value:
        return ""
    d = date.fromisoformat(value[:10])
    return f"{d.day}. {meals.MONTHS[d.month - 1][:3]}."


def freshness(item: dict[str, Any]) -> dict[str, str]:
    """Farvekode og tekst: rød (udløbet), gul (under 3 dage), grå (ubekræftet), grøn."""
    days, approx = item["days_left"], "ca. " if item["best_before_estimated"] else ""
    if days is not None and days < 0:
        return {"state": "expired", "label": f"Udløbet {short_date(item['best_before'])}"}
    if days is not None and days < SOON_DAYS:
        words = {0: "i dag", 1: "i morgen"}.get(days, f"om {days} dage")
        return {"state": "soon", "label": f"Udløber {approx}{words}"}
    if item["unconfirmed"]:
        return {"state": "unconfirmed", "label": f"Ikke tjekket siden {short_date(item['last_confirmed_at'])}"}
    if item["best_before"]:
        return {"state": "ok", "label": f"Holder {approx}til {short_date(item['best_before'])}"}
    return {"state": "ok", "label": "Ingen dato"}


templates.env.filters["num"] = num
templates.env.filters["short_date"] = short_date
templates.env.globals.update(freshness=freshness, version=__version__, units=UNITS, discard_reasons=DISCARD_REASONS)


def _page(request: Request, template: str, *, status: int = 200, headers: dict[str, str] | None = None,
          **context: Any) -> HTMLResponse:
    context.setdefault("kiosk", request.query_params.get("kiosk") == "1")
    resp = templates.TemplateResponse(request, template, context, status_code=status)
    resp.headers.update({**SECURITY_HEADERS, **(headers or {})})
    return resp


def _redirect(url: str) -> RedirectResponse:
    resp = RedirectResponse(url, status_code=303)
    resp.headers.update(SECURITY_HEADERS)
    return resp


def _htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def _number(text: str | None) -> float | None:
    if text is None or not text.strip():
        return None
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        raise PantryError(f"'{text}' er ikke et tal.") from None


def _group_by_category(items: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault(item["category"] or "", []).append(item)
    return [(name or "Uden kategori", groups[name]) for name in sorted(groups, key=lambda c: (c == "", c.casefold()))]


# --- Login ---------------------------------------------------------------------------------


@public.get("/")
def root() -> RedirectResponse:
    return _redirect(PREFIX + "/")


@public.get("/login")
def login(request: Request, token: str = "") -> Response:
    settings: Settings = request.app.state.dashboard_settings
    if settings.dashboard_auth == "none" or settings.token is None:
        return _redirect(PREFIX + "/")
    if not token or not hmac.compare_digest(token.encode(), settings.token.encode()):
        return _page(request, "message.html", status=401, title="Forkert login-link",
                     message="Linket er forkert eller forældet. Bed om et nyt.")
    resp = _redirect(PREFIX + "/")  # Fjerner tokenet fra adresselinjen og historikken.
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    resp.set_cookie(COOKIE, _session_value(settings.token), max_age=COOKIE_MAX_AGE, httponly=True,
                    samesite="lax", secure=https, path="/")
    return resp


# --- Oversigt og zone ----------------------------------------------------------------------


@router.get("/")
def overview(request: Request, conn: Conn) -> HTMLResponse:
    return _page(
        request, "overview.html",
        zones=stock.list_locations(conn),
        soon=stock.get_expiring(conn, days=SOON_DAYS),
        shortage=len(baseline.get_shopping_suggestions(conn)),
    )


@router.get("/zone/{location_id}")
def zone(request: Request, conn: Conn, location_id: int) -> HTMLResponse:
    try:
        loc = stock.resolve_location(conn, location_id)
    except PantryError as e:
        return _page(request, "message.html", status=404, title="Ukendt zone", message=str(e))
    items = stock.list_stock(conn, location=location_id)
    return _page(request, "zone.html", zone=dict(loc), groups=_group_by_category(items),
                 zones=stock.list_locations(conn), count=len(items))


def _item_action(request: Request, conn: sqlite3.Connection, item_id: int, action: Any) -> Response:
    """Fælles for brugt/halvt/flyt/kassér: HTMX får det opdaterede kort, ellers tilbage til zonen."""
    try:
        before = stock.stock_view(conn, item_id)
    except PantryError as e:
        return _page(request, "message.html", status=404, title="Ukendt vare", message=str(e))
    zone_id = conn.execute("SELECT location_id FROM stock_items WHERE id = ?", (item_id,)).fetchone()[0]
    try:
        notice = action()
    except (PantryError, Ambiguous) as e:
        message = str(e) if isinstance(e, PantryError) else "Varen kunne ikke findes entydigt."
        if _htmx(request):
            return _page(request, "_item.html", item=before, zones=stock.list_locations(conn), error=message)
        return _page(request, "message.html", status=400, title="Ikke udført", message=message)
    if not _htmx(request):
        return _redirect(f"{PREFIX}/zone/{zone_id}")
    after = stock.stock_view(conn, item_id)
    if after["status"] != "active" or after["location"] != before["location"]:
        return _page(request, "_item_done.html", item=before, notice=notice)
    return _page(request, "_item.html", item=after, zones=stock.list_locations(conn), notice=notice)


@router.post("/vare/{item_id}/brugt", dependencies=writes)
def item_used(request: Request, conn: Conn, item_id: int) -> Response:
    def act() -> str:
        stock.consume_stock(conn, item_id, "brugt", source=SRC)
        return "Markeret som brugt."
    return _item_action(request, conn, item_id, act)


@router.post("/vare/{item_id}/halvt", dependencies=writes)
def item_half(request: Request, conn: Conn, item_id: int) -> Response:
    def act() -> str:
        result = stock.consume_stock(conn, item_id, "halvt", source=SRC)
        return f"Brugt {num(result['consumed'])}."
    return _item_action(request, conn, item_id, act)


@router.post("/vare/{item_id}/flyt", dependencies=writes)
def item_move(request: Request, conn: Conn, item_id: int, to_location: Annotated[int, Form()]) -> Response:
    def act() -> str:
        stock.move_stock(conn, item_id, to_location, source=SRC)
        return f"Flyttet til {stock.resolve_location(conn, to_location)['name']}."
    return _item_action(request, conn, item_id, act)


@router.post("/vare/{item_id}/kasser", dependencies=writes)
def item_discard(request: Request, conn: Conn, item_id: int, reason: Annotated[str, Form()] = "") -> Response:
    def act() -> str:
        stock.discard_stock(conn, item_id, reason=reason or DISCARD_REASONS[0], source=SRC)
        return "Kasseret."
    return _item_action(request, conn, item_id, act)


# --- Tilføj --------------------------------------------------------------------------------


@router.get("/tilfoej")
def add_form(request: Request, conn: Conn, zone: int | None = None) -> HTMLResponse:
    return _page(request, "add.html", zones=stock.list_locations(conn), form={"location": zone, "unit": "stk",
                                                                              "quantity": "1"})


@router.get("/produkter")
def product_options(request: Request, conn: Conn, name: str = "") -> HTMLResponse:
    """Autoudfyld: `<option>`-elementer til søgefeltets datalist."""
    hits = matching.search_products(conn, name)[:8] if len(name.strip()) >= 2 else []
    return _page(request, "_product_options.html", products=hits)


@router.post("/tilfoej", dependencies=writes)
def add_submit(
    request: Request,
    conn: Conn,
    name: Annotated[str, Form()] = "",
    quantity: Annotated[str, Form()] = "1",
    unit: Annotated[str, Form()] = "stk",
    location: Annotated[str, Form()] = "",
    best_before: Annotated[str, Form()] = "",
    category: Annotated[str, Form()] = "",
    ean: Annotated[str, Form()] = "",
) -> HTMLResponse:
    form = {"name": name, "quantity": quantity, "unit": unit, "location": _int(location), "best_before": best_before,
            "category": category, "ean": ean}
    context: dict[str, Any] = {"zones": stock.list_locations(conn), "form": form}
    try:
        amount = _number(quantity)
        if amount is None:
            raise PantryError("Angiv en mængde.")
        item = {"name": name.strip(), "quantity": amount, "unit": unit.strip() or None, "location": location or None,
                "best_before": best_before or None, "category": category.strip() or None,
                "ean": ean.strip() or None}
        added = stock.add_stock(conn, [item], source=SRC)["items"][0]
    except Ambiguous as e:
        return _page(request, "add.html", **context, candidates=e.candidates,
                     error=f"'{name}' passer på flere varer. Vælg den rigtige:")
    except PantryError as e:
        return _page(request, "add.html", status=400, **context, error=str(e))
    keep = {"location": form["location"], "unit": "stk", "quantity": "1"}
    return _page(request, "add.html", zones=context["zones"], form=keep, added=added)


@router.get("/ean/{ean}")
async def ean_lookup(request: Request, ean: str) -> JSONResponse:
    """Stregkode → `{found, name, brand, category, quantity, unit, location_id, source}`.

    Først lokalt, så Open Food Facts. Databaselåsen holdes ikke under netværkskaldet."""
    if not off.valid_ean(ean):
        return JSONResponse({"found": False, "error": "Ugyldig stregkode."}, status_code=400,
                            headers=SECURITY_HEADERS)
    app = request.app
    async with app.state.db_lock:
        hit = off.find_local(app.state.conn, ean)
    if hit is None:
        settings: Settings = app.state.dashboard_settings
        hit = await anyio.to_thread.run_sync(lambda: off.lookup_ean(ean, enabled=settings.off_lookup))
    if hit is None:
        return JSONResponse({"found": False, "ean": ean}, headers=SECURITY_HEADERS)
    async with app.state.db_lock:
        loc = imports.suggest_location(app.state.conn, hit.get("product_id"), hit.get("category"))
    return JSONResponse({"found": True, "ean": ean, **hit, "location_id": loc["id"]}, headers=SECURITY_HEADERS)


def _int(text: str | None) -> int | None:
    return int(text) if text and text.strip().isdigit() else None


# --- Indkøb --------------------------------------------------------------------------------


@router.get("/indkoeb")
def shopping(request: Request, conn: Conn) -> HTMLResponse:
    suggestions = baseline.get_shopping_suggestions(conn)
    text = "\n".join(f"{s['search_term'] or s['name']}: {num(s['missing'])} {s['unit']}" for s in suggestions)
    return _page(request, "shopping.html", suggestions=suggestions, text=text)


# --- Bekræft -------------------------------------------------------------------------------


@router.get("/bekraeft")
def confirm(request: Request, conn: Conn) -> HTMLResponse:
    pending = meals.get_pending_confirmations(conn)
    return _page(request, "confirm.html", questions=pending["questions"], remaining=pending["remaining"])


def _answer(request: Request, action: Any) -> Response:
    try:
        action()
    except (PantryError, Ambiguous) as e:
        return _page(request, "message.html", status=400, title="Ikke udført", message=str(e),
                     back=PREFIX + "/bekraeft")
    return _redirect(PREFIX + "/bekraeft")


@router.post("/bekraeft/{assumption_id}/ja", dependencies=writes)
def confirm_yes(request: Request, conn: Conn, assumption_id: int) -> Response:
    return _answer(request, lambda: meals.confirm_consumption(conn, assumption_id=assumption_id, source=SRC))


@router.post("/bekraeft/{assumption_id}/maengde", dependencies=writes)
def confirm_amount(request: Request, conn: Conn, assumption_id: int,
                   quantity: Annotated[str, Form()] = "") -> Response:
    def act() -> None:
        amount = _number(quantity)
        if amount is None:
            raise PantryError("Angiv hvor meget, der blev brugt.")
        meals.confirm_consumption(conn, assumption_id=assumption_id, actual_quantity=amount, source=SRC)
    return _answer(request, act)


@router.post("/ret/{meal_id}/ikke-lavet", dependencies=writes)
def meal_not_made(request: Request, conn: Conn, meal_id: int) -> Response:
    return _answer(request, lambda: meals.mark_meal(conn, meal_id, "skipped", source=SRC))


# --- Optælling -----------------------------------------------------------------------------


def _done(text: str) -> list[int]:
    return [int(x) for x in text.split(",") if x.strip().isdigit()]


@router.get("/optaelling")
def count_zones(request: Request, conn: Conn) -> HTMLResponse:
    return _page(request, "count.html", zones=stock.list_locations(conn), zone=None)


@router.get("/optaelling/{location_id}")
def count_next(request: Request, conn: Conn, location_id: int, done: str = "") -> HTMLResponse:
    try:
        loc = stock.resolve_location(conn, location_id)
    except PantryError as e:
        return _page(request, "message.html", status=404, title="Ukendt zone", message=str(e))
    seen = _done(done)
    items = stock.list_stock(conn, location=location_id)
    remaining = [i for i in items if i["id"] not in seen]
    zones = stock.list_locations(conn)
    later = [z for z in zones if z["sort_order"] > loc["sort_order"] or
             (z["sort_order"] == loc["sort_order"] and z["id"] > loc["id"])]
    return _page(request, "count.html", zone=dict(loc), zones=zones, item=remaining[0] if remaining else None,
                 position=len(items) - len(remaining) + 1, total=len(items), done=",".join(map(str, seen)),
                 next_zone=later[0] if later else None)


@router.post("/optaelling/{location_id}/{item_id}", dependencies=writes)
def count_answer(
    request: Request,
    conn: Conn,
    location_id: int,
    item_id: int,
    answer: Annotated[str, Form()],
    quantity: Annotated[str, Form()] = "",
    done: Annotated[str, Form()] = "",
) -> Response:
    try:
        current = stock.stock_view(conn, item_id)
        if answer == "ja":
            target = current["quantity"]
        elif answer == "nej":
            target = 0.0
        else:
            target = _number(quantity)
            if target is None:
                raise PantryError("Angiv mængden, der er tilbage.")
        stock.adjust_stock(conn, item_id, target, source=SRC)
    except (PantryError, Ambiguous) as e:
        return _page(request, "message.html", status=400, title="Ikke udført", message=str(e),
                     back=f"{PREFIX}/optaelling/{location_id}?done={done}")
    seen = ",".join(map(str, [*_done(done), item_id]))
    return _redirect(f"{PREFIX}/optaelling/{location_id}?done={seen}")


# --- Historik ------------------------------------------------------------------------------

EVENT_LABELS = {
    EventType.ADDED: "Tilføjet", EventType.CONSUMED: "Brugt", EventType.MOVED: "Flyttet",
    EventType.ADJUSTED: "Rettet", EventType.DISCARDED: "Kasseret",
}
SOURCE_LABELS = {
    Source.MCP: "Claude", Source.DASHBOARD: "Dashboard", Source.IMPORT: "Import", Source.SCAN: "Scanning",
    Source.ASSUMPTION: "Madplan",
}


@router.get("/historik")
def history(request: Request, conn: Conn) -> HTMLResponse:
    events = conn.execute(
        """SELECT e.id, e.type, e.delta, e.source, e.reason, e.created_at, p.name AS product, s.unit,
                  l.name AS location
           FROM stock_events e JOIN stock_items s ON s.id = e.stock_item_id
           JOIN products p ON p.id = s.product_id JOIN locations l ON l.id = s.location_id
           ORDER BY e.created_at DESC, e.id DESC LIMIT ?""",
        (HISTORY_LIMIT,),
    ).fetchall()
    waste = conn.execute(
        """SELECT substr(e.created_at, 1, 7) AS month, COUNT(*) AS events,
                  group_concat(p.name, ', ') AS products
           FROM stock_events e JOIN stock_items s ON s.id = e.stock_item_id JOIN products p ON p.id = s.product_id
           WHERE e.type = 'discarded' GROUP BY month ORDER BY month DESC LIMIT 12"""
    ).fetchall()
    rows = [{**dict(e), "label": "Bekræftet" if e["reason"] == "bekræftet" else EVENT_LABELS.get(e["type"], e["type"]),
             "source_label": SOURCE_LABELS.get(e["source"], e["source"])} for e in events]
    months = [{**dict(w), "label": f"{meals.MONTHS[int(w['month'][5:7]) - 1]} {w['month'][:4]}"} for w in waste]
    return _page(request, "history.html", events=rows, waste=months)
