"""OAuth 2.1 til /mcp: hele flowet med SDK'ets OAuth-klient og de enkelte sikkerhedsregler via httpx-trin."""

import base64
import dataclasses
import hashlib
import logging
import secrets
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import uvicorn
from mcp.client import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from pantry_mcp import auth
from pantry_mcp.app import JsonFormatter, UnsafeConfig, check_settings, create_app
from pantry_mcp.cli import main
from pantry_mcp.config import PasswordHash

BASE = "http://127.0.0.1:8000"
PASSWORD = "change-me"
REDIRECT = "http://localhost:3030/callback"


@pytest.fixture
def oauth_settings(settings):
    return dataclasses.replace(settings, oauth_password=PasswordHash.from_plain(PASSWORD), public_url=BASE)


@asynccontextmanager
async def running(settings):
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=application), base_url=BASE) as http:
            yield application, http


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


async def register(http, redirect: str = REDIRECT) -> dict:
    resp = await http.post("/register", json={"redirect_uris": [redirect], "client_name": "Testklient",
                                              "grant_types": ["authorization_code", "refresh_token"],
                                              "response_types": ["code"]})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def start_login(http, client: dict, challenge: str, redirect: str = REDIRECT) -> str:
    """GET /authorize og følg redirecten til login-siden. Returnerer login-anmodningens id."""
    resp = await http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "st4te",
        "resource": f"{BASE}/mcp",
    })
    assert resp.status_code == 302, resp.text
    location = urlsplit(resp.headers["location"])
    assert location.path == "/login"
    return parse_qs(location.query)["request"][0]


async def login(http, request_id: str, password: str = PASSWORD, headers: dict | None = None) -> httpx2.Response:
    return await http.post("/login", data={"request": request_id, "password": password}, headers=headers)


async def code_for(http, client: dict, challenge: str) -> str:
    resp = await login(http, await start_login(http, client, challenge))
    assert resp.status_code == 303
    query = parse_qs(urlsplit(resp.headers["location"]).query)
    assert query["state"] == ["st4te"]
    return query["code"][0]


async def exchange(http, client: dict, code: str, verifier: str) -> httpx2.Response:
    return await http.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": verifier,
        "client_id": client["client_id"], "client_secret": client["client_secret"],
    })


async def tokens(http) -> tuple[dict, dict]:
    client = await register(http)
    verifier, challenge = pkce()
    resp = await exchange(http, client, await code_for(http, client, challenge), verifier)
    assert resp.status_code == 200, resp.text
    return client, resp.json()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def passes_guard(http, token: str) -> bool:
    """Kommer et kald med tokenet forbi AccessGuard? (Ukendt sti: 404 forbi vagten, 401 ellers.)"""
    status = (await http.get("/api/v1/findes-ikke", headers=bearer(token))).status_code
    assert status in (401, 404)
    return status == 404


# --- hele flowet med SDK'ets klient ------------------------------------------------------


class MemoryStorage:
    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client = client_info


async def test_sdk_oauth_client_registers_logs_in_and_lists_tools(oauth_settings, caplog):
    """register → authorize → login → token → MCP list_tools, drevet af SDK'ets OAuthClientProvider.

    Browseren simuleres: redirect_handler åbner authorize-URL'en, følger den til login-siden,
    poster adgangskoden og fanger redirecten tilbage med kode og state."""
    caplog.set_level(logging.DEBUG)
    async with running(oauth_settings) as (application, _):
        transport = httpx2.ASGITransport(app=application)
        browser = httpx2.AsyncClient(transport=transport, base_url=BASE)
        callback: dict[str, str] = {}
        seen_login_page: list[str] = []

        async def redirect_handler(url: str) -> None:
            resp = await browser.get(url)
            assert resp.status_code == 302
            login_url = resp.headers["location"]
            page = await browser.get(login_url)
            seen_login_page.append(page.text)
            request_id = parse_qs(urlsplit(login_url).query)["request"][0]
            back = await login(browser, request_id)
            assert back.status_code == 303
            target = urlsplit(back.headers["location"])
            assert f"{target.scheme}://{target.netloc}{target.path}" == REDIRECT
            callback.update({k: v[0] for k, v in parse_qs(target.query).items()})

        async def callback_handler() -> AuthorizationCodeResult:
            return AuthorizationCodeResult(code=callback["code"], state=callback["state"], iss=callback.get("iss"))

        storage = MemoryStorage()
        auth = OAuthClientProvider(
            server_url=f"{BASE}/mcp",
            client_metadata=OAuthClientMetadata(redirect_uris=[REDIRECT], client_name="Testklient",
                                                grant_types=["authorization_code", "refresh_token"],
                                                response_types=["code"]),
            storage=storage, redirect_handler=redirect_handler, callback_handler=callback_handler,
        )
        expected = sorted(t.name for t in await application.state.mcp_server.list_tools())
        http = httpx2.AsyncClient(transport=transport, auth=auth)
        async with Client(streamable_http_client(f"{BASE}/mcp", http_client=http)) as client:
            listed = await client.list_tools()
        await browser.aclose()

        rows = application.state.conn.execute("SELECT kind, token_hash FROM oauth_tokens").fetchall()

    assert sorted(t.name for t in listed.tools) == expected
    assert "Testklient" in seen_login_page[0] and 'type="password"' in seen_login_page[0]
    assert "<script" not in seen_login_page[0]
    assert storage.client is not None and storage.tokens is not None and storage.tokens.refresh_token
    # Tokens gemmes kun som hash og logges aldrig.
    assert sorted(r["kind"] for r in rows) == ["access", "refresh"]
    stored = {r["token_hash"] for r in rows}
    assert storage.tokens.access_token not in stored
    assert hashlib.sha256(storage.tokens.access_token.encode()).hexdigest() in stored
    logged = "\n".join(JsonFormatter().format(r) for r in caplog.records)
    for secret in (storage.tokens.access_token, storage.tokens.refresh_token, callback["code"], PASSWORD):
        assert secret not in logged


