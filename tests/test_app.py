import dataclasses
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager

import anyio
import httpx2
import pytest
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from pantry_mcp import app as app_module
from pantry_mcp.app import JsonFormatter, UnsafeConfig, check_settings, create_app
from pantry_mcp.cli import build_parser
from pantry_mcp.config import PasswordHash

BASE = "http://127.0.0.1:8000"
PUBLIC = "https://pantry.example.ts.net"
STRONG = "et-langt-og-tilfaeldigt-token"


@asynccontextmanager
async def running(settings):
    """App med kørende lifespan (session manager) og en httpx2-klient mod den via ASGI."""
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=application), base_url=BASE) as http:
            yield application, http


def mcp_client(application, token: str | None) -> Client:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=application), headers=headers)
    return Client(streamable_http_client(f"{BASE}/mcp", http_client=http))


async def test_healthz_is_open_and_reports_schema_version(settings):
    async with running(settings) as (application, http):
        resp = await http.get("/healthz")
        expected = application.state.conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "schema_version": expected}
    assert expected >= 1


@pytest.mark.parametrize("path", ["/mcp", "/api/v1/", "/api/v1/stock", "/docs", "/andet"])
@pytest.mark.parametrize("header", [None, "Bearer forkert", "Basic test-token", "test-token", "Bearer "])
async def test_everything_but_healthz_requires_the_token(settings, path, header):
    async with running(settings) as (_, http):
        resp = await http.post(path, headers={"Authorization": header} if header else {})
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


async def test_valid_token_passes_the_guard(settings):
    async with running(settings) as (_, http):
        resp = await http.get("/api/v1/findes-ikke", headers={"Authorization": "bearer test-token"})
    assert resp.status_code == 404


async def test_mcp_client_with_token_lists_the_registered_tools(settings):
    async with running(settings) as (application, _):
        expected = sorted(t.name for t in await application.state.mcp_server.list_tools())
        async with mcp_client(application, "test-token") as client:
            listed = await client.list_tools()
    assert sorted(t.name for t in listed.tools) == expected


async def test_mcp_client_without_token_is_refused(settings):
    async with running(settings) as (application, _):
        with pytest.raises((MCPError, ExceptionGroup)) as excinfo:
            async with mcp_client(application, None) as client:
                await client.list_tools()
    err = excinfo.value
    while isinstance(err, ExceptionGroup):
        err = err.exceptions[0]
    assert isinstance(err, MCPError)


async def test_tool_calls_are_serialized_on_the_shared_connection(settings):
    """To samtidige kald må aldrig være inde i databasen på samme tid."""
    active, peak = 0, 0
    guard = threading.Lock()

    async with running(settings) as (application, _):
        conn = application.state.conn

        def probe(n: int) -> dict:
            """Testværktøj: åbner en transaktion på den delte forbindelse."""
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            conn.execute("BEGIN IMMEDIATE")
            time.sleep(0.05)
            conn.execute("COMMIT")
            with guard:
                active -= 1
            return {"n": n}

        application.state.mcp_server.add_tool(probe)
        async with mcp_client(application, "test-token") as client:
            results = []

            async def call(n: int) -> None:
                results.append(await client.call_tool("probe", {"n": n}))

            async with anyio.create_task_group() as tg:
                for n in range(4):
                    tg.start_soon(call, n)

    assert peak == 1
    assert len(results) == 4
    assert not any(r.is_error for r in results)


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0", "::", "192.168.1.10", "localhost"])
def test_a_password_alone_needs_a_token_or_a_public_url(settings, host, monkeypatch):
    """Med en adgangskode i miljøet laver serveren ikke selv et token, og uden OAuth kan intet logge ind på /mcp."""
    unsafe = dataclasses.replace(settings, token=None, host=host, oauth_password=PasswordHash.from_plain(STRONG))
    monkeypatch.setattr(app_module.uvicorn, "run", lambda *a, **k: pytest.fail("serveren startede"))
    with pytest.raises(UnsafeConfig, match="PANTRY_TOKEN"):
        check_settings(unsafe)
    with pytest.raises(UnsafeConfig):
        create_app(unsafe)
    with pytest.raises(SystemExit, match="PANTRY_TOKEN"):
        app_module.run(unsafe)


def test_a_strong_token_is_accepted_on_every_interface(settings):
    check_settings(dataclasses.replace(settings, token=STRONG, host="0.0.0.0"))


@pytest.mark.parametrize("overrides", [
    {"token": "change-me", "host": "0.0.0.0"},
    {"token": "a", "host": "0.0.0.0"},
    {"token": "a" * 15, "host": "192.168.1.10"},
    {"token": "change-me", "oauth_password": PasswordHash.from_plain(STRONG), "public_url": PUBLIC},
])
def test_a_weak_token_is_refused_when_others_can_reach_the_server(settings, overrides):
    with pytest.raises(UnsafeConfig, match="PANTRY_TOKEN"):
        check_settings(dataclasses.replace(settings, **overrides))


