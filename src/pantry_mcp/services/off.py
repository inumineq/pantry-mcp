"""Stregkodeopslag: først lokalt (produkter og EAN-aliaser), derefter Open Food Facts.

Til Open Food Facts sendes kun EAN-nummeret: ingen cookies, ingen brugerdata og en User-Agent
uden personlige oplysninger (`pantry-mcp/<version>`). Med `OFF_LOOKUP=false` laves der intet kald.
En vare, Open Food Facts ikke kender, giver `None`. Netværksfejl, timeout og fejlsvar rejser
`Unavailable`, så appen kan sige, at den ikke kunne spørge, i stedet for at kalde varen ukendt.
"""

import logging
import re
import sqlite3
from typing import Any, Protocol

import httpx2

from pantry_mcp import __version__

log = logging.getLogger("pantry_mcp.off")

API_URL = "https://world.openfoodfacts.org/api/v2/product/{ean}.json"
FIELDS = "product_name,product_name_da,generic_name,brands,categories_tags,quantity"
TIMEOUT_SECONDS = 4.0
USER_AGENT = f"pantry-mcp/{__version__}"

_EAN = re.compile(r"^\d{8}$|^\d{12,14}$")

# Open Food Facts-kategori → husstandens kategori. Første træf vinder, så frost står først.
CATEGORY_MAP: list[tuple[str, str]] = [
    ("en:frozen", "Frost"),
    ("en:dairies", "Mejeri"),
    ("en:cheeses", "Mejeri"),
    ("en:eggs", "Mejeri"),
    ("en:meats", "Kød"),
    ("en:poultry", "Kød"),
    ("en:fishes", "Fisk"),
    ("en:seafood", "Fisk"),
    ("en:fruits", "Frugt og grønt"),
    ("en:vegetables", "Frugt og grønt"),
    ("en:breads", "Brød"),
    ("en:beverages", "Drikkevarer"),
]


class Unavailable(Exception):
    """Open Food Facts kunne ikke spørges: netværksfejl, timeout eller et fejlsvar."""


class HttpClient(Protocol):
    def get(self, url: str, *, params: dict[str, str], headers: dict[str, str], timeout: float) -> Any: ...


def valid_ean(ean: str) -> bool:
    """EAN-8, UPC-A (12), EAN-13 eller GTIN-14: kun cifre."""
    return bool(_EAN.match(ean.strip()))


def find_local(conn: sqlite3.Connection, ean: str) -> dict[str, Any] | None:
    """Produktet med denne EAN i databasen (`products.ean` eller et EAN-alias), ellers None."""
    row = conn.execute(
        """SELECT p.* FROM products p WHERE p.ean = ?
           UNION ALL
           SELECT p.* FROM aliases a JOIN products p ON p.id = a.product_id WHERE a.kind = 'ean' AND a.value = ?
           LIMIT 1""",
        (ean, ean),
    ).fetchone()
    if row is None:
        return None
    return {"product_id": row["id"], "name": row["name"], "brand": row["brand"], "category": row["category"],
            "quantity": None, "unit": row["default_unit"], "source": "local"}


def lookup_ean(ean: str, *, enabled: bool, client: HttpClient | None = None) -> dict[str, Any] | None:
    """Slå en EAN op i Open Food Facts. Svar: `{name, brand, category, quantity, source}`, eller None,
    når Open Food Facts ikke kender varen. Rejser `Unavailable`, når Open Food Facts ikke kunne spørges.

    `enabled=False` (OFF_LOOKUP=false) eller en ugyldig EAN giver None uden noget kald. `client` er
    en httpx-agtig klient (til tests); uden den bruges en kortlivet `httpx2.Client`.
    """
    ean = ean.strip()
    if not enabled or not valid_ean(ean):
        return None
    params = {"fields": FIELDS}
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        if client is not None:
            resp = client.get(API_URL.format(ean=ean), params=params, headers=headers, timeout=TIMEOUT_SECONDS)
        else:
            with httpx2.Client(follow_redirects=True) as own:
                resp = own.get(API_URL.format(ean=ean), params=params, headers=headers, timeout=TIMEOUT_SECONDS)
        if resp.status_code == 404:  # Open Food Facts' svar på en vare, den ikke kender
            return None
        if resp.status_code == 200:
            return parse_product(resp.json())
        error = f"HTTP {resp.status_code}"
    except (httpx2.HTTPError, ValueError) as e:
        error = type(e).__name__
    log.warning("off_lookup_failed", extra={"fields": {"error": error}})
    raise Unavailable(error)


def parse_product(data: Any) -> dict[str, Any] | None:
    """Oversæt Open Food Facts' svar til `{name, brand, category, quantity, source}`."""
    if not isinstance(data, dict) or data.get("status") != 1 or not isinstance(data.get("product"), dict):
        return None
    p = data["product"]
    name = _text(p.get("product_name_da")) or _text(p.get("product_name")) or _text(p.get("generic_name"))
    if not name:
        return None
    brands = _text(p.get("brands"))
    return {
        "name": name,
        "brand": brands.split(",")[0].strip() if brands else None,
        "category": _category(p.get("categories_tags")),
        "quantity": _text(p.get("quantity")),
        "source": "openfoodfacts",
    }


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _category(tags: Any) -> str | None:
    if not isinstance(tags, list):
        return None
    for prefix, category in CATEGORY_MAP:
        if any(isinstance(t, str) and t.startswith(prefix) for t in tags):
            return category
    return None