# --- httpx-trin: regler for flowet --------------------------------------------------------


async def test_discovery_endpoints_are_open_and_mcp_challenge_points_to_them(oauth_settings):
    async with running(oauth_settings) as (_, http):
        unauth = await http.post("/mcp")
        prm_url = unauth.headers["www-authenticate"].split('resource_metadata="')[1].rstrip('"')
        prm = await http.get(urlsplit(prm_url).path)
        meta = await http.get("/.well-known/oauth-authorization-server")
    assert unauth.status_code == 401
    assert prm.status_code == 200
    assert prm.json()["resource"] == f"{BASE}/mcp"
    assert prm.json()["authorization_servers"] == [BASE]
    body = meta.json()
    assert body["code_challenge_methods_supported"] == ["S256"]
    assert body["registration_endpoint"] == f"{BASE}/register"


async def test_access_token_passes_the_guard_and_static_token_still_works(oauth_settings):
    async with running(oauth_settings) as (_, http):
        _, tok = await tokens(http)
        assert await passes_guard(http, tok["access_token"])
        assert await passes_guard(http, "test-token")
        assert not await passes_guard(http, tok["refresh_token"])
        assert not await passes_guard(http, "forkert")


async def test_wrong_password_gives_no_code_and_login_request_is_single_use(oauth_settings):
    async with running(oauth_settings) as (_, http):
        client = await register(http)
        _, challenge = pkce()
        request_id = await start_login(http, client, challenge)
        wrong = await login(http, request_id, "forkert")
        right = await login(http, request_id)
        again = await login(http, request_id)
        unknown = await http.get("/login", params={"request": "findes-ikke"})
    assert wrong.status_code == 401 and "Forkert adgangskode" in wrong.text and "location" not in wrong.headers
    assert right.status_code == 303
    assert again.status_code == 400 and "location" not in again.headers
    assert unknown.status_code == 400
    assert right.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in wrong.headers["content-security-policy"]


# --- spærring pr. afsender bag en proxy på samme maskine ----------------------------------

OWNER = "198.51.100.7"
ATTACKER = "203.0.113.5"


@pytest.fixture
def served(oauth_settings, monkeypatch):
    """`async with served() as connect`: appen, som `pantry-mcp serve` kører den under uvicorn.

    uvicorn sætter klienten fra X-Forwarded-For, når forbindelsen kommer fra loopback (`proxy_headers`).
    `connect(peer)` er en klient, hvis forbindelse kommer fra `peer`."""
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)

    @asynccontextmanager
    async def serve():
        application = create_app(oauth_settings)
        config = uvicorn.Config(application, log_config=None)
        config.load()

        def connect(peer: str = "127.0.0.1") -> httpx2.AsyncClient:
            transport = httpx2.ASGITransport(app=config.loaded_app, client=(peer, 50000))
            return httpx2.AsyncClient(transport=transport, base_url=BASE)

        async with application.router.lifespan_context(application):
            yield connect

    return serve


def via(sender: str) -> dict:
    """Headeren, som proxyen (Tailscale Serve og Funnel, Caddy, nginx) sender med klientens adresse."""
    return {"X-Forwarded-For": sender}


