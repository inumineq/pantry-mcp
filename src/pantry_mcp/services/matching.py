"""Produktmatching: butiksreference → EAN → eksakt navn → FTS5 → opret.

Danske varenavne er ofte sammensatte ord med suffikser ("Kokosmælk 17-19% øko."). Navne
sammenlignes derfor på deres ord (små bogstaver, uden tegnsætning), FTS5 søger med præfiks på
hvert ord. Søgning prøver til sidst delstrenge, så "mælk" også rammer "Letmælk". Opslag, der
skriver, gør ikke: "ost" må ikke ramme "Leverpostej".
"""

import re
import sqlite3
from collections.abc import Iterator
from typing import Any

from pantry_mcp import clock
from pantry_mcp.domain import Ambiguous, PantryError

MAX_CANDIDATES = 5

_WORD = re.compile(r"\w+")


def words(text: str) -> list[str]:
    """Ordene i et navn med små bogstaver: "Kokosmælk 17-19% øko." → ["kokosmælk", "17", "19", "øko"]."""
    return _WORD.findall(text.casefold())


def normalize(text: str) -> str:
    return " ".join(words(text))


def match_tiers(conn: sqlite3.Connection, query: str, *, substrings: bool = False) -> Iterator[list[int]]:
    """Produkt-id'er i lag, bedste lag først: eksakt navn, FTS-præfiks og med `substrings` delstreng.

    Søgning tager det første lag med brugbare hit. Opslag, der skriver, stopper ved det første lag
    med produkthit, også når produktet ikke er på lager. Skriver intet.
    """
    terms = words(query)
    if not terms:
        return
    yield _exact_ids(conn, query)
    yield _fts_ids(conn, terms)
    if substrings:
        yield _substring_ids(conn, terms)


