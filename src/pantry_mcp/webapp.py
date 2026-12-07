"""Pantry-appen: server-renderet Jinja2 med HTMX, mobil først. Kan lægges på hjemmeskærmen.

Appen er et tyndt lag over `pantry_mcp.services`: hver side kalder services direkte, og alle
skrivninger bruger `source="app"`. Historikken læser hændelsesloggen via `services.history`.

Adgang (`PANTRY_APP_AUTH`):
- `token` (standard): samme regler som API'et. Bearer med `PANTRY_TOKEN` eller et OAuth-adgangstoken,
  eller cookien fra `/app/login`. Login sker med linket `/app/login?token=…` eller, når OAuth er slået
  til, med OAuth-adgangskoden i formularen på `/app/login` (samme spærring som OAuth-login). Uden
  både token og OAuth gælder samme regel som for API'et: kun localhost.
- `none`: åbent. Kun tilladt, når serveren lytter på 127.0.0.1 bag en proxy (Tailscale Serve), så
  adgangen til tailnettet er adgangskontrollen.

Cookien er en HMAC af `PANTRY_TOKEN` med nøglen fra `auth.app_session_key`, så den hverken indeholder
tokenet eller adgangskoden. Et nyt token eller `pantry-mcp revoke-all` (ny nøgle) logger alle ud.

CSRF: alle POST, også login-formularen, kræver en `Origin` (eller `Referer`) fra samme vært. Cookien
er desuden `HttpOnly` og `SameSite=Lax`. Siderne må ikke vises i en frame.
"""

import hashlib
import hmac
import math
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

from pantry_mcp import __version__, auth
from pantry_mcp.auth import PantryOAuthProvider, bearer_ok
from pantry_mcp.config import Settings
from pantry_mcp.domain import Ambiguous, EventType, PantryError, Source
from pantry_mcp.services import baseline, history, imports, matching, meals, off, starter, stock

PREFIX = "/app"
LOGIN = PREFIX + "/login"
STATIC = "/static"
AUTH_MODES = ("token", "none")
LOOPBACK = "127.0.0.1"
COOKIE = "pantry_app"
COOKIE_MAX_AGE = 400 * 24 * 3600  # browsere giver højst 400 dage
SOON_DAYS = 3
HISTORY_LIMIT = 100
DISCARD_REASONS = ("Udløbet", "Blev dårlig", "For meget")
UNITS = ("stk", "pakke", "portion", "g", "kg", "ml", "dl", "l")
NEW_ITEM = {"unit": "stk", "quantity": "1"}
SRC = Source.APP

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


def is_app_path(path: str) -> bool:
    """Stier, appen selv beskytter. `AccessGuard` lader dem passere."""
    return path in ("/", PREFIX) or path.startswith(PREFIX + "/") or path.startswith(STATIC + "/")


def check_settings(settings: Settings) -> None:
    from pantry_mcp.app import UnsafeConfig  # app importerer dette modul

    if settings.app_auth not in AUTH_MODES:
        raise UnsafeConfig(
            f"PANTRY_APP_AUTH er {settings.app_auth!r}. Brug en af: {', '.join(AUTH_MODES)}."
        )
    if settings.app_auth == "none" and settings.host != LOOPBACK:
        raise UnsafeConfig(
            f"PANTRY_APP_AUTH=none kræver PANTRY_HOST={LOOPBACK} bag en proxy som Tailscale Serve; "
            f"ellers er appen åben for alle, der kan nå {settings.host}."
        )
    if settings.app_auth == "none" and settings.public_url is not None:
        raise UnsafeConfig(
            f"PANTRY_APP_AUTH=none kan ikke bruges, når PANTRY_PUBLIC_URL er sat ({settings.public_url}): så er "
            "appen åben for hele internettet. Sæt PANTRY_APP_AUTH=token (standard), og log ind på /app/login "
            "med PANTRY_OAUTH_PASSWORD."
        )


def mount(app: FastAPI, settings: Settings) -> None:
    """Montér appen og /static. Kaldes før MCP-appen monteres på `/`, og efter `app.state.oauth` er sat."""
    app.state.app_settings = settings
    app.include_router(public)
    app.include_router(router)
    app.mount(STATIC, StaticFiles(directory=PACKAGE / "static"), name="static")
    app.add_exception_handler(_Denied, _denied)


# --- Adgang og CSRF ------------------------------------------------------------------------


class _Denied(Exception):
    def __init__(self, status: int, title: str, message: str, login: str | None = None):
        self.status, self.title, self.message, self.login = status, title, message, login


def _settings(request: Request) -> Settings:
    return request.app.state.app_settings


