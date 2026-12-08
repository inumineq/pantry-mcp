"""Baseline (det, husstanden altid vil have på lager) og indkøbsforslag.

En baseline gælder enten ét produkt eller en hel kategori. Forslag regnes som baseline minus
`available` (mængde minus det, planlagte retter har reserveret). En kategori summerer alle aktive
varer, hvis produkt har kategorien. Kun varer i samme enhed som baselinen tæller med. Ligger der
noget i en anden enhed, markeres forslaget som usikkert i stedet for at gætte en omregning.
"""

import csv
import io
import math
import sqlite3
from typing import Any

from pantry_mcp.domain import PantryError
from pantry_mcp.services import matching, stock
from pantry_mcp.services.tx import transaction

ACTIONS = ("add", "update", "remove", "list")
FIELDS = ("min_quantity", "unit", "preferred_store", "search_term", "note")
CSV_COLUMNS = ("name", "min_quantity", "unit", "category", "preferred_store", "search_term", "note")

_VIEW_SQL = """SELECT b.*, p.name AS product FROM baseline b LEFT JOIN products p ON p.id = b.product_id"""


def list_baseline(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(_VIEW_SQL + " ORDER BY COALESCE(p.name, b.category) COLLATE NOCASE, b.id").fetchall()
    return [_view(r) for r in rows]


def baseline_view(conn: sqlite3.Connection, baseline_id: int) -> dict[str, Any]:
    row = conn.execute(_VIEW_SQL + " WHERE b.id = ?", (baseline_id,)).fetchone()
    if row is None:
        raise PantryError(f"Der findes ingen baseline med id {baseline_id}.")
    return _view(row)


def manage_baseline(
    conn: sqlite3.Connection,
    action: str,
    *,
    baseline_id: int | None = None,
    name: str | None = None,
    category: str | None = None,
    min_quantity: float | None = None,
    unit: str | None = None,
    preferred_store: str | None = None,
    search_term: str | None = None,
    note: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Tilføj, ret, fjern eller vis baseline-linjer.

    `add`: `name` (et produkt, oprettes hvis ukendt) eller kun `category` (hele kategorien), plus
    `min_quantity` og `unit`. Findes der allerede en linje for produktet/kategorien, er det en fejl.
    `update`: `baseline_id` eller `name`/`category` til at finde linjen, og felterne, der skal ændres.
    `remove`: `baseline_id` eller `name`/`category`. `list`: alle linjer.
    """
    if action not in ACTIONS:
        raise PantryError(f"Ukendt handling '{action}'. Brug en af: {', '.join(ACTIONS)}.")
    if action == "list":
        return {"baseline": list_baseline(conn), "dry_run": dry_run}
    fields = {"min_quantity": min_quantity, "unit": unit, "preferred_store": preferred_store,
              "search_term": search_term, "note": note}
    with transaction(conn, dry_run=dry_run):
        if action == "add":
            product_id, cat = _target(conn, name, category, create=True, unit=unit)
            if _find(conn, product_id, cat) is not None:
                raise PantryError(f"'{name or category}' har allerede en baseline. Brug action='update'.")
            changed = _insert(conn, product_id, cat, fields)
        else:
            changed = baseline_id if baseline_id is not None else _require(conn, name, category)
            current = baseline_view(conn, changed)
            if action == "remove":
                conn.execute("DELETE FROM baseline WHERE id = ?", (changed,))
                return {"baseline": [current], "removed": True, "dry_run": dry_run}
            _update(conn, changed, fields)
        view = baseline_view(conn, changed)
    return {"baseline": [view], "dry_run": dry_run}


def get_shopping_suggestions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Det, der mangler for at nå baselinen. Hvert forslag:
    `{name, missing, unit, search_term, preferred_store, have, uncertain, other_units, baseline_id,
    category, unconfirmed}`. `unconfirmed` indeholder id, disponibel mængde og zone for poster, der
    stadig tæller med, men bør tjekkes først.

    `have` er tilgængelig mængde i baselinens enhed. `uncertain=True` betyder, at der også ligger
    noget i andre enheder (`other_units`), som ikke er regnet med.
    """
    items = stock.list_stock(conn)
    location_ids = {row["id"]: row["location_id"] for row in conn.execute(
        "SELECT s.id, s.location_id FROM stock_items s WHERE s.status = 'active'")}
    suggestions = []
    for b in list_baseline(conn):
        if b["product_id"] is not None:
            pool = [i for i in items if i["product_id"] == b["product_id"]]
        else:
            pool = [i for i in items if _key(i["category"]) == _key(b["category"])]
        unit = _unit(b["unit"])
        have = sum(i["available"] for i in pool if _unit(i["unit"]) == unit)
        other: dict[str, float] = {}
        for i in pool:
            if _unit(i["unit"]) != unit and i["available"] > 0:
                other[i["unit"]] = other.get(i["unit"], 0.0) + i["available"]
        missing = _q(b["min_quantity"] - have)
        if missing <= 0:
            continue
        suggestions.append({
            "name": b["name"],
            "missing": missing,
            "unit": b["unit"],
            "search_term": b["search_term"] or b["name"],
            "preferred_store": b["preferred_store"],
            "have": _q(have),
            "uncertain": bool(other),
            "other_units": [{"quantity": _q(q), "unit": u} for u, q in other.items()],
            "baseline_id": b["id"],
            "category": b["category"],
            "unconfirmed": [
                {"stock_item_id": i["id"], "quantity": _q(i["available"]), "unit": i["unit"],
                 "location": i["location"], "location_id": location_ids[i["id"]]}
                for i in pool if i["unconfirmed"] and i["available"] > 0 and _unit(i["unit"]) == unit
            ],
        })
    return suggestions


def import_baseline_csv(conn: sqlite3.Connection, text: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Indlæs baseline fra CSV med kolonnerne `name,min_quantity,unit,category,preferred_store,
    search_term,note`. Komma eller semikolon som skilletegn.

    Idempotent: en række med `name` hører til produktet (oprettes med `category`, hvis ukendt), en
    række uden `name` til hele `category`. Findes linjen, opdateres den; ellers oprettes den. En
    genkørsel giver derfor ingen dubletter. Svar: `{created, updated, unchanged, baseline}`.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")), dialect=_dialect(text))
    header = [(h or "").strip().casefold() for h in reader.fieldnames or []]
    missing = [c for c in ("min_quantity", "unit") if c not in header]
    if missing or not {"name", "category"} & set(header):
        raise PantryError(f"CSV'en skal have kolonnerne {','.join(CSV_COLUMNS)}.")
    reader.fieldnames = header

    counts = {"created": 0, "updated": 0, "unchanged": 0}
    with transaction(conn, dry_run=dry_run):
        for n, row in enumerate(reader, start=2):
            row = {k: (v or "").strip() for k, v in row.items() if k}
            if not any(row.values()):
                continue
            name, category = row.get("name") or None, row.get("category") or None
            if not name and not category:
                raise PantryError(f"Række {n}: angiv name eller category.")
            fields = {"min_quantity": _number(row.get("min_quantity"), n), "unit": row.get("unit") or None,
                      "preferred_store": row.get("preferred_store") or None,
                      "search_term": row.get("search_term") or None, "note": row.get("note") or None}
            product_id, cat = _target(conn, name, category if not name else None, create=True,
                                      product_category=category, unit=fields["unit"])
            existing = _find(conn, product_id, cat)
            if existing is None:
                _insert(conn, product_id, cat, fields)
                counts["created"] += 1
            elif _update(conn, existing, fields, clear_empty=True):
                counts["updated"] += 1
            else:
                counts["unchanged"] += 1
        views = list_baseline(conn)
    return {**counts, "baseline": views, "dry_run": dry_run}


# --- intern ------------------------------------------------------------------


def _view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": "product" if row["product_id"] is not None else "category",
        "name": row["product"] if row["product_id"] is not None else row["category"],
        "product_id": row["product_id"],
        "category": row["category"],
        "min_quantity": float(row["min_quantity"]),
        "unit": row["unit"],
        "preferred_store": row["preferred_store"],
        "search_term": row["search_term"],
        "note": row["note"],
    }


def _q(x: float) -> float:
    return round(float(x), 6) + 0.0


def _key(text: str | None) -> str:
    return (text or "").strip().casefold()


def _unit(text: str | None) -> str:
    return _key(text).rstrip(".")


def _target(conn: sqlite3.Connection, name: str | None, category: str | None, *, create: bool,
            product_category: str | None = None, unit: str | None = None) -> tuple[int | None, str | None]:
    """(product_id, None) for et navn, (None, kategori) for en kategori. Nye produkter får kategori og enhed."""
    if name and name.strip():
        defaults = {"category": product_category or category, "default_unit": unit}
        product_id = matching.resolve_product(conn, name=name.strip(), create=create, defaults=defaults)
        return product_id, None
    if category and category.strip():
        return None, category.strip()
    raise PantryError("Angiv enten name (et produkt) eller category (en hel kategori).")


def _find(conn: sqlite3.Connection, product_id: int | None, category: str | None) -> int | None:
    if product_id is not None:
        row = conn.execute("SELECT id FROM baseline WHERE product_id = ?", (product_id,)).fetchone()
    else:
        row = conn.execute("SELECT id FROM baseline WHERE product_id IS NULL AND category = ? COLLATE NOCASE",
                           (category,)).fetchone()
    return row["id"] if row else None


def _require(conn: sqlite3.Connection, name: str | None, category: str | None) -> int:
    product_id, cat = _target(conn, name, category, create=False)
    found = _find(conn, product_id, cat)
    if found is None:
        raise PantryError(f"'{name or category}' har ingen baseline.")
    return found


def _insert(conn: sqlite3.Connection, product_id: int | None, category: str | None, fields: dict[str, Any]) -> int:
    if fields["min_quantity"] is None or not fields["unit"]:
        raise PantryError("En ny baseline skal have min_quantity og unit.")
    _check_quantity(fields["min_quantity"])
    return conn.execute(
        """INSERT INTO baseline (product_id, category, min_quantity, unit, preferred_store, search_term, note)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (product_id, category, float(fields["min_quantity"]), fields["unit"].strip(), fields["preferred_store"],
         fields["search_term"], fields["note"]),
    ).lastrowid


def _update(conn: sqlite3.Connection, baseline_id: int, fields: dict[str, Any], *, clear_empty: bool = False) -> bool:
    """Sæt de givne felter og svar, om noget ændrede sig.

    `clear_empty` (CSV) sætter også tomme valgfrie felter til NULL."""
    if fields.get("min_quantity") is not None:
        _check_quantity(fields["min_quantity"])
    required = {"min_quantity", "unit"}
    changes = {k: v for k, v in fields.items() if v is not None or (clear_empty and k not in required)}
    if not changes:
        raise PantryError("Angiv mindst ét felt at ændre: " + ", ".join(FIELDS) + ".")
    before = conn.execute("SELECT * FROM baseline WHERE id = ?", (baseline_id,)).fetchone()
    if all(before[k] == (float(v) if k == "min_quantity" else v) for k, v in changes.items()):
        return False
    sets = ", ".join(f"{k} = ?" for k in changes)
    conn.execute(f"UPDATE baseline SET {sets} WHERE id = ?", (*changes.values(), baseline_id))
    return True


def _check_quantity(value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise PantryError("min_quantity skal være et tal på 0 eller mere.")


def _number(value: str | None, n: int) -> float:
    try:
        number = float((value or "").replace(",", "."))
        if math.isfinite(number):
            return number
    except ValueError:
        pass
    raise PantryError(f"Række {n}: min_quantity '{value}' er ikke et tal.")


def _dialect(text: str) -> type[csv.Dialect] | csv.Dialect:
    first = text.lstrip("﻿").splitlines()[0] if text.strip() else ""
    return csv.excel if first.count(",") >= first.count(";") else _Semicolon


class _Semicolon(csv.excel):
    delimiter = ";"
