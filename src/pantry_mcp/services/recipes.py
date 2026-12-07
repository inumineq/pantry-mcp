"""Opskrifter mod lageret: hvad har vi, og træk ingredienserne fra.

En ingrediens er `{name, quantity?, unit?}`. Den findes på lager via produktmatching (bedste lag
først, varer på lager foretrukket) og trækkes fra varerne i rækkefølgen køl/skab før fryser og
derefter kortest holdbarhed. Enheder omregnes kun inden for samme dimension (g/kg, ml/dl/l).
Passer enhederne ikke, sammenlignes antal, og resultatet markeres `uncertain`. Mod vægt eller rumfang
tæller højst én af lagerets enheder.

`find_stock` og `draw` bruges også af madplanen (`services.meals`).
"""

import math
import sqlite3
from typing import Any

from pantry_mcp.domain import LocationKind, PantryError, Source
from pantry_mcp.services import stock
from pantry_mcp.services.matching import match_tiers, words
from pantry_mcp.services.tx import transaction

# Basisvarer, der hverken tjekkes, trækkes fra eller spørges om.
STAPLE_WORDS = frozenset({
    "salt", "havsalt", "flagsalt", "peber", "olie", "olivenolie", "rapsolie", "solsikkeolie", "madolie", "vand",
})

# enhed → (dimension, faktor til grundenheden)
_UNITS: dict[str, tuple[str, float]] = {
    "mg": ("mass", 0.001), "g": ("mass", 1.0), "gram": ("mass", 1.0), "kg": ("mass", 1000.0),
    "kilo": ("mass", 1000.0),
    "ml": ("volume", 1.0), "cl": ("volume", 10.0), "dl": ("volume", 100.0), "l": ("volume", 1000.0),
    "liter": ("volume", 1000.0),
}
_COUNT_ALIASES = {"stk", "stykker", "styk", ""}
_EPS = 1e-9


def is_staple(name: str) -> bool:
    """Salt, peber, olie, vand og lignende: "Olivenolie ekstra jomfru" ja, "peberfrugt" nej."""
    return any(w in STAPLE_WORDS for w in words(name))


def normalize_unit(unit: str | None) -> str:
    key = (unit or "").strip().casefold().rstrip(".")
    return "stk" if key in _COUNT_ALIASES else key


def unit_factor(from_unit: str | None, to_unit: str | None) -> float | None:
    """Faktor, der omregner en mængde i `from_unit` til `to_unit`, eller None, hvis de ikke kan
    sammenlignes (fx "dåse" mod "ml" eller g mod ml)."""
    a, b = normalize_unit(from_unit), normalize_unit(to_unit)
    if a == b:
        return 1.0
    if a in _UNITS and b in _UNITS and _UNITS[a][0] == _UNITS[b][0]:
        return _UNITS[a][1] / _UNITS[b][1]
    return None


def q(x: float) -> float:
    return round(float(x), 6) + 0.0


def find_stock(conn: sqlite3.Connection, name: str) -> tuple[int | None, list[dict[str, Any]], list[str]]:
    """Bedste produkt for `name` og dets aktive varer i trækkerækkefølge, plus andre produkter med
    samme navn på lager (`alternatives`).

    Det første matchlag med hit afgør (eksakt navn slår FTS). Delstrenge bruges ikke, så "ost" ikke
    rammer "Leverpostej". Inden for laget vinder det første produkt, der er på lager.
    """
    for ids in match_tiers(conn, name):
        if not ids:
            continue
        stocked = [pid for pid in ids if product_items(conn, pid)]
        if not stocked:
            return ids[0], [], []
        alternatives = [conn.execute("SELECT name FROM products WHERE id = ?", (pid,)).fetchone()[0]
                        for pid in stocked[1:]]
        return stocked[0], product_items(conn, stocked[0]), alternatives
    return None, [], []


def product_items(conn: sqlite3.Connection, product_id: int) -> list[dict[str, Any]]:
    """Aktive varer for et produkt: køl, skab og lager før fryser, derefter kortest holdbarhed."""
    rows = conn.execute("SELECT id FROM stock_items WHERE product_id = ? AND status = 'active'",
                        (product_id,)).fetchall()
    views = [stock.stock_view(conn, r[0]) for r in rows]
    return sorted(views, key=draw_order)


def draw_order(view: dict[str, Any]) -> tuple:
    return (view["location_kind"] == LocationKind.FREEZER, view["best_before"] is None, view["best_before"] or "",
            view["id"])


