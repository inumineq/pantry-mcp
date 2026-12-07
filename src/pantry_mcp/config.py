"""Konfiguration fra miljøvariabler. Læses ét sted og sendes videre som værdi."""

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _default_db() -> Path:
    # XDG-specifikationen: en tom eller relativ sti er ugyldig og ignoreres.
    base = Path(os.environ.get("XDG_DATA_HOME") or ".")
    if not base.is_absolute():
        base = Path.home() / ".local" / "share"
    return base / "pantry-mcp" / "pantry.db"


MIN_SECRET_LENGTH = 16  # kortere token og adgangskoder afvises, når andre end maskinen selv kan nå serveren


def _port(raw: str) -> int:
    port = int(raw) if raw.strip().isdecimal() else 0
    if not 1 <= port <= 65535:
        raise ValueError(f"PANTRY_PORT skal være et portnummer mellem 1 og 65535, ikke '{raw}'.")
    return port


@dataclass(frozen=True)
class PasswordHash:
    """En adgangskode som scrypt-hash. Klarteksten gemmes ingen steder; `verify` sammenligner i konstant tid.

    `weak` husker, om klarteksten var kortere end MIN_SECRET_LENGTH, så `check_settings` kan afvise den."""

    salt: bytes = field(repr=False)
    digest: bytes = field(repr=False)
    weak: bool = field(default=False, compare=False)

    @staticmethod
    def _scrypt(password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)

    @classmethod
    def from_plain(cls, password: str) -> "PasswordHash":
        salt = secrets.token_bytes(16)
        return cls(salt=salt, digest=cls._scrypt(password, salt), weak=len(password) < MIN_SECRET_LENGTH)

    def verify(self, password: str) -> bool:
        return hmac.compare_digest(self._scrypt(password, self.salt), self.digest)


@dataclass(frozen=True)
class Settings:
    db_path: Path
    token: str | None
    off_lookup: bool
    host: str
    port: int
    # OAuth 2.1 til /mcp (claude.ai, Claude Desktop). Slået til, når begge er sat.
    oauth_password: PasswordHash | None = None
    public_url: str | None = None  # fx https://pantry.<tailnet>.ts.net (uden / til sidst)
    # Appens adgang: "token" (samme regler som API'et: bearer eller en login-cookie) eller "none"
    # (åbent; kun tilladt bag en proxy på 127.0.0.1, fx Tailscale Serve).
    app_auth: str = "token"
    # Værter, appen svarer på med "none" ud over localhost og PANTRY_PUBLIC_URL's vært. Små bogstaver, uden port.
    allowed_hosts: frozenset[str] = frozenset()
    home_assistant_ingress: bool = False

    @property
    def oauth_enabled(self) -> bool:
        return self.oauth_password is not None and self.public_url is not None

    @classmethod
    def from_env(cls) -> "Settings":
        password = os.environ.get("PANTRY_OAUTH_PASSWORD") or None
        public_url = (os.environ.get("PANTRY_PUBLIC_URL") or "").strip().rstrip("/") or None
        return cls(
            db_path=Path(os.environ.get("PANTRY_DB") or _default_db()),
            token=os.environ.get("PANTRY_TOKEN") or None,
            off_lookup=os.environ.get("OFF_LOOKUP", "true").lower() not in ("0", "false", "no"),
            host=os.environ.get("PANTRY_HOST", "0.0.0.0"),
            port=_port(os.environ.get("PANTRY_PORT", "8000")),
            oauth_password=PasswordHash.from_plain(password) if password else None,
            public_url=public_url,
            app_auth=os.environ.get("PANTRY_APP_AUTH", "token").strip().lower() or "token",
            home_assistant_ingress=os.environ.get("PANTRY_HOME_ASSISTANT_INGRESS", "").lower() in ("1", "true"),
            allowed_hosts=frozenset(os.environ.get("PANTRY_ALLOWED_HOSTS", "").replace(",", " ").lower().split()),
        )
