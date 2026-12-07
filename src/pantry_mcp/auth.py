"""Adgang: hemmelighederne, OAuth 2.1 med én bruger til `/mcp`, fælles bearer-tjek og appens login-cookie.

Hemmelighederne er `PANTRY_TOKEN` (bearer til `/mcp` og `/api/v1`) og adgangskoden (appens login og
OAuth-login, `PANTRY_OAUTH_PASSWORD`). Er ingen af dem sat i miljøet, laver serveren stærke værdier ved
første start og gemmer dem i `access_secrets` (`resolve`). Adgangskoden er tilfældig, indtil nogen med
engangskoden fra loggen har valgt en på opsætningssiden (`Setup`). Værdier i miljøet vinder altid.

OAuth gør, at claude.ai og Claude Desktop kan forbinde som custom connector.

SDK'et leverer endpoints og protokoltjek (`create_auth_routes`): metadata, dynamisk
klientregistrering (`/register`), `/authorize` med PKCE (S256), `/token` og `/revoke`. Denne
provider leverer lagringen i SQLite og login-trinnet:

1. `/authorize` validerer klient, eksakt redirect-URI og PKCE og kalder `authorize`, som gemmer
   anmodningen i hukommelsen (10 min) og sender brugeren til `/login`.
2. `/login` er en HTML-formular uden JavaScript. Den rigtige adgangskode (`PANTRY_OAUTH_PASSWORD`,
   kun gemt som scrypt-hash) giver en engangskode (5 min), og browseren sendes til redirect-URI'en.
3. `/token` veksler koden (med PKCE-verifier) til et adgangstoken (1 time) og et refresh-token
   (30 dage). Refresh roterer begge. Koder og tokens gemmes kun som SHA-256.

Udløb er Unix-sekunder fra `time.time()`, fordi SDK'et sammenligner med det. Ingen tokens logges.

Fælles for API'et og appen: `bearer_ok` (statisk token eller OAuth-adgangstoken) og `Gate`
(adgangskoden med spærring pr. afsender efter for mange forkerte forsøg). Appens enheder ligger i
`pantry_mcp.devices`; ældre cookies er afledt af `app_session_key`. `revoke_all` logger alle ud.
"""

import hashlib
import hmac
import html
import ipaddress
import secrets
import sqlite3
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal, Protocol

import anyio
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import (
    REGISTRATION_PATH,
    build_resource_metadata_url,
    create_auth_routes,
    create_protected_resource_routes,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from pantry_mcp import clock
from pantry_mcp.config import PasswordHash, Settings
from pantry_mcp.services.tx import transaction

SCOPE = "pantry"
LOGIN_PATH = "/login"
CODE_TTL = 5 * 60
ACCESS_TTL = 60 * 60
REFRESH_TTL = 30 * 24 * 60 * 60
LOGIN_TTL = 10 * 60
MAX_PENDING = 50  # ventende logins i alt; derefter afvises nye, i stedet for at skubbe andres ud
MAX_PENDING_PER_CLIENT = 3  # en klients fjerde login skubber kun dens eget ældste ud
SHARED_FACTOR = 3  # loopback uden X-Forwarded-For deler ét loft, der er så mange gange højere
MAX_FAILURES = 10  # forkerte adgangskoder pr. afsender pr. FAILURE_WINDOW, før afsenderen spærres midlertidigt
MAX_SHARED_FAILURES = SHARED_FACTOR * MAX_FAILURES
FAILURE_WINDOW = 15 * 60
MAX_REGISTRATIONS = 10  # klientregistreringer pr. afsender pr. REGISTRATION_WINDOW
REGISTRATION_WINDOW = 60 * 60
KNOWN_RECEIVERS = ("claude.ai", "claude.com")  # redirect-værter, samtykkesiden ikke advarer om
UNUSED_CLIENT_TTL = 24 * 60 * 60  # registrerede klienter uden tokens ryddes efter et døgn
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})
LOCKED_MESSAGE = "For mange forkerte forsøg. Vent et kvarter."
WRONG_MESSAGE = "Forkert adgangskode."


