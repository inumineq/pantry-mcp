"""REST `/api/v1`: tynde wrappers over services med samme svarformat som tools.

Svar: `domain.ok(...)` med HTTP 200, `ambiguous` med 409 og `error` (PantryError) med 400.
Adgangen styres af `AccessGuard` i `app.py`; databasen nås kun via `db_conn` (holder låsen).
Skrivninger fra REST logges med `source="dashboard"` og `actor="api"`.
"""

import csv
import io
import json
import sqlite3
import zipfile
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from pantry_mcp import clock
from pantry_mcp.app import db_conn
from pantry_mcp.domain import MAX_QUESTIONS, Ambiguous, EventType, PantryError, Source, ambiguous, error, ok
from pantry_mcp.services import baseline, meals, stock
from pantry_mcp.tools.stock import NewStockItem

router = APIRouter(prefix="/api/v1")
Conn = Annotated[sqlite3.Connection, Depends(db_conn)]
SOURCE, ACTOR = Source.DASHBOARD, "api"
EXCLUDED_TABLE_PREFIXES = ("oauth_", "sqlite_")


def _respond(fn: Callable[[], dict[str, Any]]) -> Any:
    try:
        return fn()
    except Ambiguous as e:
        return JSONResponse(ambiguous(e), status_code=409)
    except PantryError as e:
        return JSONResponse(error(str(e)), status_code=400)


# --- læsning ---------------------------------------------------------------------------


@router.get("/locations")
def list_locations(conn: Conn) -> Any:
    return _respond(lambda: ok(locations=stock.list_locations(conn)))


@router.get("/stock")
def list_stock(conn: Conn, location: str | None = None, category: str | None = None) -> Any:
    return _respond(lambda: ok(items=stock.list_stock(conn, location=location, category=category)))


@router.get("/stock/search")
def search_stock(conn: Conn, q: Annotated[str, Query(min_length=1)], location: str | None = None) -> Any:
    return _respond(lambda: ok(items=stock.search_stock(conn, q, location=location)))


@router.get("/stock/expiring")
def get_expiring(conn: Conn, days: int = 3, location: str | None = None) -> Any:
    return _respond(lambda: ok(items=stock.get_expiring(conn, days=days, location=location)))


@router.get("/stock/{stock_item_id}")
def get_stock_item(conn: Conn, stock_item_id: int) -> Any:
    return _respond(lambda: ok(items=[stock.stock_view(conn, stock_item_id)]))


# --- skrivning -------------------------------------------------------------------------


class AddRequest(BaseModel):
    items: list[NewStockItem] = Field(min_length=1)
    dry_run: bool = False


class ConsumeRequest(BaseModel):
    ref: str | int
    amount: float | str
    location: str | None = None
    dry_run: bool = False


class AdjustRequest(BaseModel):
    ref: str | int
    quantity: float
    location: str | None = None
    dry_run: bool = False


class MoveRequest(BaseModel):
    ref: str | int
    to_location: str
    quantity: float | None = None
    location: str | None = None
    dry_run: bool = False


class DiscardRequest(BaseModel):
    ref: str | int
    reason: str
    amount: float | str | None = None
    location: str | None = None
    dry_run: bool = False


@router.post("/stock")
def add_stock(conn: Conn, body: AddRequest) -> Any:
    items = [i.model_dump(exclude_none=True) for i in body.items]
    return _respond(lambda: ok(**stock.add_stock(conn, items, source=SOURCE, actor=ACTOR, dry_run=body.dry_run)))


@router.post("/stock/consume")
def consume_stock(conn: Conn, body: ConsumeRequest) -> Any:
    return _respond(lambda: ok(**stock.consume_stock(conn, body.ref, body.amount, location=body.location,
                                                     source=SOURCE, actor=ACTOR, dry_run=body.dry_run)))


@router.post("/stock/adjust")
def adjust_stock(conn: Conn, body: AdjustRequest) -> Any:
    return _respond(lambda: ok(**stock.adjust_stock(conn, body.ref, body.quantity, location=body.location,
                                                    source=SOURCE, actor=ACTOR, dry_run=body.dry_run)))


@router.post("/stock/move")
def move_stock(conn: Conn, body: MoveRequest) -> Any:
    return _respond(lambda: ok(**stock.move_stock(conn, body.ref, body.to_location, quantity=body.quantity,
                                                  location=body.location, source=SOURCE, actor=ACTOR,
                                                  dry_run=body.dry_run)))


@router.post("/stock/discard")
def discard_stock(conn: Conn, body: DiscardRequest) -> Any:
    return _respond(lambda: ok(**stock.discard_stock(conn, body.ref, reason=body.reason, amount=body.amount,
                                                     location=body.location, source=SOURCE, actor=ACTOR,
                                                     dry_run=body.dry_run)))


# --- baseline, indkøb og bekræftelser --------------------------------------------------