def _oauth(request: Request) -> PantryOAuthProvider | None:
    return request.app.state.oauth


def _open(request: Request) -> bool:
    """Ingen login: `none`, eller hverken token eller OAuth (så gælder localhost-reglen i stedet)."""
    return _settings(request).app_auth == "none" or (_settings(request).token is None and _oauth(request) is None)


async def _session_value(request: Request) -> str:
    """Cookiens værdi: HMAC af tokenet med appens nøgle. Nyt token eller ny nøgle logger alle ud."""
    async with request.app.state.db_lock:
        key = auth.app_session_key(request.app.state.conn)
    token = _settings(request).token or ""
    return hmac.new(key, b"pantry-app-v1|" + token.encode(), hashlib.sha256).hexdigest()


async def _session_ok(request: Request) -> bool:
    cookie = request.cookies.get(COOKIE)
    return bool(cookie) and hmac.compare_digest(cookie.encode(), (await _session_value(request)).encode())


def _login_hint(request: Request) -> str:
    if _oauth(request) is not None:
        return "Log ind med Pantrys adgangskode."
    return "Åbn login-linket (/app/login?token=…) på denne enhed én gang. Linket får du af den, der har sat Pantry op."


async def require_access(request: Request) -> None:
    settings = _settings(request)
    if settings.app_auth == "none":
        return
    if settings.token is None and _oauth(request) is None:
        from pantry_mcp.app import AccessGuard  # app importerer dette modul

        if not AccessGuard._local(request.scope):
            raise _Denied(403, "Ingen adgang", "Uden PANTRY_TOKEN og OAuth kan appen kun åbnes på serveren selv.")
        return
    if await bearer_ok(request.headers.get("authorization"), settings.token, _oauth(request)):
        return
    if await _session_ok(request):
        return
    raise _Denied(401, "Log ind", _login_hint(request), login=LOGIN if _oauth(request) is not None else None)


async def same_origin(request: Request) -> None:
    """CSRF-værn: en POST skal komme fra en side på samme vært."""
    origin = request.headers.get("origin") or request.headers.get("referer")
    hosts = {h for h in (request.headers.get("host"), request.headers.get("x-forwarded-host")) if h}
    netloc = urlsplit(origin).netloc if origin and origin != "null" else ""
    if not netloc or netloc not in hosts:
        raise _Denied(403, "Afvist", "Handlingen kom ikke fra appen selv og er ikke udført.")


async def _denied(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, _Denied)
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
    return _page(request, "message.html", status=exc.status, headers=headers, title=exc.title, message=exc.message,
                 login=exc.login, bare=True)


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


# Ikoner: én stregtykkelse, tegnet i et 24 × 24-felt. `icon("box")` i skabelonerne.
ICONS = {
    "box": "M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3z M4 7.5l8 4.5 8-4.5 M12 12v9",
    "bag": "M5 8h14l-1 12H6L5 8z M9 8V6a3 3 0 0 1 6 0v2",
    "plus": "M12 5v14 M5 12h14",
    "minus": "M5 12h14",
    "ask": "M4 5h16v11H11l-4 4v-4H4V5z M9 10.5l2 2 4-4",
    "tally": "M6 5v14 M10 5v14 M14 5v14 M18 5v14 M3 16L21 8",
    "back": "M15 5l-7 7 7 7",
    "next": "M9 5l7 7-7 7",
    "more": "M4.7 11.2h1.6v1.6H4.7z M11.2 11.2h1.6v1.6h-1.6z M17.7 11.2h1.6v1.6h-1.6z",
    "close": "M6 6l12 12 M18 6L6 18",
    "barcode": "M4 6v12 M7 6v12 M10 6v9 M13 6v12 M16 6v9 M20 6v12",
    "torch": "M13 3L6 13h5l-1 8 7-10h-5l1-8z",
    "check": "M5 12.5l4.5 4.5L19 7.5",
    "clock": "M12 7v5l3 2 M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z",
    "help": "M4 4h16v16H4V4z M12 17v-5 M12 8h.01",
    "copy": "M9 9h11v11H9V9z M15 9V4H4v11h5",
    "share": "M12 15V4 M8 7.5L12 4l4 3.5 M7 11H5v9h14v-9h-2",
    "menu": "M11.2 4.7h1.6v1.6h-1.6z M11.2 11.2h1.6v1.6h-1.6z M11.2 17.7h1.6v1.6h-1.6z",
}


_ICON_MACRO = templates.env.from_string(
    '{% macro icon(name, size=22) %}<svg class="ico" viewBox="0 0 24 24" width="{{ size }}" height="{{ size }}" '
    'aria-hidden="true"><path d="{{ paths[name] }}"/></svg>{% endmacro %}',
    globals={"paths": ICONS},
)