PasswordCheck = Literal["ok", "wrong", "locked"]
SETUP_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"  # uden 0/O, 1/I/L og U, som er lette at forveksle
SETUP_GROUPS = 3  # tre grupper af fire tegn: omkring 59 bit


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class SenderLimit:
    """Højst `limit` hændelser pr. afsender (se `login_sender`) inden for `window` sekunder.

    Ukendt afsender (`None`, loopback uden proxy) deler ét loft, der er SHARED_FACTOR gange højere."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self._events: dict[str | None, deque[float]] = {}

    def full(self, sender: str | None) -> bool:
        cutoff = time.time() - self.window
        for stale in [s for s, times in self._events.items() if times[-1] < cutoff]:
            del self._events[stale]
        times = self._events.get(sender)
        return times is not None and len(times) == times.maxlen and times[0] >= cutoff

    def add(self, sender: str | None) -> None:
        maxlen = self.limit if sender is not None else SHARED_FACTOR * self.limit
        self._events.setdefault(sender, deque(maxlen=maxlen)).append(time.time())


class Secret(Protocol):
    def verify(self, value: str) -> bool: ...


class Gate:
    """En hemmelighed bag en formular med spærring pr. afsender efter MAX_FAILURES forkerte forsøg.

    Adgangskoden deles af appens login og OAuth-login, så de deler også spærringen. `secret` kan skiftes,
    mens serveren kører (opsætningen sætter den rigtige adgangskode)."""

    def __init__(self, secret: Secret) -> None:
        self.secret = secret
        self._failures = SenderLimit(MAX_FAILURES, FAILURE_WINDOW)

    async def check(self, value: str, request: Request) -> PasswordCheck:
        sender = login_sender(request)
        if self._failures.full(sender):
            return "locked"
        if await anyio.to_thread.run_sync(self.secret.verify, value):
            return "ok"
        self._failures.add(sender)
        return "wrong"


class _RegistrationLimit:
    """Foran `/register`: højst MAX_REGISTRATIONS pr. afsender i timen, så ingen kan fylde serveren med klienter."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.limit = SenderLimit(MAX_REGISTRATIONS, REGISTRATION_WINDOW)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] == "POST":
            sender = login_sender(Request(scope))
            if self.limit.full(sender):
                response = JSONResponse({"error": "too_many_requests",
                                         "error_description": "For mange registreringer. Prøv igen om en time."},
                                        status_code=429)
                await response(scope, receive, send)
                return
            self.limit.add(sender)
        await self.app(scope, receive, send)


async def bearer_ok(header: str | None, token: str | None, oauth: "PantryOAuthProvider | None") -> bool:
    """`Authorization: Bearer …` med det statiske token (sammenlignet i konstant tid) eller et OAuth-adgangstoken."""
    scheme, _, supplied = (header or "").partition(" ")
    supplied = supplied.strip()
    if scheme.lower() != "bearer" or not supplied:
        return False
    if token is not None and hmac.compare_digest(supplied.encode(), token.encode()):
        return True
    return oauth is not None and await oauth.verify(supplied)


@dataclass
class _Pending:
    client_id: str
    client_name: str
    params: AuthorizationParams
    expires_at: float


