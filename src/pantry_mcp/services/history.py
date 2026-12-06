"""Historik: hændelsesloggen og madspild pr. måned. Kun læsning.

Fælles for REST (`/api/v1/events`) og dashboardets historikside.
"""

import json
import sqlite3
from typing import Any

_BASE = """FROM stock_events e JOIN stock_items s ON s.id = e.stock_item_id
           JOIN products p ON p.id = s.product_id JOIN locations l ON l.id = s.location_id"""


def list_events(
    conn: sqlite3.Connection,
    *,
    stock_item_id: int | None = None,
    product_id: int | None = None,
    type: str | None = None,
    source: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """Hændelser, nyeste først (efter id, dvs. den rækkefølge, de blev skrevet i).

    `since` er inklusiv og `until` eksklusiv (ISO-dato eller -tidspunkt). `total` er antallet, der
    matcher filtret, uden paginering. `meta_json` afkodes til `meta`.
    """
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
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) {_BASE}{clause}", args).fetchone()[0]
    rows = conn.execute(
        f"""SELECT e.id, e.stock_item_id, s.product_id, p.name AS product, l.name AS location, e.type, e.delta,
                   s.unit, e.source, e.actor, e.reason, e.meta_json, e.created_at
            {_BASE}{clause} ORDER BY e.id DESC LIMIT ? OFFSET ?""",
        [*args, limit, offset],
    ).fetchall()
    events = []
    for r in rows:
        event = dict(r)
        event["meta"] = json.loads(event.pop("meta_json")) if r["meta_json"] else None
        events.append(event)
    return {"events": events, "total": total, "limit": limit, "offset": offset}


def waste_by_month(conn: sqlite3.Connection, months: int = 12) -> list[dict[str, Any]]:
    """Kasseringer pr. måned, nyeste først: `{month: "ÅÅÅÅ-MM", events, products}`."""
    rows = conn.execute(
        """SELECT substr(e.created_at, 1, 7) AS month, COUNT(*) AS events,
                  group_concat(p.name, ', ') AS products
           FROM stock_events e JOIN stock_items s ON s.id = e.stock_item_id JOIN products p ON p.id = s.product_id
           WHERE e.type = 'discarded' GROUP BY month ORDER BY month DESC LIMIT ?""",
        (months,),
    ).fetchall()
    return [dict(r) for r in rows]
