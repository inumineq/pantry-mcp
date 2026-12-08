"""Lagerkernen: zoner, varer, tilføj, forbrug, ret, flyt og kassér.

Hver ændring af `quantity`, `location_id` eller `status` skriver en række i `stock_events` i samme
transaktion, så `replay_quantity` altid giver den aktuelle mængde. Skrivende funktioner tager
`dry_run` og returnerer `{"items": [stock_view, ...], "dry_run": bool, ...}` med varerne, som de
ser ud (eller ville se ud) efter ændringen.
"""

import json
import math
import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from pantry_mcp import clock
from pantry_mcp.domain import (
    ACTOR,
    COARSE_AMOUNTS,
    CONFIRM_WINDOW_DAYS,
    Ambiguous,
    EventType,
    LocationKind,
    PantryError,
    Source,
    StockStatus,
)
from pantry_mcp.services.matching import candidates, match_tiers, resolve_product
from pantry_mcp.services.tx import transaction

# Bevidst brede skøn, så en dato ikke fremstår som en produktspecifik garanti.
FREEZER_SHELF_LIFE_DAYS = 90
THAWED_SHELF_LIFE_DAYS = 2
DEFAULT_SHELF_LIFE_DAYS: dict[LocationKind, int] = {
    LocationKind.FRIDGE: 7,
    LocationKind.FREEZER: FREEZER_SHELF_LIFE_DAYS,
    LocationKind.PANTRY: 180,
}

CATEGORY_SHELF_LIFE_DAYS: dict[str, int | None] = {
    "mejeri": 21, "kød": 5, "pålæg": 7, "fisk": 3, "frugt og grønt": 7,
    "brød": 7, "frost": FREEZER_SHELF_LIFE_DAYS, "kolonial": None, "husholdning": None, "drikkevarer": 30,
}

LABEL_LETTERS: dict[LocationKind, str] = {
    LocationKind.FREEZER: "F",
    LocationKind.FRIDGE: "K",
    LocationKind.PANTRY: "S",
    LocationKind.STORAGE: "L",
}

_LABEL = re.compile(r"^[A-Za-z]-\d+$")
_EPS = 1e-9


# --- zoner -------------------------------------------------------------------


def resolve_location(conn: sqlite3.Connection, ref: str | int) -> sqlite3.Row:
    """Find en zone ud fra id, navn (uden hensyn til store bogstaver) eller præfiks ("køl", "frys").

    "fryseren" og "køleskabet" virker også. Ukendt zone giver `PantryError` med listen over zoner.
    """
    rows = conn.execute("SELECT * FROM locations ORDER BY sort_order, id").fetchall()
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        hit = [r for r in rows if r["id"] == int(ref)]
    else:
        key = ref.strip().casefold()
        hit = [r for r in rows if r["name"].casefold() == key] if key else []
        if key and not hit:
            hit = [r for r in rows if r["name"].casefold().startswith(key) or key.startswith(r["name"].casefold())]
        if key and not hit:
            hit = [r for r in rows if r["kind"] == key]
    if len(hit) == 1:
        return hit[0]
    names = ", ".join(r["name"] for r in rows)
    if len(hit) > 1:
        raise Ambiguous(str(ref), [{"location_id": r["id"], "name": r["name"], "kind": r["kind"]} for r in hit])
    raise PantryError(f"Kender ikke zonen '{ref}'. Zoner: {names}.")


def list_locations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT l.id, l.name, l.kind, l.sort_order,
                  (SELECT COUNT(*) FROM stock_items s WHERE s.location_id = l.id AND s.status = 'active') AS items
           FROM locations l ORDER BY l.sort_order, l.id"""
    ).fetchall()
    return [dict(r) for r in rows]


# --- visning -----------------------------------------------------------------

_VIEW_SQL = """
SELECT s.*, p.name AS product, p.brand, p.category, l.name AS location, l.kind AS location_kind,
       l.sort_order AS location_sort,
       COALESCE((SELECT SUM(mi.planned_quantity) FROM meal_ingredients mi JOIN meals m ON m.id = mi.meal_id
                 WHERE mi.stock_item_id = s.id AND m.status = 'planned'), 0) AS reserved