class PantryOAuthProvider:
    """`OAuthAuthorizationServerProvider` for én bruger. Al databaseadgang sker under appens databaselås."""

    def __init__(self, conn: sqlite3.Connection, lock: anyio.Lock, password: Gate, public_url: str) -> None:
        self.conn = conn
        self.lock = lock
        self.password = password
        self.settings = AuthSettings(
            issuer_url=public_url,
            resource_server_url=f"{public_url}/mcp",
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
            validate_token_resource=True,
        )
        self.issuer = str(self.settings.issuer_url)
        self.resource = str(self.settings.resource_server_url)
        self.www_authenticate = (
            f'Bearer resource_metadata="{build_resource_metadata_url(self.settings.resource_server_url)}"'
        )
        self._pending: dict[str, _Pending] = {}
        self._routes = self._build_routes()
        self.open_paths = frozenset(r.path for r in self._routes)

    # --- integration med appen ---------------------------------------------------------

    def routes(self) -> list[Route]:
        return list(self._routes)

    def is_open(self, path: str) -> bool:
        """OAuth-endpoints og al discovery under `/.well-known/` kræver ikke token."""
        return path in self.open_paths or path.startswith("/.well-known/")

    async def verify(self, token: str) -> bool:
        """Gyldigt, uudløbet adgangstoken udstedt af denne server (til /mcp eller uden resource)."""
        access = await self.load_access_token(token)
        return access is not None and (access.resource is None or _same_url(access.resource, self.resource))

    def _build_routes(self) -> list[Route]:
        s = self.settings
        routes = [
            Route(r.path, _RegistrationLimit(r.endpoint), methods=r.methods) if r.path == REGISTRATION_PATH else r
            for r in create_auth_routes(
                provider=self,
                issuer_url=s.issuer_url,
                client_registration_options=s.client_registration_options,
                revocation_options=s.revocation_options,
            )
        ]
        assert s.resource_server_url is not None
        routes += create_protected_resource_routes(
            resource_url=s.resource_server_url,
            authorization_servers=[s.issuer_url],
            scopes_supported=[SCOPE],
            resource_name="Pantry MCP",
        )
        routes.append(Route(LOGIN_PATH, self.login, methods=["GET", "POST"]))
        return routes

    # --- klienter -----------------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        async with self.lock:
            row = self.conn.execute("SELECT info_json FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row[0]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not (uri.scheme == "https" or (uri.scheme == "http" and uri.host in LOOPBACK_HOSTS)):
                raise RegistrationError("invalid_redirect_uri",
                                        "Redirect-URI'en skal bruge https (eller http til localhost).")
        cutoff = clock.iso(clock.now() - timedelta(seconds=UNUSED_CLIENT_TTL))
        async with self.lock:
            with transaction(self.conn):
                self.conn.execute(
                    """DELETE FROM oauth_clients WHERE created_at < ?
                       AND client_id NOT IN (SELECT client_id FROM oauth_tokens)""",
                    (cutoff,),
                )
                self.conn.execute(
                    "INSERT INTO oauth_clients (client_id, info_json, created_at) VALUES (?, ?, ?)",
                    (client_info.client_id, client_info.model_dump_json(), clock.iso(clock.now())),
                )

    # --- authorize og login --------------------------------------------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource is not None and not _same_url(params.resource, self.resource):
            raise AuthorizeError("invalid_target", "Ukendt resource. Brug serverens /mcp-URL.")
        now = time.time()
        for key in [k for k, p in self._pending.items() if p.expires_at < now]:
            del self._pending[key]
        assert client.client_id is not None
        own = [k for k, p in self._pending.items() if p.client_id == client.client_id]
        if len(own) >= MAX_PENDING_PER_CLIENT:
            del self._pending[own[0]]
        elif len(self._pending) >= MAX_PENDING:
            raise AuthorizeError("temporarily_unavailable", "For mange ventende logins. Prøv igen om lidt.")
        request_id = secrets.token_urlsafe(32)
        self._pending[request_id] = _Pending(
            client_id=client.client_id,
            client_name=client.client_name or client.client_id,
            params=params,
            expires_at=now + LOGIN_TTL,
        )
        return construct_redirect_uri(f"{self.issuer.rstrip('/')}{LOGIN_PATH}", request=request_id)

    async def login(self, request: Request) -> Response:
        if request.method == "GET":
            request_id = request.query_params.get("request", "")
            pending = self._live_pending(request_id)
            if pending is None:
                return _page(_expired(), 400)
            return _page(_form(request_id, pending), 200)

        form = await request.form()
        request_id = str(form.get("request", ""))
        password = str(form.get("password", ""))
        pending = self._live_pending(request_id)
        if pending is None:
            return _page(_expired(), 400)
        check = await self.password.check(password, request)
        del password
        if check == "locked":
            return _page(_form(request_id, pending, LOCKED_MESSAGE), 429)
        if check == "wrong":
            return _page(_form(request_id, pending, WRONG_MESSAGE), 401)

        self._pending.pop(request_id, None)  # engangs: samme login-anmodning kan ikke bruges igen
        code = secrets.token_urlsafe(32)
        p = pending.params
        async with self.lock:
            self.conn.execute(
                """INSERT INTO oauth_codes (code_hash, client_id, redirect_uri, redirect_uri_provided_explicitly,
                                            code_challenge, scopes, resource, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (_digest(code), pending.client_id, str(p.redirect_uri), int(p.redirect_uri_provided_explicitly),
                 p.code_challenge, " ".join(p.scopes or []), p.resource, time.time() + CODE_TTL),
            )
        target = construct_redirect_uri(str(p.redirect_uri), code=code, state=p.state, iss=self.issuer)
        return RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})

    def _live_pending(self, request_id: str) -> _Pending | None:
        pending = self._pending.get(request_id) if request_id else None
        if pending is None or pending.expires_at < time.time():
            return None
        return pending

    # --- koder og tokens -------------------------------------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        async with self.lock:
            row = self.conn.execute(
                "SELECT * FROM oauth_codes WHERE code_hash = ? AND client_id = ?",
                (_digest(authorization_code), client.client_id),
            ).fetchone()
        if row is None:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
            client_id=row["client_id"],
            code_challenge=row["code_challenge"],
            redirect_uri=row["redirect_uri"],
            redirect_uri_provided_explicitly=bool(row["redirect_uri_provided_explicitly"]),
            resource=row["resource"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        async with self.lock:
            with transaction(self.conn):
                deleted = self.conn.execute(
                    "DELETE FROM oauth_codes WHERE code_hash = ? AND client_id = ?",
                    (_digest(authorization_code.code), client.client_id),
                ).rowcount
                if deleted != 1:
                    raise TokenError("invalid_grant", "Koden er allerede brugt eller ugyldig.")
                self.conn.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (time.time(),))
                self.conn.execute("DELETE FROM oauth_tokens WHERE expires_at < ?", (int(time.time()),))
                return self._issue(authorization_code.client_id, secrets.token_urlsafe(16),
                                   authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        row = await self._token_row(refresh_token, "refresh", client.client_id)
        if row is None:
            return None
        return RefreshToken(token=refresh_token, client_id=row["client_id"], scopes=row["scopes"].split(),
                            expires_at=row["expires_at"], resource=row["resource"])

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        async with self.lock:
            with transaction(self.conn):
                row = self.conn.execute(
                    "SELECT grant_id FROM oauth_tokens WHERE token_hash = ? AND kind = 'refresh' AND client_id = ?",
                    (_digest(refresh_token.token), client.client_id),
                ).fetchone()
                if row is None:
                    raise TokenError("invalid_grant", "Refresh-tokenet er brugt eller ugyldigt.")
                # Rotation: det gamle par holder op med at virke, og et nyt udstedes i samme grant.
                self.conn.execute("DELETE FROM oauth_tokens WHERE grant_id = ?", (row["grant_id"],))
                return self._issue(refresh_token.client_id, row["grant_id"], scopes or refresh_token.scopes,
                                   refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = await self._token_row(token, "access")
        if row is None:
            return None
        return AccessToken(token=token, client_id=row["client_id"], scopes=row["scopes"].split(),
                           expires_at=row["expires_at"], resource=row["resource"])

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        async with self.lock:
            row = self.conn.execute("SELECT grant_id FROM oauth_tokens WHERE token_hash = ?",
                                    (_digest(token.token),)).fetchone()
            if row is not None:
                self.conn.execute("DELETE FROM oauth_tokens WHERE grant_id = ?", (row["grant_id"],))

    async def _token_row(self, token: str, kind: str, client_id: str | None = None) -> sqlite3.Row | None:
        sql = "SELECT * FROM oauth_tokens WHERE token_hash = ? AND kind = ? AND expires_at > ?"
        args: list[Any] = [_digest(token), kind, int(time.time())]
        if client_id is not None:
            sql += " AND client_id = ?"
            args.append(client_id)
        async with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def _issue(self, client_id: str, grant_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        """Indsæt et nyt adgangs- og refresh-token. Kaldes inde i en transaktion under låsen."""
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now, created = int(time.time()), clock.iso(clock.now())
        for value, kind, ttl in ((access, "access", ACCESS_TTL), (refresh, "refresh", REFRESH_TTL)):
            self.conn.execute(
                """INSERT INTO oauth_tokens (token_hash, kind, client_id, grant_id, scopes, resource, expires_at,
                                             created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (_digest(value), kind, client_id, grant_id, " ".join(scopes), resource, now + ttl, created),
            )
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes) or None)


