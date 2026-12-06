"""Konfiguration fra miljøvariabler. Læses ét sted og sendes videre som værdi."""

import os
from dataclasses import dataclass
from pathlib import Path


def _default_db() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "pantry-mcp" / "pantry.db"


@dataclass(frozen=True)
class Settings:
    db_path: Path
    token: str | None
    off_lookup: bool
    host: str
    port: int
    # Dashboardets adgang: "token" (samme bearer som API'et eller en login-cookie) eller "none"
    # (åbent; kun tilladt bag en proxy på 127.0.0.1, fx Tailscale Serve).
    dashboard_auth: str = "token"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_path=Path(os.environ.get("PANTRY_DB") or _default_db()),
            token=os.environ.get("PANTRY_TOKEN") or None,
            off_lookup=os.environ.get("OFF_LOOKUP", "true").lower() not in ("0", "false", "no"),
            host=os.environ.get("PANTRY_HOST", "0.0.0.0"),
            port=int(os.environ.get("PANTRY_PORT", "8000")),
            dashboard_auth=os.environ.get("PANTRY_DASHBOARD_AUTH", "token").strip().lower() or "token",
        )