class BaselineRequest(BaseModel):
    action: Literal["add", "update", "remove"]
    baseline_id: int | None = None
    name: str | None = None
    category: str | None = None
    min_quantity: float | None = None
    unit: str | None = None
    preferred_store: str | None = None
    search_term: str | None = None
    note: str | None = None
    dry_run: bool = False


class ConfirmRequest(BaseModel):
    assumption_id: int | None = None
    meal_id: int | None = None
    actual_quantity: float | None = None
    remaining_quantity: float | None = None
    rejected: bool = False
    dry_run: bool = False


@router.get("/baseline")
def list_baseline(conn: Conn) -> Any:
    return _respond(lambda: ok(**baseline.manage_baseline(conn, "list")))


@router.post("/baseline")
def manage_baseline(conn: Conn, body: BaselineRequest) -> Any:
    return _respond(lambda: ok(**baseline.manage_baseline(conn, **body.model_dump())))


@router.get("/shopping-suggestions")
def shopping_suggestions(conn: Conn) -> Any:
    return _respond(lambda: ok(suggestions=baseline.get_shopping_suggestions(conn)))


@router.get("/pending")
def pending_confirmations(conn: Conn, limit: Annotated[int, Query(ge=1)] = MAX_QUESTIONS) -> Any:
    return _respond(lambda: ok(**meals.get_pending_confirmations(conn, limit)))


@router.post("/pending/confirm")
def confirm_consumption(conn: Conn, body: ConfirmRequest) -> Any:
    def run() -> dict[str, Any]:
        meals.materialize_assumptions(conn)
        return ok(**meals.confirm_consumption(conn, **body.model_dump(), source=SOURCE, actor=ACTOR))

    return _respond(run)


# --- hændelseslog ----------------------------------------------------------------------


@router.get("/events")
def list_events(
    conn: Conn,
    stock_item_id: int | None = None,
    product_id: int | None = None,
    type: EventType | None = None,
    source: Source | None = None,
    since: Annotated[str | None, Query(description="ISO-dato eller -tidspunkt (inklusiv).")] = None,
    until: Annotated[str | None, Query(description="ISO-dato eller -tidspunkt (eksklusiv).")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Any:
    """Hændelser, nyeste først. `total` er antallet, der matcher filtret, uden paginering."""
    where, args = [], []
    for column, value in (("e.stock_item_id", stock_item_id), ("s.product_id", product_id),
                          ("e.type", type), ("e.source", source)):
        if value is not None:
            where.append(f"{column} = ?")
            args.append(str(value) if isinstance(value, str) else value)
    if since:
        where.append("e.created_at >= ?")
        args.append(since)
    if until:
        where.append("e.created_at < ?")
        args.append(until)
    base = """FROM stock_events e JOIN stock_items s ON s.id = e.stock_item_id
              JOIN products p ON p.id = s.product_id JOIN locations l ON l.id = s.location_id"""
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) {base}{clause}", args).fetchone()[0]
    rows = conn.execute(
        f"""SELECT e.id, e.stock_item_id, s.product_id, p.name AS product, l.name AS location, e.type, e.delta,
                   s.unit, e.source, e.actor, e.reason, e.meta_json, e.created_at
            {base}{clause} ORDER BY e.id DESC LIMIT ? OFFSET ?""",
        [*args, limit, offset],
    ).fetchall()
    events = []
    for r in rows:
        event = dict(r)
        event["meta"] = json.loads(event.pop("meta_json")) if r["meta_json"] else None
        events.append(event)
    return ok(events=events, total=total, limit=limit, offset=offset)


# --- eksport ---------------------------------------------------------------------------


def export_tables(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """Alle domænetabeller som rækker. OAuth-tabeller, SQLite-interne og FTS-indekset udelades."""
    rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    virtual = [r["name"] for r in rows if (r["sql"] or "").upper().startswith("CREATE VIRTUAL TABLE")]
    names = [
        r["name"] for r in rows
        if not r["name"].startswith(EXCLUDED_TABLE_PREFIXES)
        and not any(r["name"] == v or r["name"].startswith(f"{v}_") for v in virtual)
    ]
    return {name: [dict(row) for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid')] for name in names}


@router.get("/export")
def export(conn: Conn, format: Literal["json", "csv"] = "json") -> Response:
    tables = export_tables(conn)
    stamp = clock.now().strftime("%Y%m%d-%H%M%S")
    if format == "json":
        payload = {"exported_at": clock.iso(clock.now()), "tables": tables}
        return JSONResponse(payload, headers={"Content-Disposition": f'attachment; filename="pantry-{stamp}.json"'})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, table_rows in tables.items():
            text = io.StringIO()
            columns = [c[1] for c in conn.execute(f'PRAGMA table_info("{name}")')]
            writer = csv.DictWriter(text, fieldnames=columns, lineterminator="\n")
            writer.writeheader()
            writer.writerows(table_rows)
            archive.writestr(f"{name}.csv", text.getvalue())
    return Response(buffer.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="pantry-{stamp}.zip"'})