FROM stock_items s
JOIN products p ON p.id = s.product_id
JOIN locations l ON l.id = s.location_id
"""

_FIFO = "s.best_before IS NULL, s.best_before, s.added_at, s.id"


def _view(row: sqlite3.Row) -> dict[str, Any]:
    today = clock.today()
    best_before = row["best_before"]
    window = CONFIRM_WINDOW_DAYS[LocationKind(row["location_kind"])]
    confirmed = datetime.fromisoformat(row["last_confirmed_at"])
    quantity, reserved = float(row["quantity"]), float(row["reserved"])
    return {
        "id": row["id"],
        "product_id": row["product_id"],
        "product": row["product"],
        "brand": row["brand"],
        "category": row["category"],
        "location": row["location"],
        "location_kind": row["location_kind"],
        "quantity": quantity,
        "unit": row["unit"],
        "reserved": reserved,
        "available": max(_q(quantity - reserved), 0.0),
        "best_before": best_before,
        "best_before_estimated": bool(row["best_before_estimated"]),
        "days_left": (date.fromisoformat(best_before) - today).days if best_before else None,
        "unconfirmed": confirmed < clock.now() - timedelta(days=window),
        "last_confirmed_at": row["last_confirmed_at"],
        "label_code": row["label_code"],
        "note": row["note"],
        "status": row["status"],
    }


def stock_view(conn: sqlite3.Connection, stock_item_id: int) -> dict[str, Any]:
    """Den fælles visning af én vare (se docs/HANDOVER.md)."""
    row = conn.execute(_VIEW_SQL + " WHERE s.id = ?", (stock_item_id,)).fetchone()
    if row is None:
        raise PantryError(f"Varen med id {stock_item_id} findes ikke.")
    return _view(row)


def list_stock(
    conn: sqlite3.Connection,
    *,
    location: str | int | None = None,
    category: str | None = None,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    """Varer på lager, sorteret efter zone og derefter holdbarhed (kortest først)."""
    where, args = [] if include_inactive else ["s.status = 'active'"], []
    if location is not None:
        where.append("s.location_id = ?")
        args.append(resolve_location(conn, location)["id"])
    sql = _VIEW_SQL + (" WHERE " + " AND ".join(where) if where else "")
    rows = conn.execute(sql + f" ORDER BY l.sort_order, {_FIFO}", args).fetchall()
    if category:
        rows = [r for r in rows if (r["category"] or "").casefold() == category.strip().casefold()]
    return [_view(r) for r in rows]


def search_stock(conn: sqlite3.Connection, query: str, *, location: str | int | None = None) -> list[dict[str, Any]]:
    """Aktive varer, hvis produktnavn eller alias matcher `query`. Tvetydighed er fin her: alle hit vises."""
    location_id = resolve_location(conn, location)["id"] if location is not None else None
    for ids in match_tiers(conn, query, substrings=True):
        rows = _active_rows(conn, ids, location_id)
        if rows:
            return [_view(r) for r in rows]
    return []


def get_expiring(
    conn: sqlite3.Connection, *, days: int = 3, location: str | int | None = None
) -> list[dict[str, Any]]:
    """Aktive varer, hvis holdbarhed udløber inden for `days` dage. Overskredne varer kommer med."""
    limit = (clock.today() + timedelta(days=days)).isoformat()
    sql = _VIEW_SQL + " WHERE s.status = 'active' AND s.best_before IS NOT NULL AND s.best_before <= ?"
    args: list[Any] = [limit]
    if location is not None:
        sql += " AND s.location_id = ?"
        args.append(resolve_location(conn, location)["id"])
    rows = conn.execute(sql + f" ORDER BY {_FIFO}", args).fetchall()
    return [_view(r) for r in rows]


def replay_quantity(conn: sqlite3.Connection, stock_item_id: int) -> float:
    """Mængden genskabt alene fra hændelsesloggen: summen af `delta`."""
    row = conn.execute("SELECT COALESCE(SUM(delta), 0) FROM stock_events WHERE stock_item_id = ?",
                       (stock_item_id,)).fetchone()
    return _q(row[0])


# --- skrivning ---------------------------------------------------------------


def add_stock(
    conn: sqlite3.Connection,
    items: list[dict[str, Any]],
    *,
    source: str,
    actor: str | None = None,
    ref_source: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Læg varer på lager. Hver vare: `{name, quantity, location, unit?, best_before?, product_ref?,
    source_ref?, ean?, category?, label?, note?, product_id?}`.

    Ukendte produkter oprettes. Med `product_id` bruges det produkt uden navneopslag, fordi to
    produkter godt kan hedde det samme. Uden `best_before` bruges produktets eller zonens
    standardholdbarhed som estimat. `label=True` giver en kode som `F-001`. `ref_source`
    (fx "handle:nemlig") er præfikset for butiksreferencer; uden den bruges `source`.
    """
    if not items:
        raise PantryError("Der er ingen varer at tilføje.")
    with transaction(conn, dry_run=dry_run):
        added = [_add_one(conn, item, source=source, actor=actor, ref_source=ref_source or source) for item in items]
        views = [stock_view(conn, i) for i in added]
    return {"items": views, "dry_run": dry_run}


