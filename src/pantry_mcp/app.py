"""HTTP-transport: FastAPI-app med MCP Streamable HTTP på `/mcp`, `/healthz` og `/api/v1/`.

Adgang: Alt undtagen `/healthz` kræver `Authorization: Bearer $PANTRY_TOKEN`, når et token er sat.
Med OAuth (`PANTRY_OAUTH_PASSWORD` + `PANTRY_PUBLIC_URL`, se `auth.py`) accepteres også et
OAuth-adgangstoken, og OAuth-endpoints og `/.well-known/*` er åbne. Uden token og OAuth må
serveren kun lytte på 127.0.0.1, og så afvises requests, hvis Host-headeren ikke er localhost
(beskyttelse mod DNS rebinding).

Databasen: Der er én SQLite-forbindelse, og SDK'et kører synkrone tools i worker-tråde. To
tråde på samme forbindelse kan blande transaktioner sammen (en `BEGIN` midt i en andens
transaktion, eller læsning af data, som en `dry_run` ruller tilbage). Derfor serialiseres al
adgang til forbindelsen med én lås: MCP-kald via `serialize_db_access`, REST via `db_conn`.
"""

import json
import logging
import math
import os
import sqlite3
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

import anyio
import uvicorn
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pantry_mcp import webapp
from pantry_mcp.auth import PantryOAuthProvider, bearer_ok, build_oauth
from pantry_mcp.config import Settings
from pantry_mcp.domain import error
from pantry_mcp.server import build_server

log = logging.getLogger("pantry_mcp.app")

LOOPBACK = "127.0.0.1"
OPEN_PATHS = frozenset({"/healthz"})
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})
DB_METHODS = frozenset({"tools/call", "resources/read", "prompts/get"})

class UnsafeConfig(ValueError):
    """Konfigurationen ville eksponere serveren uden adgangskontrol."""


def check_settings(settings: Settings) -> None:
    if (settings.oauth_password is None) != (settings.public_url is None):
        raise UnsafeConfig("OAuth kræver både PANTRY_OAUTH_PASSWORD og PANTRY_PUBLIC_URL. Sæt begge eller ingen.")
    if settings.public_url is not None:
        url = urlsplit(settings.public_url)
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", LOOPBACK)):
            raise UnsafeConfig(f"PANTRY_PUBLIC_URL skal bruge https, fx https://pantry.<tailnet>.ts.net, ikke {url.scheme}://.")
        if url.path not in ("", "/") or url.query or url.fragment:
            raise UnsafeConfig("PANTRY_PUBLIC_URL må kun være scheme og host, fx https://pantry.<tailnet>.ts.net.")
    if settings.token is None and not settings.oauth_enabled and settings.host != LOOPBACK:
        raise UnsafeConfig(
            f"PANTRY_TOKEN er ikke sat, og PANTRY_HOST er {settings.host!r}. Uden token må serveren "
            f"kun lytte på {LOOPBACK}. Sæt PANTRY_TOKEN eller PANTRY_HOST={LOOPBACK}."
        )
    webapp.check_settings(settings)


# --- Logging -----------------------------------------------------------------------------


class JsonFormatter(logging.Formatter):
    """Én JSON-linje pr. logpost. Ekstra felter gives som `extra={"fields": {...}}`."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


def configure_logging(stream: TextIO, level: int = logging.INFO) -> None:
    """Strukturerede logs. stdout i servermode; stderr i stdio-mode, hvor stdout er protokollen."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # SDK'et logger fejlbeskeder fra tools på INFO, og de kan indeholde varenavne.
    logging.getLogger("mcp.server.mcpserver").setLevel(max(level, logging.WARNING))


# --- Databaselås ---------------------------------------------------------------------------


def serialize_db_access(server: MCPServer, lock: anyio.Lock) -> None:
    """Lad MCP-kald, der kan røre databasen, køre ét ad gangen på tværs af alle sessioner."""

    async def middleware(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        if ctx.method not in DB_METHODS:
            return await call_next(ctx)
        async with lock:
            return await call_next(ctx)

    server.middleware.append(middleware)


async def db_conn(request: Request) -> AsyncIterator[sqlite3.Connection]:
    """FastAPI-dependency til `/api/v1`: forbindelsen, mens databaselåsen holdes."""
    async with request.app.state.db_lock:
        yield request.app.state.conn


# --- Adgangskontrol og requestlog ----------------------------------------------------------


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def _hostname(host: str) -> str:
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0]


class AccessGuard:
    """Ren ASGI-middleware (ingen buffering, så SSE-streams virker)."""

    def __init__(self, app: ASGIApp, token: str | None, oauth: PantryOAuthProvider | None = None) -> None:
        self.app = app
        self.token = token or None
        self.oauth = oauth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        # Appen håndhæver selv PANTRY_APP_AUTH (se pantry_mcp.webapp).
        if (scope["type"] != "http" or path in OPEN_PATHS or webapp.is_app_path(path)
                or (self.oauth is not None and self.oauth.is_open(path))):
            await self.app(scope, receive, send)
            return
        if self.token is not None or self.oauth is not None:
            if not await self._authorized(_header(scope, b"authorization")):
                challenge = self.oauth.www_authenticate if self.oauth is not None else "Bearer"
                await _reject(send, 401, "unauthorized", {"www-authenticate": challenge})
                return
        elif not self._local(scope):
            await _reject(send, 403, "forbidden")
            return
        await self.app(scope, receive, send)

    async def _authorized(self, header: str | None) -> bool:
        return await bearer_ok(header, self.token, self.oauth)

    @staticmethod
    def _local(scope: Scope) -> bool:
        host = _header(scope, b"host")
        if host is None or _hostname(host) not in LOCAL_HOSTS:
            return False
        origin = _header(scope, b"origin")
        if origin is None:
            return True
        scheme, _, rest = origin.partition("://")
        return scheme in ("http", "https") and _hostname(rest) in LOCAL_HOSTS