async def app_login(http, password: str, headers: dict | None = None) -> int:
    resp = await http.post("/app/login", data={"password": password}, headers={"Origin": BASE, **(headers or {})})
    return resp.status_code


async def oauth_login(http, password: str, headers: dict) -> int:
    request_id = await start_login(http, await register(http), pkce()[1])
    return (await login(http, request_id, password, headers)).status_code


async def test_failures_from_one_sender_do_not_lock_out_another(served):
    async with served() as connect, connect() as http:
        for _ in range(auth.MAX_FAILURES):
            assert await app_login(http, "forkert", via(ATTACKER)) == 401
        assert await app_login(http, PASSWORD, via(ATTACKER)) == 429
        assert await oauth_login(http, PASSWORD, via(ATTACKER)) == 429
        assert await app_login(http, PASSWORD, via(OWNER)) == 303
        assert await oauth_login(http, PASSWORD, via(OWNER)) == 303


async def test_oauth_login_failures_lock_the_sender_out_of_both_logins(served):
    async with served() as connect, connect() as http:
        request_id = await start_login(http, await register(http), pkce()[1])
        for _ in range(auth.MAX_FAILURES):
            assert (await login(http, request_id, "forkert", via(ATTACKER))).status_code == 401
        assert (await login(http, request_id, headers=via(ATTACKER))).status_code == 429
        assert await app_login(http, PASSWORD, via(ATTACKER)) == 429


async def test_ipv6_senders_are_counted_per_64_prefix(served):
    async with served() as connect, connect() as http:
        for host in range(1, auth.MAX_FAILURES + 1):
            assert await app_login(http, "forkert", via(f"2001:db8:1::{host}")) == 401
        assert await app_login(http, PASSWORD, via("2001:db8:1::ffff")) == 429
        assert await app_login(http, PASSWORD, via("2001:db8:2::1")) == 303


async def test_a_client_cannot_choose_its_sender(served):
    """Proxyen skriver klientens adresse sidst. Det, der står før, kan klienten selv have sendt, og uden om
    proxyen tæller headeren slet ikke."""
    async with served() as connect, connect() as proxy, connect("192.0.2.9") as direct:
        for _ in range(auth.MAX_FAILURES):
            await app_login(proxy, "forkert", via(f"{OWNER}, {ATTACKER}"))
        assert await app_login(proxy, PASSWORD, via(ATTACKER)) == 429
        assert await app_login(proxy, PASSWORD, via(OWNER)) == 303

        for _ in range(auth.MAX_FAILURES):
            await app_login(direct, "forkert", via("198.51.100.8"))
        assert await app_login(direct, PASSWORD, via("198.51.100.9")) == 429
        assert await app_login(proxy, PASSWORD, via("198.51.100.8")) == 303


async def test_loopback_without_a_proxy_header_shares_a_higher_limit(served):
    async with served() as connect, connect() as http:
        for _ in range(auth.MAX_FAILURES):
            await app_login(http, "forkert")
        assert await app_login(http, PASSWORD) == 303
        for _ in range(auth.MAX_SHARED_FAILURES):
            await app_login(http, "forkert")
        assert await app_login(http, PASSWORD) == 429
        assert await app_login(http, PASSWORD, via(OWNER)) == 303


async def test_code_is_single_use_and_requires_the_pkce_verifier(oauth_settings):
    async with running(oauth_settings) as (_, http):
        client = await register(http)
        verifier, challenge = pkce()
        code = await code_for(http, client, challenge)
        bad_verifier = await exchange(http, client, code, pkce()[0])
        first = await exchange(http, client, code, verifier)
        second = await exchange(http, client, code, verifier)
    assert bad_verifier.status_code == 400 and bad_verifier.json()["error"] == "invalid_grant"
    assert first.status_code == 200
    assert second.status_code == 400 and second.json()["error"] == "invalid_grant"


# --- samtykkesiden og grænser på registrering (audit L10) ----------------------------------


async def consent_page(http, redirect: str, client_name: str = "Claude") -> str:
    client = (await http.post("/register", json={"redirect_uris": [redirect], "client_name": client_name,
                                                 "grant_types": ["authorization_code"],
                                                 "response_types": ["code"]})).json()
    request_id = await start_login(http, client, pkce()[1], redirect)
    return (await http.get("/login", params={"request": request_id})).text


@pytest.mark.parametrize("redirect", ["https://claude.ai/api/mcp/auth_callback",
                                      "https://claude.com/api/mcp/auth_callback"])
