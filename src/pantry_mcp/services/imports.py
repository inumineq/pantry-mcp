"""Import af indkøb (ordrer, kvitteringer) til lageret.

Kildeformatet er neutralt: en liste af linjer `{name, quantity, product_ref?, ean?, unit?, category?,
best_before?, skip?, product_id?}`. Hver linje matches med `matching.resolve_product`, får et
lokationsforslag og lægges ind via `stock.add_stock(source="import")`.

Tvetydighed: en linje, hvis navn passer på flere produkter, importeres aldrig stille. Kalderen
afgør den ved at sætte `product_id` på linjen. Mangler det ved `dry_run=False`, afvises hele
importen med `NeedsResolution`, der lister linjerne og deres kandidater. Det valgte produkt
gemmes som alias (butiksreference og navn), så samme vare matcher direkte næste gang.
"""

import json
import sqlite3
from typing import Any

from pantry_mcp import clock
from pantry_mcp.domain import Ambiguous, LocationKind, PantryError, Source
from pantry_mcp.services import matching, stock
from pantry_mcp.services.tx import transaction

DEFAULT_UNIT = "pakke"  # kilder angiver antal pakker, ikke mængde (docs/handlemcp-format.md)

# Kategori → zonetype. Nøgleordet skal indgå i kategorien (små bogstaver), fx "Mejeri og æg".
CATEGORY_KINDS: list[tuple[str, LocationKind]] = [
    ("frost", LocationKind.FREEZER),
    ("frys", LocationKind.FREEZER),
    ("mejeri", LocationKind.FRIDGE),
    ("kød", LocationKind.FRIDGE),
    ("fisk", LocationKind.FRIDGE),
    ("frugt", LocationKind.FRIDGE),
    ("grønt", LocationKind.FRIDGE),
    ("køl", LocationKind.FRIDGE),
    ("kolonial", LocationKind.PANTRY),
]


class NeedsResolution(PantryError):
    """Importen har tvetydige linjer uden `product_id`. `lines` er `[{line, name, candidates}]`."""

    def __init__(self, lines: list[dict[str, Any]]):
        listed = "; ".join(f"linje {u['line']} '{u['name']}'" for u in lines)
        super().__init__(
            f"Importen er ikke gemt: {len(lines)} linje(r) passer på flere varer ({listed}). "
            "Sæt product_id på linjerne, og prøv igen."
        )
        self.lines = lines


def suggest_location(conn: sqlite3.Connection, product_id: int | None, category: str | None) -> sqlite3.Row:
    """Foreslået zone: hvor produktet sidst lå, ellers kategori-tabellen, ellers første skab."""
    if product_id is not None:
        row = conn.execute(
            """SELECT l.* FROM stock_items s JOIN locations l ON l.id = s.location_id
               WHERE s.product_id = ? ORDER BY s.added_at DESC, s.id DESC LIMIT 1""",
            (product_id,),
        ).fetchone()
        if row:
            return row
    kind = _kind_for_category(category) or LocationKind.PANTRY
    return _first_of_kind(conn, kind)


