"""Tool til at tilpasse zonerne (WP8). Tyndt: oversæt argumenter, kald `services.locations`."""

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from pantry_mcp.domain import PantryError, ok
from pantry_mcp.services import locations
from pantry_mcp.tools import Context, guarded


def register(server: MCPServer, ctx: Context) -> None:
    conn = ctx.conn

    @server.tool()
    @guarded
    def manage_locations(
        action: Literal["add", "rename", "remove", "reorder"],
        name: str | None = None,
        kind: Literal["fridge", "freezer", "pantry", "storage"] | None = None,
        new_name: str | None = None,
        order: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Tilpas lagerets zoner til husstanden: tilføj, omdøb, fjern eller sortér.

        - add: `name` og `kind` (fridge=køl, freezer=fryser, pantry=skab/tørvarer, storage=lager/depot).
          Typen styrer holdbarhed og hvor ofte varer skal bekræftes, så vælg den, der passer.
          Eksempel: name="Fryser i garagen", kind="freezer".
        - rename: `name` (nuværende navn eller id) og `new_name`.
        - remove: `name`. Kun tomme zoner kan fjernes; flyt varerne med move_stock først.
        - reorder: `order` med zonenavne i den ønskede rækkefølge. Unævnte zoner kommer bagefter.
        Svarer med alle zoner efter ændringen. Brug dry_run=true for at se resultatet uden at gemme."""
        if action == "reorder":
            return ok(**locations.reorder_locations(conn, order or [], dry_run=dry_run))
        if not name:
            raise PantryError(f"Angiv `name` for {action}.")
        if action == "add":
            if not kind:
                raise PantryError("Angiv `kind` for en ny zone: fridge, freezer, pantry eller storage.")
            return ok(**locations.add_location(conn, name, kind, dry_run=dry_run))
        if action == "rename":
            return ok(**locations.rename_location(conn, name, new_name or "", dry_run=dry_run))
        return ok(**locations.remove_location(conn, name, dry_run=dry_run))