templates.env.filters["num"] = num
templates.env.filters["short_date"] = short_date
templates.env.globals.update(freshness=freshness, icon=_ICON_MACRO.module.icon,
                             version=__version__, units=UNITS, discard_reasons=DISCARD_REASONS)


def _page(request: Request, template: str, *, status: int = 200, headers: dict[str, str] | None = None,
          **context: Any) -> HTMLResponse:
    context.setdefault("kiosk", request.query_params.get("kiosk") == "1")
    context.setdefault("bare", False)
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
        number = float(text.strip().replace(",", "."))
        if math.isfinite(number):
            return number
    except ValueError:
        pass
    raise PantryError(f"'{text}' er ikke et tal.")


def _group_by_category(items: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault(item["category"] or "", []).append(item)
    return [(name or "Uden kategori", groups[name]) for name in sorted(groups, key=lambda c: (c == "", c.casefold()))]


# --- Login ---------------------------------------------------------------------------------


@public.get("/")
@public.get(PREFIX)
def root() -> RedirectResponse:
    return _redirect(PREFIX + "/")


@public.get(LOGIN)
async def login(request: Request, token: str = "") -> Response:
    """`?token=` er login-linket. Uden token: formularen, når OAuth er slået til."""
    if _open(request):
        return _redirect(PREFIX + "/")
    if token:
        expected = _settings(request).token
        if expected is None or not hmac.compare_digest(token.encode(), expected.encode()):
            return _page(request, "message.html", status=401, title="Forkert login-link",
                         message="Linket er forkert eller forældet. Bed om et nyt.", bare=True)
        return await _logged_in(request)
    if _oauth(request) is not None:
        return _page(request, "login.html", bare=True)
    return _page(request, "message.html", status=401, title="Log ind", message=_login_hint(request),
                 bare=True)


@public.post(LOGIN, dependencies=writes)
async def login_password(request: Request, password: Annotated[str, Form()] = "") -> Response:
    """Formularen: OAuth-adgangskoden. Deler spærringen efter forkerte forsøg med OAuth-login."""
    oauth = _oauth(request)
    if _open(request) or oauth is None:
        return _redirect(LOGIN)
    check = await oauth.check_password(password, request)
    del password
    if check == "locked":
        return _page(request, "login.html", status=429, error=auth.LOCKED_MESSAGE, bare=True)
    if check == "wrong":
        return _page(request, "login.html", status=401, error=auth.WRONG_MESSAGE, bare=True)
    return await _logged_in(request)


async def _logged_in(request: Request) -> Response:
    resp = _redirect(PREFIX + "/")  # Fjerner tokenet fra adresselinjen og historikken.
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    resp.set_cookie(COOKIE, await _session_value(request), max_age=COOKIE_MAX_AGE, httponly=True,
                    samesite="lax", secure=https, path=PREFIX)
    return resp


# --- Oversigt og zone ----------------------------------------------------------------------


@router.get("/")
def overview(request: Request, conn: Conn) -> HTMLResponse:
    return _page(
        request, "overview.html",
        zones=stock.list_locations(conn),
        soon=stock.get_expiring(conn, days=SOON_DAYS),
        shortage=len(baseline.get_shopping_suggestions(conn)),
        pending=_pending_count(conn),
        focus_kinds=starter.focus_zones(starter.get_focus(conn)),
    )


def _pending_count(conn: sqlite3.Connection) -> int:
    pending = meals.get_pending_confirmations(conn)
    return len(pending["questions"]) + pending["remaining"]


@router.get("/velkommen")
def welcome(request: Request, conn: Conn) -> HTMLResponse:
    """Introduktionen. `boot.js` sender første besøg hertil; den kan altid åbnes igen fra oversigten."""
    return _page(request, "welcome.html", bare=True, **_focus_choice(conn))


@router.get("/zone/{location_id}")
def zone(request: Request, conn: Conn, location_id: int) -> HTMLResponse:
    try:
        loc = stock.resolve_location(conn, location_id)
    except PantryError as e:
        return _page(request, "message.html", status=404, title="Ukendt zone", message=str(e))
    items = stock.list_stock(conn, location=location_id)
    return _page(request, "zone.html", zone=dict(loc), groups=_group_by_category(items),
                 zones=stock.list_locations(conn), count=len(items))


@router.get("/vare/{item_id}")
def item_page(request: Request, conn: Conn, item_id: int) -> HTMLResponse:
    """Alle handlinger for én vare. Med JavaScript henter appen siden og viser den som et ark."""
    try:
        item = stock.stock_view(conn, item_id)
    except PantryError as e:
        return _page(request, "message.html", status=404, title="Ukendt vare", message=str(e))
    if item["status"] != "active":
        return _page(request, "message.html", status=404, title="Ikke på lager",
                     message=f"{item['product']} er ikke længere på lager.", back=PREFIX + "/")
    zone_id = conn.execute("SELECT location_id FROM stock_items WHERE id = ?", (item_id,)).fetchone()[0]
    return _page(request, "item.html", item=item, zone_id=zone_id, zones=stock.list_locations(conn))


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
    return _page(request, "add.html", zones=stock.list_locations(conn), form={**NEW_ITEM, "location": zone})


@router.get("/produkter")
def product_options(request: Request, conn: Conn, name: str = "") -> HTMLResponse:
    """Autoudfyld: `<option>`-elementer til søgefeltets datalist."""
    hits = matching.search_products(conn, name)[:8] if len(name.strip()) >= 2 else []
    return _page(request, "_product_options.html", products=hits)


def _add_form(name: str, quantity: str, unit: str, location: str, best_before: str, category: str,
              ean: str) -> dict[str, Any]:
    return {"name": name, "quantity": quantity, "unit": unit, "location": _int(location), "best_before": best_before,
            "category": category, "ean": ean}


def _add(conn: sqlite3.Connection, form: dict[str, Any], location: str) -> dict[str, Any]:
    """Læg formularens vare på lager. Rejser `PantryError` eller `Ambiguous`, som siden viser."""
    amount = _number(form["quantity"])
    if amount is None:
        raise PantryError("Angiv en mængde.")
    item = {"name": form["name"].strip(), "quantity": amount, "unit": form["unit"].strip() or None,
            "location": location or None, "best_before": form["best_before"] or None,
            "category": form["category"].strip() or None, "ean": form["ean"].strip() or None}
    return stock.add_stock(conn, [item], source=SRC)["items"][0]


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
    form = _add_form(name, quantity, unit, location, best_before, category, ean)
    context: dict[str, Any] = {"zones": stock.list_locations(conn), "form": form}
    try:
        added = _add(conn, form, location)
    except Ambiguous as e:
        return _page(request, "add.html", **context, candidates=e.candidates,
                     error=f"'{name}' passer på flere varer. Vælg den rigtige:")
    except PantryError as e:
        return _page(request, "add.html", status=400, **context, error=str(e))
    return _page(request, "add.html", zones=context["zones"], form={**NEW_ITEM, "location": form["location"]},
                 added=added)


# --- Pak en levering ud ---------------------------------------------------------------------
# Flere varer i træk. Forløbet har ingen tilstand på serveren: id'erne på det, der er lagt på
# plads, følger med i adressen (`varer=3,4,7`), ligesom `done` i optællingen.


def _views(conn: sqlite3.Connection, ids: list[int]) -> list[dict[str, Any]]:
    views = []
    for item_id in ids:
        try:
            views.append(stock.stock_view(conn, item_id))
        except PantryError:
            continue
    return views


def _location_id(conn: sqlite3.Connection, item_id: int) -> int | None:
    row = conn.execute("SELECT location_id FROM stock_items WHERE id = ?", (item_id,)).fetchone()
    return row[0] if row else None


def _unpack_step(request: Request, conn: sqlite3.Connection, ids: list[int], *, form: dict[str, Any] | None = None,
                 status: int = 200, **context: Any) -> HTMLResponse:
    last = _views(conn, ids[-1:])
    if form is None:  # næste vare foreslås i samme zone som den forrige
        form = {**NEW_ITEM, "location": _location_id(conn, ids[-1]) if ids else None}
    return _page(request, "unpack.html", status=status, step="item", zones=stock.list_locations(conn), form=form,
                 varer=",".join(map(str, ids)), count=len(ids), last=last[0] if last else None, **context)


@router.get("/udpak")
def unpack_start(request: Request) -> HTMLResponse:
    return _page(request, "unpack.html", step="start")


@router.get("/udpak/vare")
def unpack_item(request: Request, conn: Conn, varer: str = "") -> HTMLResponse:
    return _unpack_step(request, conn, _done(varer))


@router.post("/udpak/vare", dependencies=writes)
def unpack_add(
    request: Request,
    conn: Conn,
    name: Annotated[str, Form()] = "",
    quantity: Annotated[str, Form()] = "1",
    unit: Annotated[str, Form()] = "stk",
    location: Annotated[str, Form()] = "",
    best_before: Annotated[str, Form()] = "",
    category: Annotated[str, Form()] = "",
    ean: Annotated[str, Form()] = "",
    varer: Annotated[str, Form()] = "",
) -> Response:
    form = _add_form(name, quantity, unit, location, best_before, category, ean)
    ids = _done(varer)
    try:
        added = _add(conn, form, location)
    except Ambiguous as e:
        return _unpack_step(request, conn, ids, form=form, candidates=e.candidates,
                            error=f"'{name}' passer på flere varer. Vælg den rigtige:")
    except PantryError as e:
        return _unpack_step(request, conn, ids, form=form, status=400, error=str(e))
    return _redirect(f"{PREFIX}/udpak/vare?varer={','.join(map(str, [*ids, added['id']]))}")


@router.get("/udpak/faerdig")
def unpack_done(request: Request, conn: Conn, varer: str = "") -> HTMLResponse:
    """Opsummeringen: hvad der blev lagt hvor."""
    items = _views(conn, _done(varer))
    by_zone: dict[str, list[dict[str, Any]]] = {}
    order = {z["name"]: n for n, z in enumerate(stock.list_locations(conn))}
    for item in sorted(items, key=lambda i: order.get(i["location"], 0)):
        by_zone.setdefault(item["location"], []).append(item)
    return _page(request, "unpack.html", step="done", by_zone=by_zone, count=len(items))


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
        settings: Settings = app.state.app_settings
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


# --- Kom i gang: fokus og startpakke -------------------------------------------------------
# Fokus vælges på introduktionens sidste side eller på /fokus. Startpakken tilbyder kun zonetyper i
# fokus, men lægger alt det på lager, der er sat flueben ved.


def _focus_choice(conn: sqlite3.Connection) -> dict[str, Any]:
    """Valgene til `_focus.html`. Uden gemt valg er "fryser og faste varer" valgt på forhånd."""
    return {"focus": starter.get_focus(conn) or starter.Focus.STAPLES, "focus_labels": starter.FOCUS_LABELS}


@router.get("/fokus")
def focus_page(request: Request, conn: Conn) -> HTMLResponse:
    return _page(request, "focus.html", **_focus_choice(conn))


@router.post("/fokus", dependencies=writes)
def focus_submit(request: Request, conn: Conn, focus: Annotated[str, Form()] = "") -> Response:
    try:
        starter.set_focus(conn, focus)
    except PantryError as e:
        return _page(request, "message.html", status=400, title="Ikke gemt", message=str(e), back=PREFIX + "/fokus")
    return _redirect(PREFIX + "/startpakke")


def _starter_page(request: Request, conn: sqlite3.Connection, *, status: int = 200, **context: Any) -> HTMLResponse:
    focus = starter.get_focus(conn)
    return _page(request, "starter.html", status=status, focus_label=starter.FOCUS_LABELS.get(focus), **context)


@router.get("/startpakke")
def starter_offer(request: Request, conn: Conn) -> HTMLResponse:
    return _starter_page(request, conn, offer=starter.offer(conn))


@router.post("/startpakke", dependencies=writes)
def starter_apply(request: Request, conn: Conn, vare: Annotated[list[str] | None, Form()] = None) -> HTMLResponse:
    try:
        result = starter.apply(conn, vare or [], source=SRC)
    except PantryError as e:
        return _starter_page(request, conn, status=400, offer=starter.offer(conn), error=str(e))
    ambiguous = [i["name"] for i in result["items"] if i["status"] == "ambiguous"]
    return _starter_page(request, conn, result=result["counts"], ambiguous=ambiguous)


# --- Historik ------------------------------------------------------------------------------

EVENT_LABELS = {
    EventType.ADDED: "Tilføjet", EventType.CONSUMED: "Brugt", EventType.MOVED: "Flyttet",
    EventType.ADJUSTED: "Rettet", EventType.DISCARDED: "Kasseret",
}
SOURCE_LABELS = {
    Source.MCP: "Assistenten", Source.APP: "Appen", Source.IMPORT: "Import", Source.SCAN: "Scanning",
    Source.ASSUMPTION: "Madplan",
}


@router.get("/historik")
def history_page(request: Request, conn: Conn) -> HTMLResponse:
    events = history.list_events(conn, limit=HISTORY_LIMIT)["events"]
    waste = history.waste_by_month(conn)
    rows = [{**e, "label": "Bekræftet" if e["reason"] == "bekræftet" else EVENT_LABELS.get(e["type"], e["type"]),
             "source_label": SOURCE_LABELS.get(e["source"], e["source"])} for e in events]
    months = [{**w, "label": f"{meals.MONTHS[int(w['month'][5:7]) - 1]} {w['month'][:4]}"} for w in waste]
    return _page(request, "history.html", events=rows, waste=months)