def search_products(conn: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    """Produkter, der matcher `query`, fra det første lag med hit. Varer på lager først.

    Hvert hit er `{product_id, name, brand, in_stock}`, hvor `in_stock` er den samlede aktive
    mængde.
    """
    for ids in match_tiers(conn, query, substrings=True):
        if ids:
            return candidates(conn, ids)
    return []


def resolve_product(
    conn: sqlite3.Connection,
    *,
    name: str | None = None,
    product_ref: str | None = None,
    source: str | None = None,
    ean: str | None = None,
    create: bool = False,
    defaults: dict[str, Any] | None = None,
) -> int:
    """Find (eller opret) produktet og returnér dets id.

    Rækkefølge: `store_ref`-alias `"{source}:{product_ref}"`, EAN, eksakt navn eller navne-alias,
    FTS5. Flere lige gode hit giver `Ambiguous`. Ét FTS-hit er sikkert, når hvert ord i `name` er et
    helt ord i hittets navn. Et usikkert hit ("æg" mod "Æggenudler") gælder kun ved læsning; med
    `create=True` oprettes i stedet et nyt produkt. Intet hit opretter produktet, når `create=True`,
    ellers `PantryError`. Nye referencer, EAN og sikre FTS-navne gemmes som aliaser, så næste opslag
    er direkte. Kald inde i en transaktion, hvis aliaserne skal kunne rulles tilbage.
    """
    store_ref = f"{source}:{product_ref}" if source and product_ref else None
    product_id = None
    certain = False

    if store_ref:
        product_id = _alias(conn, "store_ref", store_ref)
    if product_id is None and ean:
        row = conn.execute("SELECT id FROM products WHERE ean = ?", (ean,)).fetchone()
        product_id = row["id"] if row else _alias(conn, "ean", ean)
    if product_id is None and name and words(name):
        exact = _exact_ids(conn, name)
        if len(exact) > 1:
            raise Ambiguous(name, candidates(conn, exact)[:MAX_CANDIDATES])
        if exact:
            product_id = exact[0]
        else:
            # Ingen delstrengsfallback her: "Mælk" må ikke stille og roligt blive til "Letmælk".
            hits = _fts_ids(conn, words(name))
            if len(hits) > 1:
                raise Ambiguous(name, candidates(conn, hits)[:MAX_CANDIDATES])
            if hits:
                certain = _whole_words(conn, hits[0], words(name))
                if certain or not create:
                    product_id = hits[0]

    if product_id is None:
        if not create:
            raise PantryError(f"Kender ikke varen '{name or product_ref or ean}'.")
        if not name or not words(name):
            raise PantryError("En ny vare skal have et navn.")
        product_id = _create(conn, name.strip(), ean, defaults or {})

    if store_ref:
        _add_alias(conn, product_id, "store_ref", store_ref)
    if ean:
        row = conn.execute("SELECT ean FROM products WHERE id = ?", (product_id,)).fetchone()
        if row["ean"] != ean:
            _add_alias(conn, product_id, "ean", ean)
    if certain:
        _add_alias(conn, product_id, "name", name.strip())
    return product_id


# --- intern ------------------------------------------------------------------


def _names(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    """Alle søgbare navne: produktnavne og navne-aliaser."""
    rows = conn.execute(
        "SELECT id, name FROM products UNION ALL SELECT product_id, value FROM aliases WHERE kind = 'name'"
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def _exact_ids(conn: sqlite3.Connection, query: str) -> list[int]:
    target = normalize(query)
    return _unique(pid for pid, text in _names(conn) if normalize(text) == target)


def _fts_ids(conn: sqlite3.Connection, terms: list[str]) -> list[int]:
    match = " ".join(f'"{t}"*' for t in terms)
    rows = conn.execute(
        "SELECT product_id FROM product_search WHERE product_search MATCH ? ORDER BY bm25(product_search)",
        (match,),
    ).fetchall()
    return _unique(r[0] for r in rows)


def _whole_words(conn: sqlite3.Connection, product_id: int, terms: list[str]) -> bool:
    return any(set(terms) <= set(words(text)) for pid, text in _names(conn) if pid == product_id)


def _substring_ids(conn: sqlite3.Connection, terms: list[str]) -> list[int]:
    hits = [(len(text), pid) for pid, text in _names(conn) if all(t in normalize(text) for t in terms)]
    return _unique(pid for _, pid in sorted(hits))


def _unique(ids: Any) -> list[int]:
    return list(dict.fromkeys(ids))


def candidates(conn: sqlite3.Connection, ids: list[int]) -> list[dict[str, Any]]:
    """Kandidater i den givne rækkefølge, men varer på lager først."""
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""SELECT p.id, p.name, p.brand,
                   COALESCE((SELECT SUM(quantity) FROM stock_items s
                             WHERE s.product_id = p.id AND s.status = 'active'), 0) AS in_stock
            FROM products p WHERE p.id IN ({marks})""",
        ids,
    ).fetchall()
    by_id = {r["id"]: r for r in rows}
    found = [
        {"product_id": i, "name": by_id[i]["name"], "brand": by_id[i]["brand"], "in_stock": float(by_id[i]["in_stock"])}
        for i in ids
    ]
    return sorted(found, key=lambda c: c["in_stock"] <= 0)


def _alias(conn: sqlite3.Connection, kind: str, value: str) -> int | None:
    row = conn.execute("SELECT product_id FROM aliases WHERE kind = ? AND value = ?", (kind, value)).fetchone()
    return row["product_id"] if row else None


def _add_alias(conn: sqlite3.Connection, product_id: int, kind: str, value: str) -> None:
    conn.execute("INSERT OR IGNORE INTO aliases (product_id, kind, value) VALUES (?, ?, ?)", (product_id, kind, value))


def _create(conn: sqlite3.Connection, name: str, ean: str | None, defaults: dict[str, Any]) -> int:
    organic = defaults.get("is_organic")
    if organic is None:
        organic = "øko" in words(name)
    cur = conn.execute(
        """INSERT INTO products (name, brand, ean, category, default_unit, default_shelf_life_days, is_organic,
                                 created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            name,
            defaults.get("brand"),
            ean,
            defaults.get("category"),
            defaults.get("default_unit") or "stk",
            defaults.get("default_shelf_life_days"),
            int(bool(organic)),
            clock.iso(clock.now()),
        ),
    )
    return cur.lastrowid
