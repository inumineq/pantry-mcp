"""Indgang: `pantry-mcp` kører stdio. `pantry-mcp serve` kører HTTP (WP2)."""

import sys

from pantry_mcp.config import Settings
from pantry_mcp.server import build_server


def main() -> None:
    settings = Settings.from_env()
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        from pantry_mcp.app import run  # WP2

        run(settings)
        return
    server, _ = build_server(settings)
    server.run("stdio")