@pytest.mark.parametrize("password", ["change-me", "x", "a" * 15])
def test_a_weak_password_is_refused_when_the_server_is_public(settings, password):
    public = dataclasses.replace(settings, token=STRONG, oauth_password=PasswordHash.from_plain(password),
                                 public_url=PUBLIC)
    with pytest.raises(UnsafeConfig, match="PANTRY_OAUTH_PASSWORD"):
        check_settings(public)


@pytest.mark.parametrize("overrides", [
    {"token": "a", "host": "127.0.0.1"},
    {"token": "a" * 16, "host": "0.0.0.0"},
    {"token": "change-me", "oauth_password": PasswordHash.from_plain("change-me"), "public_url": BASE},
])
def test_short_secrets_are_fine_when_only_this_machine_can_reach_the_server(settings, overrides):
    check_settings(dataclasses.replace(settings, **overrides))


def test_serve_refuses_the_placeholder_from_the_old_env_example(monkeypatch, tmp_path):
    from pantry_mcp.config import Settings

    monkeypatch.setenv("PANTRY_TOKEN", "change-me")
    monkeypatch.setenv("PANTRY_HOST", "0.0.0.0")
    monkeypatch.setenv("PANTRY_DB", str(tmp_path / "pantry.db"))
    monkeypatch.setattr(app_module.uvicorn, "run", lambda *a, **k: pytest.fail("serveren startede"))
    with pytest.raises(SystemExit, match="PANTRY_TOKEN"):
        app_module.run(Settings.from_env())


async def test_request_log_is_json_without_query_or_secrets(settings, caplog):
    caplog.set_level(logging.INFO, logger="pantry_mcp.app")
    async with running(settings) as (_, http):
        await http.get("/api/v1/x?q=Letmælk", headers={"Authorization": "Bearer test-token"})
    records = [r for r in caplog.records if r.getMessage() == "request"]
    assert records
    lines = [json.loads(JsonFormatter().format(r)) for r in records]
    assert {"method", "route", "status", "duration_ms", "level", "msg"} <= lines[-1].keys()
    assert lines[-1]["status"] == 404
    text = "\n".join(JsonFormatter().format(r) for r in caplog.records)
    assert "Letmælk" not in text
    assert "test-token" not in text


def test_cli_parses_stdio_by_default_and_serve_with_overrides():
    parser = build_parser()
    assert parser.parse_args([]).command is None
    args = parser.parse_args(["serve", "--host", "127.0.0.1", "--port", "9000"])
    assert (args.command, args.host, args.port) == ("serve", "127.0.0.1", 9000)


HUGE = 99999999999999999999
AUTH = {"Authorization": "Bearer test-token"}


@pytest.mark.parametrize("method, path, body", [
    ("GET", f"/api/v1/stock/{HUGE}", None),
    ("GET", "/api/v1/stock/expiring?days=-99999999999", None),
    ("POST", "/api/v1/stock/adjust", {"ref": HUGE, "quantity": 1}),
    ("GET", f"/api/v1/events?stock_item_id={HUGE}", None),
    ("GET", f"/app/vare/{HUGE}", None),
])
async def test_huge_integers_are_a_client_error_not_a_crash(settings, method, path, body):
    async with running(settings) as (_, http):
        r = await http.request(method, path, json=body, headers=AUTH)
    assert r.status_code == 400
    assert "for stort" in r.text


@pytest.mark.parametrize("path", ["/api/v1/stock/abc", "/api/v1/findes-ikke", "/app/findes-ikke",
                                  "/static/app.css", "/healthz"])
async def test_every_response_has_the_security_headers(settings, path):
    async with running(settings) as (_, http):
        r = await http.get(path, headers=AUTH)
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


async def test_static_files_can_be_cached(settings):
    async with running(settings) as (_, http):
        r = await http.get("/static/app.css")
    assert r.status_code == 200 and "no-store" not in r.headers.get("cache-control", "")


@pytest.mark.skipif(os.getuid() == 0, reason="root kan skrive alle steder")
def test_an_unwritable_data_dir_stops_with_a_chown_hint(settings, tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir(mode=0o555)
    monkeypatch.setattr(app_module.uvicorn, "run", lambda *a, **k: pytest.fail("serveren startede"))
    with pytest.raises(SystemExit) as stopped:
        app_module.run(dataclasses.replace(settings, db_path=data / "pantry.db"))
    message = str(stopped.value.code)
    assert str(data) in message and f"chown -R {os.getuid()} " in message