async def _reject(send: Send, status: int, error: str, headers: dict[str, str] | None = None) -> None:
    body = json.dumps({"error": error}).encode()
    raw = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    raw += [(k.encode(), v.encode()) for k, v in (headers or {}).items()]
    await send({"type": "http.response.start", "status": status, "headers": raw})
    await send({"type": "http.response.body", "body": body})


class RequestLog:
    """Én logpost pr. request. Logger rutens skabelon, aldrig query eller konkrete stier."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500
        start = time.perf_counter()

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            route = scope.get("route")
            fields = {
                "method": scope["method"],
                "route": getattr(route, "path", None) or ("/mcp" if scope["path"] == "/mcp" else "-"),
                "status": status,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            }
            if scope["path"] not in OPEN_PATHS:
                log.info("request", extra={"fields": fields})


class SecurityHeaders:
    """Appens sikkerhedsheaders på alle svar, også FastAPI's egne fejlsvar, /static og /healthz. En header,
    som svaret selv har sat (fx OAuth-sidernes strengere CSP), bliver stående."""

    # /static skal kunne caches. Appens sider sætter selv no-store.
    HEADERS = {k: v for k, v in webapp.SECURITY_HEADERS.items() if k != "Cache-Control"}

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self.HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


# --- App -----------------------------------------------------------------------------------


async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422-svar, men med nan og inf som tekst. JSON kan ikke bære dem, så standardsvaret giver 500."""
    detail = jsonable_encoder(exc.errors(), custom_encoder={float: lambda x: x if math.isfinite(x) else str(x)})
    return JSONResponse({"detail": detail}, status_code=422)


async def too_large(request: Request, _: Exception) -> Response:
    """Et heltal ud over SQLite's eller datoernes grænser (fx /api/v1/stock/99999999999999999999) er en fejl
    i forespørgslen, ikke på serveren."""
    message = "Et af tallene i forespørgslen er for stort."
    if webapp.is_app_path(request.url.path):
        return webapp.message_page(request, 400, "Ugyldigt tal", message)
    return JSONResponse(error(message), status_code=400)


def create_app(settings: Settings) -> FastAPI:
    check_settings(settings)
    server, ctx = build_server(settings)
    db_lock = anyio.Lock()
    serialize_db_access(server, db_lock)
    oauth = build_oauth(settings, ctx.conn, db_lock)
    # Host/Origin-tjekket ligger i AccessGuard (kun relevant uden token); SDK'ets egen
    # variant ville afvise Host-headeren fra en reverse proxy som Tailscale Serve.
    mcp_app = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with server.session_manager.run():
            log.info("started", extra={"fields": {"auth": settings.token is not None, "oauth": oauth is not None}})
            try:
                yield
            finally:
                ctx.conn.close()

    app = FastAPI(title="Pantry MCP", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.conn = ctx.conn
    app.state.db_lock = db_lock
    app.state.mcp_server = server

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        async with db_lock:
            version = ctx.conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        return {"status": "ok", "schema_version": version}

    from pantry_mcp.api import router as api_v1  # api.py importerer db_conn herfra

    app.include_router(api_v1)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(OverflowError, too_large)
    if oauth is not None:
        app.router.routes.extend(oauth.routes())
    app.state.oauth = oauth
    webapp.mount(app, settings)
    app.mount("/", mcp_app)  # Sidst: FastAPI-ruterne vinder; MCP-appen ejer `/mcp`.
    app.add_middleware(AccessGuard, token=settings.token, oauth=oauth)
    app.add_middleware(RequestLog)
    app.add_middleware(SecurityHeaders)
    return app


def run(settings: Settings) -> None:
    configure_logging(sys.stdout)
    try:
        check_settings(settings)
    except UnsafeConfig as e:
        log.error(str(e))
        raise SystemExit(f"pantry-mcp serve: {e}") from None
    try:
        app = create_app(settings)
    except (sqlite3.OperationalError, PermissionError):
        target = _unwritable(settings.db_path)
        if target is None:
            raise
        message = f"Pantry kan ikke skrive i {target}."
        if hasattr(os, "getuid"):
            message += (f" Pantry kører som uid {os.getuid()}. Er det en bind-mount i Docker, så giv mappen på værten "
                        f"samme ejer (chown -R {os.getuid()} <mappen>), eller brug et named volume.")
        log.error(message)
        raise SystemExit(f"pantry-mcp serve: {message}") from None
    uvicorn.run(app, host=settings.host, port=settings.port, log_config=None, access_log=False)


def _unwritable(db_path: Path) -> Path | None:
    """Databasen eller den nærmeste mappe, der findes, hvis Pantry ikke må skrive i den."""
    folder = next(p for p in db_path.parents if p.exists())
    for target in (db_path, folder):
        if target.exists() and not os.access(target, os.W_OK):
            return target
    return None
