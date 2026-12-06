"""Zoner: tilføj, omdøb, fjern og sortér husstandens egne zoner.

Zonetypen (`kind`) styrer holdbarhed ved flytning, label-bogstav og hvornår en vare bliver
ubekræftet. Navnet er frit. Skrivende funktioner tager `dry_run` og returnerer
`{"location": ..., "locations": [...], "dry_run": bool}` med zonerne efter ændringen.
"""

import sqlite3
from typing import Any

from pantry_mcp.domain import LocationKind, PantryError
from pantry_mcp.services.stock import list_locations, resolve_location
from pantry_mcp.services.tx import transaction

_SORT_STEP = 10
_KINDS = ", ".join(f"{k.value}" for k in LocationKind)


def add_location(conn: sqlite3.Connection, name: str, kind: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Opret en zone sidst i rækkefølgen. `kind` er fridge, freezer, pantry eller storage."""
    name = _valid_name(conn, name)
    kind = _valid_kind(kind)
    with transaction(conn, dry_run=dry_run):
        last = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM locations").fetchone()[0]
        cur = conn.execute(
            "INSERT INTO locations (name, kind, sort_order) VALUES (?, ?, ?)", (name, kind, last + _SORT_STEP)
        )
        return _result(conn, cur.lastrowid, dry_run)


def rename_location(
    conn: sqlite3.Connection, ref: str | int, new_name: str, *, dry_run: bool = False
) -> dict[str, Any]:
    """Giv en zone et nyt navn. Varerne bliver liggende."""
    loc = resolve_location(conn, ref)
    new_name = _valid_name(conn, new_name, ignore_id=loc["id"])
    with transaction(conn, dry_run=dry_run):
        conn.execute("UPDATE locations SET name = ? WHERE id = ?", (new_name, loc["id"]))
        return _result(conn, loc["id"], dry_run)


def remove_location(conn: sqlite3.Connection, ref: str | int, *, dry_run: bool = False) -> dict[str, Any]:
    """Fjern en tom zone. Ligger der varer i den, skal de flyttes først."""
    loc = resolve_location(conn, ref)
    active, total = conn.execute(
        "SELECT COALESCE(SUM(status = 'active'), 0), COUNT(*) FROM stock_items WHERE location_id = ?", (loc["id"],)
    ).fetchone()
    if active:
        raise PantryError(
            f"Zonen '{loc['name']}' har {active} vare(r) på lager. Flyt dem med move_stock først, og prøv igen."
        )
    if total:
        raise PantryError(
            f"Zonen '{loc['name']}' indgår i historikken for {total} brugte eller kasserede varer og kan ikke "
            "fjernes uden at miste den. Omdøb den i stedet, hvis navnet ikke passer."
        )
    if conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0] <= 1:
        raise PantryError("Lageret skal have mindst én zone.")
    removed = {"id": loc["id"], "name": loc["name"], "kind": loc["kind"]}
    with transaction(conn, dry_run=dry_run):
        conn.execute("DELETE FROM locations WHERE id = ?", (loc["id"],))
        return {"location": removed, "removed": True, "locations": list_locations(conn), "dry_run": dry_run}


def reorder_locations(
    conn: sqlite3.Connection, order: list[str | int], *, dry_run: bool = False
) -> dict[str, Any]:
    """Sortér zonerne. De nævnte kommer først i den givne rækkefølge, resten følger i nuværende orden."""
    if not order:
        raise PantryError("Angiv zonerne i den ønskede rækkefølge.")
    ids: list[int] = []
    for ref in order:
        loc_id = resolve_location(conn, ref)["id"]
        if loc_id in ids:
            raise PantryError(f"Zonen '{ref}' er nævnt mere end én gang.")
        ids.append(loc_id)
    rest = [r["id"] for r in conn.execute("SELECT id FROM locations ORDER BY sort_order, id") if r["id"] not in ids]
    with transaction(conn, dry_run=dry_run):
        for i, loc_id in enumerate(ids + rest, start=1):
            conn.execute("UPDATE locations SET sort_order = ? WHERE id = ?", (i * _SORT_STEP, loc_id))
        return {"locations": list_locations(conn), "dry_run": dry_run}


# --- hjælpere ------------------------------------------------------------------


def _valid_name(conn: sqlite3.Connection, name: str | None, *, ignore_id: int | None = None) -> str:
    name = (name or "").strip()
    if not name:
        raise PantryError("Zonen skal have et navn.")
    if name.isdigit():
        raise PantryError("Et zonenavn kan ikke kun være tal (tal bruges som id).")
    # casefold i Python, fordi SQLites lower() ikke kender æ, ø og å.
    for row in conn.execute("SELECT id, name FROM locations"):
        if row["id"] != ignore_id and row["name"].casefold() == name.casefold():
            raise PantryError(f"Der findes allerede en zone, der hedder '{row['name']}'.")
    return name


def _valid_kind(kind: str | None) -> str:
    try:
        return LocationKind((kind or "").strip().lower()).value
    except ValueError:
        raise PantryError(
            f"Ukendt zonetype '{kind}'. Vælg en af: {_KINDS} (køl, frys, skab/tørvarer, lager/depot)."
        ) from None


def _result(conn: sqlite3.Connection, loc_id: int, dry_run: bool) -> dict[str, Any]:
    locations = list_locations(conn)
    return {"location": next(loc for loc in locations if loc["id"] == loc_id), "locations": locations,
            "dry_run": dry_run}