def login_sender(request: Request) -> str | None:
    """Afsenderen, som spærringen tæller forkerte adgangskoder for. `None`: ukendt.

    Bag en proxy på samme maskine (Tailscale Serve og Funnel, Caddy, nginx) har uvicorn allerede sat
    klienten til den sidste adresse i X-Forwarded-For, den som proxyen selv skrev (`proxy_headers` og
    `forwarded_allow_ips`, som standard loopback). Er klienten stadig loopback, sendte ingen proxy headeren.
    IPv6 tælles pr. /64, fordi én maskine typisk har et helt /64 at skifte adresse i.
    """
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host or None
    if ip.is_loopback:
        return None
    return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)


def build_oauth(settings: Settings, conn: sqlite3.Connection, lock: anyio.Lock,
                password: Gate | None) -> PantryOAuthProvider | None:
    if password is None or settings.public_url is None:
        return None
    return PantryOAuthProvider(conn, lock, password, settings.public_url)


# --- hemmeligheder uden .env og opsætningen ------------------------------------------------


class Setup:
    """Opsætningssiden efter første start uden .env. Åben, indtil nogen med engangskoden har valgt adgangskode.

    Koden findes kun i hukommelsen og i loggen. Hver start laver en ny."""

    def __init__(self) -> None:
        chars = "".join(secrets.choice(SETUP_ALPHABET) for _ in range(4 * SETUP_GROUPS))
        self.code = "-".join(chars[i:i + 4] for i in range(0, len(chars), 4))
        self.gate = Gate(self)

    def verify(self, typed: str) -> bool:
        normalized = "".join(c for c in typed.upper() if c.isalnum())
        return hmac.compare_digest(normalized.encode(), self.code.replace("-", "").encode())


