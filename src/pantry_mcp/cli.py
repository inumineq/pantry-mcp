"""Indgang: `pantry-mcp` kører stdio. `pantry-mcp serve` kører HTTP.

Nye underkommandoer: tilføj en parser i `build_parser` med `set_defaults(func=...)`.
"""

import argparse
import dataclasses
import sys

import anyio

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pantry-mcp", description="Lokal MCP-server til husstandens lager.")
    parser.set_defaults(func=_stdio)
    sub = parser.add_subparsers(dest="command", metavar="KOMMANDO")

    serve = sub.add_parser("serve", help="Kør HTTP-serveren (MCP på /mcp, /healthz, /api/v1).")
    serve.add_argument("--host", help="Overskriver PANTRY_HOST.")
    serve.add_argument("--port", type=int, help="Overskriver PANTRY_PORT.")
    serve.set_defaults(func=_serve)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(Settings.from_env(), args)
