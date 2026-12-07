"""Kom i gang: hvad husstanden vil holde styr på (fokus).

Fokus er ét valg for hele husstanden, så alle telefoner er enige: kun fryseren, fryser og faste
varer, eller det hele. Det afgør, hvilke zonetyper der er i fokus. Intet valg betyder alle
zonetyper, så husstande fra før valget fandtes, ser appen som før.
"""

import sqlite3
from enum import StrEnum

from pantry_mcp import clock
from pantry_mcp.domain import LocationKind, PantryError


class Focus(StrEnum):
    FREEZER = "freezer"
    STAPLES = "staples"
    EVERYTHING = "everything"


FOCUS_ZONES: dict[Focus, tuple[LocationKind, ...]] = {
    Focus.FREEZER: (LocationKind.FREEZER,),
    Focus.STAPLES: (LocationKind.FREEZER, LocationKind.FRIDGE, LocationKind.PANTRY),
    Focus.EVERYTHING: (LocationKind.FREEZER, LocationKind.FRIDGE, LocationKind.PANTRY, LocationKind.STORAGE),
}

FOCUS_LABELS: dict[Focus, str] = {
    Focus.FREEZER: "Kun fryseren",
    Focus.STAPLES: "Fryser og faste varer",
    Focus.EVERYTHING: "Det hele",
}


def get_focus(conn: sqlite3.Connection) -> Focus | None:
    row = conn.execute("SELECT focus FROM household_focus").fetchone()
    return Focus(row["focus"]) if row else None


def set_focus(conn: sqlite3.Connection, focus: str) -> Focus:
    """Gem husstandens fokus. Et nyt valg erstatter det gamle."""
    try:
        chosen = Focus(focus)
    except ValueError:
        raise PantryError(f"Ukendt fokus '{focus}'. Vælg en af: {', '.join(Focus)}.") from None
    conn.execute(
        """INSERT INTO household_focus (id, focus, chosen_at) VALUES (1, ?, ?)
           ON CONFLICT (id) DO UPDATE SET focus = excluded.focus, chosen_at = excluded.chosen_at""",
        (chosen, clock.iso(clock.now())),
    )
    return chosen


def focus_zones(focus: Focus | None) -> tuple[LocationKind, ...]:
    """Zonetyperne i fokus. Uden valg er alle zonetyper i fokus."""
    return FOCUS_ZONES[focus] if focus else tuple(LocationKind)