async def test_consent_page_names_claude_as_the_receiver_without_a_warning(oauth_settings, redirect):
    async with running(oauth_settings) as (_, http):
        page = await consent_page(http, redirect)
    assert f"<strong>{urlsplit(redirect).hostname}</strong>" in page
    assert "Ukendt modtager" not in page


@pytest.mark.parametrize("redirect", ["https://evil.example/cb", "https://claude.ai.evil.example/cb",
                                      "https://evilclaude.ai/cb"])
async def test_consent_page_warns_when_the_receiver_is_not_claude(oauth_settings, redirect):
    """En fremmed kan registrere en klient, der kalder sig "Claude". Det er værten, der afgør, hvem der får adgang."""
    async with running(oauth_settings) as (_, http):
        page = await consent_page(http, redirect)
    assert "Ukendt modtager" in page
    assert f"<strong>{urlsplit(redirect).hostname}</strong>" in page
    assert "<strong>Claude</strong>" not in page


async def test_consent_page_explains_a_receiver_on_this_computer(oauth_settings):
    async with running(oauth_settings) as (_, http):
        page = await consent_page(http, REDIRECT, client_name="Claude Code")
    assert "<strong>localhost</strong>" in page
    assert "denne computer" in page


async def test_registration_is_limited_per_sender(served):
    body = {"redirect_uris": [REDIRECT], "grant_types": ["authorization_code"], "response_types": ["code"]}
    async with served() as connect, connect() as http:
        for _ in range(auth.MAX_REGISTRATIONS):
            assert (await http.post("/register", json=body, headers=via(ATTACKER))).status_code == 201
        assert (await http.post("/register", json=body, headers=via(ATTACKER))).status_code == 429
        assert (await http.post("/register", json=body, headers=via(OWNER))).status_code == 201


async def test_a_flood_of_login_requests_does_not_push_out_a_pending_login(oauth_settings):
    async with running(oauth_settings) as (_, http):
        owner = await start_login(http, await register(http), pkce()[1])
        for _ in range(20):
            flooder = await register(http)
            for _ in range(5):
                await http.get("/authorize", params={
                    "response_type": "code", "client_id": flooder["client_id"], "redirect_uri": REDIRECT,
                    "code_challenge": pkce()[1], "code_challenge_method": "S256", "state": "x"})
        assert (await login(http, owner)).status_code == 303


async def test_redirect_uri_must_match_exactly(oauth_settings):
    async with running(oauth_settings) as (_, http):
        client = await register(http)
        _, challenge = pkce()
        for other in (REDIRECT + "/", REDIRECT + "?x=1", "http://localhost:3031/callback"):
            resp = await http.get("/authorize", params={
                "response_type": "code", "client_id": client["client_id"], "redirect_uri": other,
                "code_challenge": challenge, "code_challenge_method": "S256", "state": "s",
            })
            assert resp.status_code == 400, other
            assert "location" not in resp.headers


async def test_authorize_requires_pkce(oauth_settings):
    async with running(oauth_settings) as (_, http):
        client = await register(http)
        resp = await http.get("/authorize", params={"response_type": "code", "client_id": client["client_id"],
                                                     "redirect_uri": REDIRECT, "state": "s"})
    assert resp.status_code in (302, 400)
    if resp.status_code == 302:
        assert "error=invalid_request" in resp.headers["location"]
    assert "/login" not in resp.headers.get("location", "")


@pytest.mark.parametrize("redirect", ["http://evil.example/cb", "ftp://localhost/cb"])
async def test_registration_rejects_insecure_redirect_uris(oauth_settings, redirect):
    async with running(oauth_settings) as (_, http):
        resp = await http.post("/register", json={"redirect_uris": [redirect]})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_redirect_uri"


async def test_refresh_rotates_both_tokens(oauth_settings):
    async with running(oauth_settings) as (_, http):
        client, old = await tokens(http)
        form = {"grant_type": "refresh_token", "client_id": client["client_id"],
                "client_secret": client["client_secret"]}
        resp = await http.post("/token", data={**form, "refresh_token": old["refresh_token"]})
        new = resp.json()
        reuse = await http.post("/token", data={**form, "refresh_token": old["refresh_token"]})
        assert resp.status_code == 200
        assert new["access_token"] != old["access_token"] and new["refresh_token"] != old["refresh_token"]
        assert reuse.status_code == 400
        assert not await passes_guard(http, old["access_token"])
        assert await passes_guard(http, new["access_token"])


