"""Indgang: `pantry-mcp` kører stdio. `pantry-mcp serve` kører HTTP.

Nye underkommandoer: tilføj en parser i `build_parser` med `set_defaults(func=...)`.
"""

import argparse
import dataclasses
import sys
from pathlib import Path

import anyio

from pantry_mcp import __version__
from pantry_mcp.config import Settings


def _stdio(settings: Settings, _: argparse.Namespace) -> None:
    from pantry_mcp.app import configure_logging, serialize_db_access
    from pantry_mcp.server import build_server

    configure_logging(sys.stderr)  # stdout er MCP-protokollen
    server, _ = build_server(settings)
    serialize_db_access(server, anyio.Lock())
    server.run("stdio")


def _serve(settings: Settings, args: argparse.Namespace) -> None:
    from pantry_mcp.app import run

    overrides = {k: v for k, v in (("host", args.host), ("port", args.port)) if v is not None}
    run(dataclasses.replace(settings, **overrides))


def _import_baseline(settings: Settings, args: argparse.Namespace) -> None:
    from pantry_mcp.db import open_db
    from pantry_mcp.domain import PantryError
    from pantry_mcp.services.baseline import import_baseline_csv

    try:
        text = Path(args.csv).read_text(encoding="utf-8-sig")
        conn = open_db(settings.db_path)
        try:
            result = import_baseline_csv(conn, text, dry_run=args.dry_run)
        finally:
            conn.close()
    except (OSError, PantryError) as e:
        sys.exit(f"Fejl: {e}")
    prefix = "Prøvekørsel (intet gemt): " if args.dry_run else ""
    print(f"{prefix}{result['created']} oprettet, {result['updated']} opdateret, {result['unchanged']} uændret.")


def _revoke_all(settings: Settings, _: argparse.Namespace) -> None:
    from pantry_mcp.auth import revoke_all
    from pantry_mcp.db import open_db

    conn = open_db(settings.db_path)
    try:
        n = revoke_all(conn)
    finally:
        conn.close()
    print(f"Slettet: {n['grants']} OAuth-logins ({n['access_tokens']} adgangstokens, "
          f"{n['refresh_tokens']} refresh-tokens) og {n['codes']} ubrugte login-koder.")
    print("Appens cookie-nøgle er skiftet: alle er logget ud af appen.")
    print("PANTRY_TOKEN virker stadig. Skift det, hvis det er sluppet ud.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pantry-mcp",
        description="Lokal MCP-server til husstandens lager. Uden kommando kører den MCP over stdio, som Claude "
        "Desktop og Claude Code starter den.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.set_defaults(func=_stdio)
    sub = parser.add_subparsers(dest="command", metavar="KOMMANDO")

    serve = sub.add_parser("serve", help="Kør HTTP-serveren (MCP på /mcp, Pantry-appen på /app/, /healthz, /api/v1).")
    serve.add_argument("--host", help="Overskriver PANTRY_HOST.")
    serve.add_argument("--port", type=int, help="Overskriver PANTRY_PORT.")
    serve.set_defaults(func=_serve)

    baseline = sub.add_parser("import-baseline", help="Indlæs baseline fra en CSV-fil (kan køres igen uden dubletter).")
    baseline.add_argument("csv", help="Kolonner: name,min_quantity,unit,category,preferred_store,search_term,note.")
    baseline.add_argument("--dry-run", action="store_true", help="Vis resultatet uden at gemme.")
    baseline.set_defaults(func=_import_baseline)

    revoke = sub.add_parser("revoke-all", help="Log alle ud: slet OAuth-tokens og -koder, og skift appens nøgle.")
    revoke.set_defaults(func=_revoke_all)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.from_env()
    except ValueError as e:
        sys.exit(f"pantry-mcp: {e}")
    args.func(settings, args)