def resolve(conn: sqlite3.Connection, settings: Settings) -> tuple[Settings, Setup | None]:
    """Udfyld token og adgangskode fra `access_secrets`, hvor miljøet ikke har dem.

    Første start uden PANTRY_TOKEN og PANTRY_OAUTH_PASSWORD laver stærke værdier. En installation med
    værdier i miljøet og uden række her er uændret. Opsætningen er åben, så længe adgangskoden kommer
    herfra og endnu ikke er valgt, og appen bruger login."""
    row = conn.execute("SELECT * FROM access_secrets WHERE id = 1").fetchone()
    if row is None and settings.token is None and settings.oauth_password is None:
        password = PasswordHash.from_plain(secrets.token_urlsafe(32))
        conn.execute(
            """INSERT INTO access_secrets (id, token, password_salt, password_digest, created_at)
               VALUES (1, ?, ?, ?, ?)""",
            (secrets.token_urlsafe(32), password.salt.hex(), password.digest.hex(), clock.iso(clock.now())),
        )
        row = conn.execute("SELECT * FROM access_secrets WHERE id = 1").fetchone()
    if row is None:
        return settings, None
    stored = PasswordHash(bytes.fromhex(row["password_salt"]), bytes.fromhex(row["password_digest"]))
    resolved = replace(settings, token=settings.token or row["token"],
                                   oauth_password=settings.oauth_password or stored)
    pending = row["setup_done_at"] is None and settings.oauth_password is None and settings.app_auth == "token"
    return resolved, Setup() if pending else None


def finish_setup(conn: sqlite3.Connection, password: PasswordHash) -> bool:
    """Gem den valgte adgangskode og luk opsætningen for altid. False: en anden nåede det først."""
    return conn.execute(
        """UPDATE access_secrets SET password_salt = ?, password_digest = ?, setup_done_at = ?
           WHERE id = 1 AND setup_done_at IS NULL""",
        (password.salt.hex(), password.digest.hex(), clock.iso(clock.now())),
    ).rowcount == 1


