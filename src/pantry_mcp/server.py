"""Bygger MCP-serveren. Listen over moduler er fast; arbejdspakker udfylder deres eget modul."""

from mcp.server.mcpserver import MCPServer

from pantry_mcp import __version__
from pantry_mcp.config import Settings
from pantry_mcp.db import open_db
from pantry_mcp.tools import Context, imports, locations, meals, resources, stock

INSTRUCTIONS = """Pantry holder styr på husstandens lager: køleskab, fryser, skabe og lager.
Mængder er estimater. Skrivende tools har dry_run; brug det før større ændringer.
Ved status "ambiguous" skal du spørge brugeren, hvilken kandidat der menes."""


def build_server(settings: Settings, ctx: Context | None = None) -> tuple[MCPServer, Context]:
    ctx = ctx or Context(conn=open_db(settings.db_path), settings=settings)
    server = MCPServer(name="pantry", version=__version__, instructions=INSTRUCTIONS)
    for module in (stock, locations, imports, meals, resources):
        module.register(server, ctx)
    return server, ctx