async def test_expired_and_revoked_tokens_are_refused(oauth_settings):
    async with running(oauth_settings) as (application, http):
        client, tok = await tokens(http)
        assert await passes_guard(http, tok["access_token"])
        conn = application.state.conn
        conn.execute("UPDATE oauth_tokens SET expires_at = 1 WHERE kind = 'access'")
        assert not await passes_guard(http, tok["access_token"])

        client2, tok2 = await tokens(http)
        revoke = await http.post("/revoke", data={"token": tok2["refresh_token"], "client_id": client2["client_id"],
                                                  "client_secret": client2["client_secret"]})
        assert revoke.status_code == 200
        assert not await passes_guard(http, tok2["access_token"])


async def test_revoke_all_cli_logs_everyone_out_while_the_server_runs(oauth_settings, monkeypatch, capsys):
    """`pantry-mcp revoke-all` i en anden proces: OAuth-tokens, koder og appens cookies holder op med at virke."""
    async with running(oauth_settings) as (application, http):
        _, tok = await tokens(http)
        _, tok2 = await tokens(http)
        client = await register(http)
        await code_for(http, client, pkce()[1])  # en ubrugt kode
        app_login = await http.post("/app/login", data={"password": PASSWORD}, headers={"Origin": BASE})
        assert app_login.status_code == 303
        assert (await http.get("/app/")).status_code == 200
        assert await passes_guard(http, tok["access_token"])

        monkeypatch.setenv("PANTRY_DB", str(oauth_settings.db_path))
        main(["revoke-all"])
        out = capsys.readouterr().out
        assert "2 OAuth-logins (2 adgangstokens, 2 refresh-tokens) og 1 ubrugte login-koder" in out
        assert "logget ud af appen" in out

        assert not await passes_guard(http, tok["access_token"])
        assert not await passes_guard(http, tok2["access_token"])
        assert (await http.get("/app/")).status_code == 401
        assert (await http.get("/app/", headers=bearer("test-token"))).status_code == 200  # PANTRY_TOKEN virker
        conn = application.state.conn
        assert conn.execute("SELECT COUNT(*) FROM oauth_tokens").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

        main(["revoke-all"])  # kan køres igen
        assert "0 OAuth-logins" in capsys.readouterr().out


async def test_oauth_routes_do_not_exist_without_oauth_settings(settings):
    async with running(settings) as (_, http):
        assert (await http.post("/register", json={"redirect_uris": [REDIRECT]})).status_code == 401
        assert (await http.get("/.well-known/oauth-authorization-server")).status_code == 401
        resp = await http.get("/.well-known/oauth-authorization-server", headers=bearer("test-token"))
    assert resp.status_code == 404


def test_oauth_settings_are_validated(settings):
    hashed = PasswordHash.from_plain(PASSWORD)
    with pytest.raises(UnsafeConfig, match="både"):
        check_settings(dataclasses.replace(settings, oauth_password=hashed))
    with pytest.raises(UnsafeConfig, match="både"):
        check_settings(dataclasses.replace(settings, public_url="https://pantry.example.ts.net"))
    with pytest.raises(UnsafeConfig, match="https"):
        check_settings(dataclasses.replace(settings, oauth_password=hashed, public_url="http://pantry.example"))
    with pytest.raises(UnsafeConfig, match="scheme og host"):
        check_settings(dataclasses.replace(settings, oauth_password=hashed, public_url="https://pantry.example/x"))
    # OAuth alene er nok til at lytte på alle interfaces.
    check_settings(dataclasses.replace(settings, token=None, host="0.0.0.0",
                                       oauth_password=PasswordHash.from_plain("en-lang-adgangskode-til-pantry"),
                                       public_url="https://pantry.example.ts.net"))


def test_password_is_only_kept_as_a_hash():
    hashed = PasswordHash.from_plain(PASSWORD)
    assert hashed.verify(PASSWORD)
    assert not hashed.verify("Change-me")
    assert PASSWORD.encode() not in hashed.salt + hashed.digest
    assert PASSWORD not in repr(hashed)


def test_settings_from_env_hashes_the_password(monkeypatch):
    from pantry_mcp.config import Settings

    monkeypatch.setenv("PANTRY_OAUTH_PASSWORD", PASSWORD)
    monkeypatch.setenv("PANTRY_PUBLIC_URL", "https://pantry.example.ts.net/")
    s = Settings.from_env()
    assert s.oauth_enabled and s.public_url == "https://pantry.example.ts.net"
    assert s.oauth_password is not None and s.oauth_password.verify(PASSWORD)
    assert PASSWORD not in repr(s)
    monkeypatch.delenv("PANTRY_OAUTH_PASSWORD")
    assert not Settings.from_env().oauth_enabled