def import_items(
    conn: sqlite3.Connection,
    source: str,
    external_ref: str,
    lines: list[dict[str, Any]],
    *,
    location_overrides: dict[str, str] | None = None,
    actor: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Importér en ordre. `source` (fx "handle:nemlig") er præfiks for butiksreferencer.

    Svaret har én række pr. linje (`line` er 1-baseret): `status` er `matched`, `new`, `ambiguous`
    eller `skipped`, plus produkt, foreslået zone, kandidater ved tvetydighed og varen, som den
    (ville) ligge på lager. `location_overrides` mapper linjenummer, product_ref eller navn til en
    zone. Samme `(source, external_ref)` to gange giver `PantryError`.
    """
    source, external_ref = (source or "").strip(), str(external_ref or "").strip()
    if not source or not external_ref:
        raise PantryError("Angiv både source og external_ref (fx ordrens id).")
    if not lines:
        raise PantryError("Ordren har ingen linjer.")
    overrides = {str(k).strip().casefold(): v for k, v in (location_overrides or {}).items()}

    with transaction(conn, dry_run=dry_run):
        if conn.execute("SELECT 1 FROM imports WHERE source = ? AND external_ref = ?",
                        (source, external_ref)).fetchone():
            raise PantryError(f"Ordren {external_ref} fra {source} er allerede importeret.")

        planned = [_plan(conn, n, line, source, overrides) for n, line in enumerate(lines, start=1)]
        unresolved = [{"line": p["line"], "name": p["name"], "candidates": p["candidates"]}
                      for p in planned if p["status"] == "ambiguous"]
        if unresolved and not dry_run:
            raise NeedsResolution(unresolved)

        to_add = [p for p in planned if p["status"] in ("matched", "new")]
        if to_add:
            items = [{**p.pop("_item"), "source_ref": f"{source}:{external_ref}"} for p in to_add]
            added = stock.add_stock(conn, items, source=Source.IMPORT, actor=actor, ref_source=source)["items"]
            for p, view in zip(to_add, added, strict=True):
                p["item"] = view
                if p["status"] == "new" and not dry_run:
                    p["product_id"] = view["product_id"]
        for p in planned:
            p.pop("_item", None)

        import_id = None
        if not dry_run:
            raw = {"source": source, "external_ref": external_ref, "lines": lines,
                   "result": [{"line": p["line"], "status": p["status"], "product_id": p["product_id"],
                               "stock_item_id": p.get("item", {}).get("id")} for p in planned]}
            import_id = conn.execute(
                "INSERT INTO imports (source, external_ref, imported_at, raw_json) VALUES (?, ?, ?, ?)",
                (source, external_ref, clock.iso(clock.now()), json.dumps(raw, ensure_ascii=False)),
            ).lastrowid

    counts = {s: sum(p["status"] == s for p in planned) for s in ("matched", "new", "ambiguous", "skipped")}
    return {"source": source, "external_ref": external_ref, "import_id": import_id, "lines": planned,
            "counts": counts, "dry_run": dry_run}


# --- intern ------------------------------------------------------------------


def _plan(conn: sqlite3.Connection, n: int, line: dict[str, Any], source: str,
          overrides: dict[str, str]) -> dict[str, Any]:
    """Match én linje og forbered varen til `add_stock`. Skriver kun aliaser."""
    name = str(line.get("name") or "").strip()
    product_ref = str(line["product_ref"]).strip() if line.get("product_ref") not in (None, "") else None
    plan: dict[str, Any] = {"line": n, "name": name, "quantity": line.get("quantity"), "product_ref": product_ref,
                            "status": None, "product_id": None, "product": None, "location": None,
                            "unit": None, "candidates": []}
    if line.get("skip"):
        plan["status"] = "skipped"
        return plan
    if not name:
        raise PantryError(f"Linje {n} mangler et navn.")

    product_id = None
    if line.get("product_id") is not None:
        product_id = _choose(conn, int(line["product_id"]), name, product_ref, source, n)
    else:
        try:
            product_id = matching.resolve_product(conn, name=name, product_ref=product_ref, source=source,
                                                  ean=line.get("ean"))
        except Ambiguous as e:
            plan.update(status="ambiguous", candidates=e.candidates)
            return plan
        except PantryError:
            product_id = None  # ukendt: oprettes af add_stock

    product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone() if product_id else None
    category = line.get("category") or (product["category"] if product else None)
    unit = line.get("unit") or (product["default_unit"] if product else DEFAULT_UNIT)
    location = _override(conn, overrides, n, product_ref, name) or suggest_location(conn, product_id, category)

    item = {"name": product["name"] if product else name, "quantity": line.get("quantity"), "unit": unit,
            "location": location["id"], "category": category, "product_ref": product_ref, "ean": line.get("ean"),
            "best_before": line.get("best_before")}
    plan.update(status="matched" if product else "new", product_id=product_id,
                product=product["name"] if product else name, location=location["name"], unit=unit,
                _item={k: v for k, v in item.items() if v is not None})
    return plan


def _choose(conn: sqlite3.Connection, product_id: int, name: str, product_ref: str | None, source: str,
            n: int) -> int:
    """Kalderens valg af produkt. Gem det som alias, så linjen matcher direkte næste gang."""
    if not conn.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone():
        raise PantryError(f"Linje {n}: der findes intet produkt med id {product_id}.")
    if product_ref:
        conn.execute(
            """INSERT INTO aliases (product_id, kind, value) VALUES (?, 'store_ref', ?)
               ON CONFLICT (kind, value) DO UPDATE SET product_id = excluded.product_id""",
            (product_id, f"{source}:{product_ref}"),
        )
    exact = next(matching.match_tiers(conn, name), [])
    if not exact:
        conn.execute("INSERT OR IGNORE INTO aliases (product_id, kind, value) VALUES (?, 'name', ?)",
                     (product_id, name))
    return product_id


def _override(conn: sqlite3.Connection, overrides: dict[str, str], n: int, product_ref: str | None,
              name: str) -> sqlite3.Row | None:
    for key in (str(n), product_ref, name):
        if key and key.casefold() in overrides:
            return stock.resolve_location(conn, overrides[key.casefold()])
    return None


def _kind_for_category(category: str | None) -> LocationKind | None:
    text = (category or "").casefold()
    for keyword, kind in CATEGORY_KINDS:
        if keyword in text:
            return kind
    return None


def _first_of_kind(conn: sqlite3.Connection, kind: LocationKind) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM locations ORDER BY kind = ? DESC, kind = 'pantry' DESC, sort_order, id LIMIT 1", (str(kind),)
    ).fetchone()
    if row is None:
        raise PantryError("Der er ingen zoner. Opret mindst én zone først.")
    return row
