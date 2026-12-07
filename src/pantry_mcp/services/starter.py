"""Kom i gang: hvad husstanden vil holde styr på (fokus), og startpakken.

Fokus er ét valg for hele husstanden, så alle telefoner er enige: kun fryseren, fryser og faste
varer, eller det hele. Det afgør, hvilke zonetyper der er i fokus. Intet valg betyder alle
zonetyper, så husstande fra før valget fandtes, ser appen som før.

Startpakken (`data/starter_pack.json`) er typiske basisvarer, som husstanden sætter flueben ved.
Fokus afgør kun, hvad der tilbydes. `apply` lægger de valgte på lager og giver dem en baseline.
Navnene går gennem produktmatchingen, så et kendt produkt ("Letmælk 1,5% øko.") genbruges i stedet
for at blive oprettet igen, og en gentagelse lægger intet nyt ind.
"""

import functools
import json
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from importlib import resources
from typing import Any

from pantry_mcp import clock
from pantry_mcp.domain import Ambiguous, LocationKind, PantryError, Source
from pantry_mcp.services import baseline, matching, stock
from pantry_mcp.services.tx import transaction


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


# --- startpakken -------------------------------------------------------------


@dataclass(frozen=True)
class StarterItem:
    name: str
    zone: LocationKind
    quantity: float
    unit: str  # antal pakker (pose, dåse, stk), ikke mængde, ligesom ordreimport
    category: str
    min_quantity: float
    variant: str | None  # None: grundlisten


@dataclass(frozen=True)
class StarterPack:
    variants: dict[str, str]
    items: tuple[StarterItem, ...]

    def find(self, name: str) -> StarterItem:
        key = name.strip().casefold()
        for item in self.items:
            if item.name.casefold() == key:
                return item
        raise PantryError(f"'{name}' er ikke i startpakken.")


@functools.cache
def pack() -> StarterPack:
    raw = json.loads((resources.files("pantry_mcp") / "data" / "starter_pack.json").read_text(encoding="utf-8"))
    items = tuple(
        StarterItem(name=i["name"], zone=LocationKind(i["zone"]), quantity=float(i["quantity"]), unit=i["unit"],
                    category=i["category"], min_quantity=float(i.get("min", 1)), variant=i.get("variant"))
        for i in raw["items"]
    )
    return StarterPack(variants=raw["variants"], items=items)


def offer(conn: sqlite3.Connection) -> dict[str, Any]:
    """Det, startpakken tilbyder husstanden lige nu.

    Svar: `{focus, sections: [{kind, zone, items}], variants: [{key, title, items}]}`. Hver vare er
    `{name, quantity, unit, zone, on_stock}`. Kun zonetyper i fokus, som husstanden har en zone til,
    i zonernes rækkefølge. `unit` og `on_stock` kommer fra `apply` med `dry_run`, så siden viser det,
    der faktisk ville ske: et kendt produkt beholder sin enhed.
    """
    focus = get_focus(conn)
    zones = {kind: z for kind, z in _first_zones(conn).items() if kind in focus_zones(focus)}
    items = [i for i in pack().items if i.zone in zones]
    plans = apply(conn, [i.name for i in items], source=Source.APP, dry_run=True)["items"] if items else []
    plan = {p["name"]: p for p in plans}

    def view(item: StarterItem) -> dict[str, Any]:
        return {"name": item.name, "quantity": item.quantity, "unit": plan[item.name]["unit"],
                "zone": zones[item.zone]["name"], "on_stock": plan[item.name]["status"] == "on_stock"}

    sections = [{"kind": kind, "zone": z["name"], "items": [view(i) for i in items if i.zone == kind and not i.variant]}
                for kind, z in zones.items()]
    variants = [{"key": key, "title": title, "items": [view(i) for i in items if i.variant == key]}
                for key, title in pack().variants.items()]
    return {"focus": focus, "sections": [s for s in sections if s["items"]],
            "variants": [v for v in variants if v["items"]]}


def apply(conn: sqlite3.Connection, names: list[str], *, source: str, actor: str | None = None,
          dry_run: bool = False) -> dict[str, Any]:
    """Læg de valgte varer fra startpakken på lager, og giv dem en baseline.

    Hvert navn skal stå i startpakken, ellers `PantryError`, og intet skrives. Et produkt, der
    allerede ligger på lager, røres ikke, og en eksisterende baseline beholdes, så en gentagelse
    lægger intet nyt ind. Passer et navn på flere produkter, springes varen over med kandidaterne.

    Svar: `{items: [{name, product, status, unit, stock, baseline, candidates}], counts: {added,
    on_stock, ambiguous, baseline_added}, dry_run}`. `status` er "added", "on_stock" eller
    "ambiguous". `stock` er den nye vare (`stock_view`), ellers None. `baseline` er "added",
    "exists" eller None (tvetydig).
    """
    chosen = list(dict.fromkeys(pack().find(name) for name in names))
    if not chosen:
        raise PantryError("Vælg mindst én vare fra startpakken.")
    zones = _first_zones(conn)
    homeless = [i for i in chosen if i.zone not in zones]
    if homeless:
        raise PantryError("Der er ingen zone til " + ", ".join(f"{i.name} ({i.zone})" for i in homeless) + ".")
    with transaction(conn, dry_run=dry_run):
        results = [_apply_one(conn, item, zones[item.zone]["id"], source=source, actor=actor) for item in chosen]
    counts = {
        "added": sum(r["status"] == "added" for r in results),
        "on_stock": sum(r["status"] == "on_stock" for r in results),
        "ambiguous": sum(r["status"] == "ambiguous" for r in results),
        "baseline_added": sum(r["baseline"] == "added" for r in results),
    }
    return {"items": results, "counts": counts, "dry_run": dry_run}


def _first_zones(conn: sqlite3.Connection) -> dict[LocationKind, dict[str, Any]]:
    """Husstandens første zone af hver type, i zonernes rækkefølge. Startpakken lægger varerne der."""
    zones: dict[LocationKind, dict[str, Any]] = {}
    for z in stock.list_locations(conn):
        zones.setdefault(LocationKind(z["kind"]), z)
    return zones


def _apply_one(conn: sqlite3.Connection, item: StarterItem, location_id: int, *, source: str,
               actor: str | None) -> dict[str, Any]:
    try:
        product_id = matching.resolve_product(conn, name=item.name, create=True,
                                              defaults={"category": item.category, "default_unit": item.unit})
    except Ambiguous as e:
        return {"name": item.name, "product": None, "status": "ambiguous", "unit": item.unit, "stock": None,
                "baseline": None, "candidates": e.candidates}
    product = conn.execute("SELECT name, default_unit FROM products WHERE id = ?", (product_id,)).fetchone()
    name, unit = product["name"], product["default_unit"]
    on_stock = conn.execute("SELECT 1 FROM stock_items WHERE product_id = ? AND status = 'active'",
                            (product_id,)).fetchone() is not None
    added = None
    if not on_stock:
        line = {"name": name, "quantity": item.quantity, "unit": unit, "location": location_id,
                "category": item.category}
        added = stock.add_stock(conn, [line], source=source, actor=actor)["items"][0]
    has_baseline = conn.execute("SELECT 1 FROM baseline WHERE product_id = ?", (product_id,)).fetchone() is not None
    if not has_baseline:
        baseline.manage_baseline(conn, "add", name=name, min_quantity=item.min_quantity, unit=unit)
    return {"name": item.name, "product": name, "status": "on_stock" if on_stock else "added", "unit": unit,
            "stock": added, "baseline": "exists" if has_baseline else "added", "candidates": []}