def stored_token(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT token FROM access_secrets WHERE id = 1").fetchone()
    return row["token"] if row else None


# --- appens cookie-nøgle og tilbagekaldelse -----------------------------------------------


def app_session_key(conn: sqlite3.Connection) -> bytes:
    """Nøglen bag appens login-cookie. Oprettes ved første brug. Kaldes under databaselåsen."""
    conn.execute("INSERT OR IGNORE INTO app_secret (id, session_key, created_at) VALUES (1, ?, ?)",
                 (secrets.token_hex(32), clock.iso(clock.now())))
    return bytes.fromhex(conn.execute("SELECT session_key FROM app_secret WHERE id = 1").fetchone()[0])


def revoke_all(conn: sqlite3.Connection) -> dict[str, int]:
    """Slet alle OAuth-grants (tokens og koder), enheder og invitationer, og skift nøglen bag ældre cookies.

    Virker også, mens serveren kører: den slår tokens, enheder og nøglen op ved hver request."""
    with transaction(conn):
        counts = {
            "grants": conn.execute("SELECT COUNT(DISTINCT grant_id) FROM oauth_tokens").fetchone()[0],
            "access_tokens": conn.execute("DELETE FROM oauth_tokens WHERE kind = 'access'").rowcount,
            "refresh_tokens": conn.execute("DELETE FROM oauth_tokens WHERE kind = 'refresh'").rowcount,
            "codes": conn.execute("DELETE FROM oauth_codes").rowcount,
            "devices": conn.execute("DELETE FROM access_devices").rowcount,
            "invites": conn.execute("DELETE FROM access_invites").rowcount,
        }
        conn.execute(
            """INSERT INTO app_secret (id, session_key, created_at) VALUES (1, ?, ?)
               ON CONFLICT (id) DO UPDATE SET session_key = excluded.session_key, created_at = excluded.created_at""",
            (secrets.token_hex(32), clock.iso(clock.now())),
        )
    return counts


def _same_url(a: str | None, b: str) -> bool:
    return a is not None and a.rstrip("/") == b.rstrip("/")


# --- login-side (ingen JavaScript) -------------------------------------------------------

_CSS = """body{font-family:system-ui,sans-serif;max-width:26rem;margin:4rem auto;padding:0 1rem;color:#2b2b2b}
h1{font-size:1.4rem}label{display:block;margin:1rem 0 .3rem}input[type=password]{width:100%;padding:.5rem;
font-size:1rem;box-sizing:border-box}button{margin-top:1rem;padding:.5rem 1.2rem;font-size:1rem}
.fejl{color:#a12a1f}.lille{color:#666;font-size:.9rem}
.advarsel{border-left:4px solid #a12a1f;background:#fbeeec;padding:.4rem .8rem;margin:1rem 0}
.advarsel p{margin:.4rem 0}"""


def _page(body: str, status: int) -> HTMLResponse:
    doc = (f'<!doctype html><html lang="da"><head><meta charset="utf-8"><meta name="viewport" '
           f'content="width=device-width,initial-scale=1"><title>Pantry: log ind</title><style>{_CSS}</style>'
           f"</head><body>{body}</body></html>")
    headers = {
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    return HTMLResponse(doc, status_code=status, headers=headers)


def _form(request_id: str, pending: _Pending, error: str | None = None) -> str:
    """Samtykket. Klientens navn vælger klienten selv, så det er redirect-værten, der står fremhævet."""
    host = html.escape(pending.params.redirect_uri.host or "")
    name = html.escape(pending.client_name)
    message = f'<p class="fejl">{html.escape(error)}</p>' if error else ""
    return (
        "<h1>Giv adgang til Pantry</h1>"
        f"<p>Logger du ind, får <strong>{host}</strong> fuld adgang til husstandens lager.</p>"
        f"{_receiver_note(host, name)}"
        f'{message}<form method="post" action="{LOGIN_PATH}">'
        f'<input type="hidden" name="request" value="{html.escape(request_id)}">'
        '<label for="password">Adgangskode</label>'
        '<input id="password" type="password" name="password" autocomplete="current-password" required autofocus>'
        "<button type=\"submit\">Log ind</button></form>"
    )


def _receiver_note(host: str, name: str) -> str:
    if any(host == d or host.endswith("." + d) for d in KNOWN_RECEIVERS):
        return f'<p class="lille">Forbindelsen kalder sig {name}.</p>'
    if host in LOOPBACK_HOSTS:
        return (f'<p class="advarsel">{host} er et program på denne computer, og det kalder sig {name}. '
                "Fortsæt kun, hvis du selv har startet forbindelsen, fx fra Claude Code.</p>")
    return (f'<div class="advarsel"><p><b>Ukendt modtager.</b> {host} er ikke Claude, selv om forbindelsen kalder '
            f"sig {name}. Den, der står bag adressen, kan læse og ændre alt på lageret.</p>"
            "<p>Log kun ind, hvis du selv har sat forbindelsen op og kender adressen.</p></div>")


def _expired() -> str:
    return ("<h1>Login-anmodningen er udløbet</h1>"
            "<p>Start forbindelsen forfra fra Claude.</p>")