def draw(
    items: list[dict[str, Any]], quantity: float, unit: str | None, *, field: str = "quantity"
) -> tuple[list[tuple[dict[str, Any], float]], float, bool]:
    """Fordel `quantity` (i `unit`) over varerne. Beregner kun; skriver intet.

    Returnerer `(træk, taget, uncertain)`: træk er `(vare, mængde i varens enhed)`, taget er den samlede
    mængde i ingrediensens enhed, og uncertain er sand, hvis en enhed ikke kunne omregnes, så der blev
    talt antal. `field` er "quantity" (forbrug) eller "available" (reservation).

    Står den ene enhed for vægt eller rumfang (400 g mod pakker), giver antal ingen mening. Så tages
    højst én af varens enheder, og ingrediensen regnes som dækket.
    """
    takes, remaining, uncertain = [], float(quantity), False
    for item in items:
        if remaining <= _EPS:
            break
        factor = unit_factor(unit, item["unit"])
        one_unit = False
        if factor is None:
            factor, uncertain = 1.0, True
            one_unit = normalize_unit(unit) in _UNITS or normalize_unit(item["unit"]) in _UNITS
        take = q(min(float(item[field]), remaining * factor, 1.0 if one_unit else math.inf))
        if take <= _EPS:
            continue
        takes.append((item, take))
        remaining = 0.0 if one_unit else q(remaining - take / factor)
    return takes, q(quantity - remaining), uncertain


def check_recipe(conn: sqlite3.Connection, ingredients: list[dict[str, Any]]) -> dict[str, Any]:
    """Sammenlign en opskrift med lageret. Svarer med `have`, `partial` (med `missing`) og `missing`.

    Der sammenlignes med `available` (mængde minus reservationer fra madplanen). Basisvarer regnes som
    `have`. En ingrediens uden mængde er `have`, hvis varen findes på lager.
    """
    have, partial, missing = [], [], []
    for ing in _validate(ingredients):
        name, quantity, unit = ing["name"], ing.get("quantity"), ing.get("unit")
        result: dict[str, Any] = {"name": name, "quantity": quantity, "unit": unit}
        if is_staple(name):
            have.append({**result, "staple": True, "note": "Basisvare, antages at være der."})
            continue
        _, items, alternatives = find_stock(conn, name)
        items = [i for i in items if i["available"] > _EPS]
        if alternatives:
            result["alternatives"] = alternatives
        if items:
            result["product"] = items[0]["product"]
            result["stock_item_ids"] = [i["id"] for i in items]
        if not items:
            missing.append({**result, "missing": quantity})
            continue
        if quantity is None:
            have.append({**result, "uncertain": False})
            continue
        _, taken, uncertain = draw(items, quantity, unit, field="available")
        result.update(available=taken, uncertain=uncertain)
        if uncertain:
            result["note"] = ("Enhederne kan ikke omregnes, så der er sammenlignet antal. Mod vægt eller rumfang "
                              "regnes én af lagerets enheder som nok.")
        short = q(quantity - taken)
        if short <= _EPS:
            have.append(result)
        else:
            partial.append({**result, "missing": short})
    return {"have": have, "partial": partial, "missing": missing}


def consume_recipe(
    conn: sqlite3.Connection,
    ingredients: list[dict[str, Any]],
    *,
    source: str = Source.MCP,
    actor: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Træk en opskrifts ingredienser fra lageret via `consume_stock`. Basisvarer springes over.

    Svar: `consumed` (pr. ingrediens med `taken`, `shortfall`, `uncertain` og varerne efter),
    `skipped` (basisvarer og ingredienser uden mængde) og `missing` (ikke på lager).
    """
    consumed, skipped, missing = [], [], []
    with transaction(conn, dry_run=dry_run):
        for ing in _validate(ingredients):
            name, quantity, unit = ing["name"], ing.get("quantity"), ing.get("unit")
            if is_staple(name):
                skipped.append({"name": name, "reason": "basisvare"})
                continue
            if quantity is None:
                skipped.append({"name": name, "reason": "ingen mængde angivet"})
                continue
            _, items, _ = find_stock(conn, name)
            takes, taken, uncertain = draw(items, quantity, unit)
            if not takes:
                missing.append({"name": name, "quantity": quantity, "unit": unit})
                continue
            for item, amount in takes:
                stock.consume_stock(conn, item["id"], amount, source=source, actor=actor)
            consumed.append({
                "name": name, "product": takes[0][0]["product"], "planned": quantity, "unit": unit, "taken": taken,
                "shortfall": q(quantity - taken), "uncertain": uncertain,
                "items": [stock.stock_view(conn, item["id"]) for item, _ in takes],
            })
    return {"consumed": consumed, "skipped": skipped, "missing": missing, "dry_run": dry_run}


def _validate(ingredients: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not ingredients:
        raise PantryError("Opskriften har ingen ingredienser.")
    out = []
    for ing in ingredients:
        name = str(ing.get("name") or "").strip()
        if not name:
            raise PantryError("Hver ingrediens skal have et navn.")
        quantity = ing.get("quantity")
        if quantity is not None and (isinstance(quantity, bool) or not math.isfinite(quantity) or quantity <= 0):
            raise PantryError(f"Mængden for '{name}' skal være et tal større end 0.")
        out.append({**ing, "name": name, "quantity": None if quantity is None else float(quantity)})
    return out