def consume_stock(
    conn: sqlite3.Connection,
    ref: str | int,
    amount: float | str,
    *,
    location: str | int | None = None,
    source: str = Source.MCP,
    actor: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Træk en mængde fra. `ref` er id, label_code eller navn; `amount` er et tal eller en grov værdi
    ("halvt", "tomt" …) som brøkdel af den valgte vares mængde.

    Et navn bruger varen med tidligst holdbarhed (FIFO), og et tal større end den vare fortsætter i
    den næste af samme produkt i samme zone. Ligger varen i flere zoner uden `location`, kommer
    `Ambiguous`. Kan der ikke trækkes nok fra, tømmes det, der er, og resten står i `shortfall`.
    """
    with transaction(conn, dry_run=dry_run):
        items = _resolve_items(conn, ref, location)
        fraction, number = _parse_amount(amount)
        if fraction is not None:
            pool, wanted = items[:1], _q(items[0]["quantity"] * fraction)
        else:
            pool, wanted = items, number
        remaining, touched, reserved_consumed = wanted, [], 0.0
        for item in pool:
            if remaining <= _EPS:
                break
            quantity = float(item["quantity"])
            take = min(quantity, remaining)
            available = max(quantity - float(stock_view(conn, item["id"])["reserved"]), 0.0)
            reserved_consumed += min(take, max(take - available, 0.0))
            _set_quantity(conn, item, item["quantity"] - take, EventType.CONSUMED, source=source, actor=actor)
            remaining = _q(remaining - take)
            touched.append(item["id"])
        views = [stock_view(conn, i) for i in touched]
    result = {"items": views, "consumed": _q(wanted - remaining), "shortfall": remaining,
              "reserved_consumed": _q(reserved_consumed), "dry_run": dry_run}
    warnings = []
    if result["shortfall"] > _EPS:
        unit = views[0]["unit"] if views else items[0]["unit"]
        warnings.append(f"Underskud: der manglede {_quantity_text(result['shortfall'])} {unit}.")
    if result["reserved_consumed"] > _EPS:
        unit = views[0]["unit"]
        quantity = _quantity_text(result["reserved_consumed"])
        warnings.append(f"Advarsel: {quantity} {unit} reserveret til madplanen blev brugt.")
    if warnings:
        result["message"] = " ".join(warnings)
    return result


def adjust_stock(
    conn: sqlite3.Connection,
    ref: str | int,
    quantity: float,
    *,
    location: str | int | None = None,
    source: str = Source.MCP,
    actor: str | None = None,
    confirm: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Sæt mængden efter optælling og bekræft varen (`last_confirmed_at`). Uændret mængde bekræfter blot.

    0 markerer varen som brugt; en positiv mængde genaktiverer en brugt eller kasseret vare (via id
    eller label_code). Et navn skal pege på præcis én vare. `confirm=False` retter mængden uden at
    bekræfte varen, fx når madplanen lægger noget tilbage, som ingen har set.
    """
    if not math.isfinite(quantity) or quantity < 0:
        raise PantryError("Mængden skal være et tal på 0 eller mere.")
    with transaction(conn, dry_run=dry_run):
        items = _resolve_items(conn, ref, location, active_only=False)
        if len(items) > 1:
            raise Ambiguous(str(ref), [_item_candidate(r) for r in items])
        item = items[0]
        status = StockStatus.CONSUMED if quantity <= _EPS else StockStatus.ACTIVE
        if confirm:
            conn.execute("UPDATE stock_items SET last_confirmed_at = ? WHERE id = ?", (_now(), item["id"]))
        _set_quantity(conn, item, quantity, EventType.ADJUSTED, source=source, actor=actor, status=status,
                      reason=None if _q(quantity - item["quantity"]) else "bekræftet")
        views = [stock_view(conn, item["id"])]
    return {"items": views, "dry_run": dry_run}


def set_best_before(
    conn: sqlite3.Connection, stock_item_id: int, value: str | None, *, dry_run: bool = False
) -> dict[str, Any]:
    """Ret en vares dato; en tom værdi fjerner datoen."""
    best_before = _parse_date(value) if value and value.strip() else None
    with transaction(conn, dry_run=dry_run):
        row = conn.execute("SELECT id FROM stock_items WHERE id = ? AND status = 'active'", (stock_item_id,)).fetchone()
        if row is None:
            raise PantryError("Varen er ikke længere på lager.")
        conn.execute("UPDATE stock_items SET best_before = ?, best_before_estimated = 0 WHERE id = ?",
                     (best_before, stock_item_id))
        item = stock_view(conn, stock_item_id)
    return {**item, "dry_run": dry_run}


def move_stock(
    conn: sqlite3.Connection,
    ref: str | int,
    to_location: str | int,
    *,
    quantity: float | None = None,
    location: str | int | None = None,
    source: str = Source.MCP,
    actor: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Flyt en vare til en anden zone. Med `quantity` mindre end hele mængden splittes varen i to.

    Holdbarhed: ned i fryseren giver today + 90 dage, ud af fryseren today + 2 dage (begge estimater).
    """
    with transaction(conn, dry_run=dry_run):
        item = _resolve_items(conn, ref, location)[0]
        dest = resolve_location(conn, to_location)
        if dest["id"] == item["location_id"]:
            raise PantryError(f"Varen ligger allerede i {dest['name']}.")
        src_kind = conn.execute("SELECT kind FROM locations WHERE id = ?", (item["location_id"],)).fetchone()[0]
        move_qty = float(item["quantity"]) if quantity is None else float(quantity)
        if not 0 < move_qty <= item["quantity"] + _EPS:
            raise PantryError(f"Kan kun flytte mellem 0 og {_q(item['quantity'])} {item['unit']}.")
        best_before, estimated = _best_before_after_move(item, src_kind, dest["kind"])
        meta = {"from_location_id": item["location_id"], "to_location_id": dest["id"]}
        now = _now()

        if move_qty >= item["quantity"] - _EPS:
            conn.execute(
                """UPDATE stock_items SET location_id = ?, best_before = ?, best_before_estimated = ?,
                   last_confirmed_at = ? WHERE id = ?""",
                (dest["id"], best_before, estimated, now, item["id"]),
            )
            _log(conn, item["id"], EventType.MOVED, 0, source=source, actor=actor, meta=meta)
            moved = [item["id"]]
        else:
            label = _next_label(conn, dest["kind"]) if item["label_code"] else None
            new_id = conn.execute(
                """INSERT INTO stock_items (product_id, location_id, quantity, unit, best_before, best_before_estimated,
                                            opened_at, added_at, last_confirmed_at, label_code, note)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (item["product_id"], dest["id"], move_qty, item["unit"], best_before, estimated, item["opened_at"],
                 item["added_at"], now, label, item["note"]),
            ).lastrowid
            conn.execute("UPDATE stock_items SET quantity = ? WHERE id = ?",
                         (_q(item["quantity"] - move_qty), item["id"]))
            _log(conn, item["id"], EventType.MOVED, -move_qty, source=source, actor=actor,
                 meta={**meta, "split_to": new_id})
            _log(conn, new_id, EventType.MOVED, move_qty, source=source, actor=actor,
                 meta={**meta, "split_from": item["id"]})
            moved = [item["id"], new_id]
        views = [stock_view(conn, i) for i in moved]
    return {"items": views, "dry_run": dry_run}


def discard_stock(
    conn: sqlite3.Connection,
    ref: str | int,
    *,
    reason: str,
    amount: float | str | None = None,
    location: str | int | None = None,
    source: str = Source.MCP,
    actor: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Kassér (madspild) hele varen eller en del af den. Årsagen gemmes i hændelsesloggen.

    Et navn rammer varen med tidligst holdbarhed. Er alt kasseret, bliver status `discarded`.
    """
    if not reason or not reason.strip():
        raise PantryError("Angiv en årsag til, at varen kasseres.")
    with transaction(conn, dry_run=dry_run):
        item = _resolve_items(conn, ref, location)[0]
        if amount is None:
            take = float(item["quantity"])
        else:
            fraction, number = _parse_amount(amount)
            take = item["quantity"] * fraction if fraction is not None else number
        take = min(_q(take), float(item["quantity"]))
        _set_quantity(conn, item, item["quantity"] - take, EventType.DISCARDED, source=source, actor=actor,
                      reason=reason.strip())
        views = [stock_view(conn, item["id"])]
    return {"items": views, "discarded": take, "dry_run": dry_run}


# --- intern ------------------------------------------------------------------


def _q(x: float) -> float:
    """Afrund mængder, så flydende tal ikke efterlader 0.30000000000000004."""
    return round(float(x), 6) + 0.0


def _quantity_text(x: float) -> str:
    return f"{_q(x):g}".replace(".", ",")


def _now() -> str:
    return clock.iso(clock.now())


def _log(
    conn: sqlite3.Connection,
    stock_item_id: int,
    event_type: EventType,
    delta: float,
    *,
    source: str,
    actor: str | None = None,
    reason: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """INSERT INTO stock_events (stock_item_id, type, delta, source, actor, reason, meta_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (stock_item_id, str(event_type), _q(delta), str(source), actor if actor is not None else ACTOR.get(), reason,
         json.dumps(meta, ensure_ascii=False) if meta else None, _now()),
    )


def _set_quantity(
    conn: sqlite3.Connection,
    item: sqlite3.Row,
    quantity: float,
    event_type: EventType,
    *,
    source: str,
    actor: str | None,
    reason: str | None = None,
    status: StockStatus | None = None,
) -> None:
    """Sæt mængde (og status) og log forskellen. 0 tilbage giver `consumed` eller `discarded`."""
    quantity = max(_q(quantity), 0.0)
    if status is None:
        if quantity > _EPS:
            status = StockStatus(item["status"])
        else:
            status = StockStatus.DISCARDED if event_type == EventType.DISCARDED else StockStatus.CONSUMED
    conn.execute("UPDATE stock_items SET quantity = ?, status = ? WHERE id = ?", (quantity, str(status), item["id"]))
    meta = {"status": str(status)} if status != item["status"] else None
    _log(conn, item["id"], event_type, quantity - item["quantity"], source=source, actor=actor, reason=reason,
         meta=meta)


def _parse_amount(amount: float | str) -> tuple[float | None, float]:
    """(brøkdel, None) for grove værdier, ellers (None, tal). Tal skal være positive."""
    if isinstance(amount, str):
        key = amount.strip().casefold()
        if key in COARSE_AMOUNTS:
            return COARSE_AMOUNTS[key], 0.0
        try:
            amount = float(key.replace(",", "."))
        except ValueError:
            words = ", ".join(COARSE_AMOUNTS)
            raise PantryError(f"Forstår ikke mængden '{amount}'. Brug et tal eller et af: {words}.") from None
    if isinstance(amount, bool) or not math.isfinite(amount) or amount <= 0:
        raise PantryError("Mængden skal være et tal større end 0.")
    return None, float(amount)


def _active_rows(conn: sqlite3.Connection, product_ids: list[int], location_id: int | None) -> list[sqlite3.Row]:
    if not product_ids:
        return []
    marks = ",".join("?" * len(product_ids))
    sql = _VIEW_SQL + f" WHERE s.status = 'active' AND s.product_id IN ({marks})"
    args: list[Any] = list(product_ids)
    if location_id is not None:
        sql += " AND s.location_id = ?"
        args.append(location_id)
    return conn.execute(sql + f" ORDER BY l.sort_order, {_FIFO}", args).fetchall()


def _resolve_items(
    conn: sqlite3.Connection, ref: str | int, location: str | int | None, *, active_only: bool = True
) -> list[sqlite3.Row]:
    """Varerne, `ref` peger på, i FIFO-rækkefølge. Mindst én, ellers fejl.

    id og label_code giver præcis én vare. Et navn skal pege på ét produkt (ellers `Ambiguous` med
    produkter) og dets aktive varer i én zone (ellers `Ambiguous` med varer). Det første matchlag med
    produkthit afgør, så et udsolgt "Æg" ikke bliver til "Æggenudler".
    """
    location_id = resolve_location(conn, location)["id"] if location is not None else None
    text = str(ref).strip()
    if isinstance(ref, int) or text.isdigit() or _LABEL.match(text):
        if isinstance(ref, int) or text.isdigit():
            row = conn.execute(_VIEW_SQL + " WHERE s.id = ?", (int(text),)).fetchone()
        else:
            row = conn.execute(_VIEW_SQL + " WHERE s.label_code = ?", (text.upper(),)).fetchone()
        if row is None:
            raise PantryError(f"Fandt ingen vare med id eller label '{text}'.")
        if active_only and row["status"] != StockStatus.ACTIVE:
            raise PantryError(f"Varen '{row['product']}' ({text}) er ikke på lager længere (status {row['status']}).")
        return [row]

    for ids in match_tiers(conn, text):
        if not ids:
            continue
        rows = _active_rows(conn, ids, location_id)
        if not rows:
            break
        products = list(dict.fromkeys(r["product_id"] for r in rows))
        if len(products) > 1:
            raise Ambiguous(text, candidates(conn, products)[:5])
        zones = {r["location_id"] for r in rows}
        if len(zones) > 1:
            raise Ambiguous(text, [_item_candidate(r) for r in rows])
        return sorted(rows, key=_fifo_key)
    where = " i den zone" if location_id is not None else ""
    raise PantryError(f"Fandt ingen '{text}' på lager{where}.")


def _fifo_key(row: sqlite3.Row) -> tuple:
    return (row["best_before"] is None, row["best_before"] or "", row["added_at"], row["id"])


def _item_candidate(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "stock_item_id": row["id"],
        "product_id": row["product_id"],
        "name": row["product"],
        "location": row["location"],
        "quantity": float(row["quantity"]),
        "unit": row["unit"],
        "best_before": row["best_before"],
        "label_code": row["label_code"],
    }


def _next_label(conn: sqlite3.Connection, kind: str) -> str:
    letter = LABEL_LETTERS[LocationKind(kind)]
    rows = conn.execute("SELECT label_code FROM stock_items WHERE label_code LIKE ?", (f"{letter}-%",)).fetchall()
    numbers = [int(r[0].split("-", 1)[1]) for r in rows if r[0].split("-", 1)[1].isdigit()]
    return f"{letter}-{max(numbers, default=0) + 1:03d}"


def _best_before_after_move(item: sqlite3.Row, src_kind: str, dest_kind: str) -> tuple[str | None, int]:
    freezer = LocationKind.FREEZER
    if dest_kind == freezer and src_kind != freezer:
        return (clock.today() + timedelta(days=FREEZER_SHELF_LIFE_DAYS)).isoformat(), 1
    if src_kind == freezer and dest_kind != freezer:
        return (clock.today() + timedelta(days=THAWED_SHELF_LIFE_DAYS)).isoformat(), 1
    return item["best_before"], item["best_before_estimated"]


def _parse_date(value: str) -> str:
    try:
        return date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        raise PantryError(f"'{value}' er ikke en dato. Brug formatet ÅÅÅÅ-MM-DD.") from None


def _add_one(conn: sqlite3.Connection, item: dict[str, Any], *, source: str, actor: str | None,
             ref_source: str) -> int:
    name = str(item.get("name") or "").strip()
    quantity = item.get("quantity")
    if not name:
        raise PantryError("Hver vare skal have et navn.")
    if (isinstance(quantity, bool) or not isinstance(quantity, int | float) or not math.isfinite(quantity)
            or quantity <= 0):
        raise PantryError(f"Mængden for '{name}' skal være et tal større end 0.")
    if item.get("location") is None:
        raise PantryError(f"Angiv en zone for '{name}'.")
    loc = resolve_location(conn, item["location"])

    product_id = item.get("product_id")
    if product_id is None:
        product_id = resolve_product(
            conn, name=name, product_ref=item.get("product_ref"), source=ref_source, ean=item.get("ean"), create=True,
            defaults={"category": item.get("category"), "default_unit": item.get("unit")},
        )
    elif not conn.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone():
        raise PantryError(f"Der findes intet produkt med id {product_id}.")
    if item.get("category"):
        conn.execute("UPDATE products SET category = ? WHERE id = ? AND category IS NULL",
                     (item["category"], product_id))
    product = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()

    if item.get("best_before"):
        best_before, estimated = _parse_date(item["best_before"]), 0
    elif product["default_shelf_life_days"]:
        best_before = (clock.today() + timedelta(days=product["default_shelf_life_days"])).isoformat()
        estimated = 1
    else:
        category = str(product["category"] or "").casefold()
        kind = LocationKind(loc["kind"])
        if kind is LocationKind.FREEZER:
            days = FREEZER_SHELF_LIFE_DAYS
        elif kind is LocationKind.FRIDGE and category in CATEGORY_SHELF_LIFE_DAYS:
            days = CATEGORY_SHELF_LIFE_DAYS[category]
        elif category in CATEGORY_SHELF_LIFE_DAYS and CATEGORY_SHELF_LIFE_DAYS[category] is None:
            days = None
        else:
            days = DEFAULT_SHELF_LIFE_DAYS.get(kind)
        best_before = (clock.today() + timedelta(days=days)).isoformat() if days else None
        estimated = int(days is not None)
    now = _now()
    label = _next_label(conn, loc["kind"]) if item.get("label") else None
    stock_id = conn.execute(
        """INSERT INTO stock_items (product_id, location_id, quantity, unit, best_before, best_before_estimated,
                                    added_at, last_confirmed_at, label_code, note)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (product_id, loc["id"], _q(quantity), item.get("unit") or product["default_unit"], best_before, estimated,
         now, now, label, item.get("note")),
    ).lastrowid
    meta = {"source_ref": item["source_ref"]} if item.get("source_ref") else None
    _log(conn, stock_id, EventType.ADDED, quantity, source=source, actor=actor, meta=meta)
    return stock_id
