"""Indkøbslisten: baselinens forslag og husstandens frie linjer på én fælles liste (B4, B5).

Ejer tabellerne `shopping_lines` og `shopping_checks` (migration 005). Ingen andre moduler skriver
i dem.

- Et forslag regnes live af `baseline.get_shopping_suggestions` og gemmes ikke. Nøglen er
  `b:<baseline_id>`.
- En fri linje ("bagepapir", "2 mælk") gemmes, som den er skrevet. Nøglen er `f:<id>`, og id'et
  vælges af den, der opretter linjen. Linjen slettes aldrig, men får `removed_at`, så en gentaget
  "tilføj" fra en offline-kø ikke vækker den igen.
- Et kryds er et LWW-register pr. linje. Ændringen med det seneste tryk vinder. `at` er
  telefonens tid i millisekunder, højst serverens nu, og ved samme tid afgør `op`. En gentaget
  ændring er uden virkning, og en gammel ændring fra en kø taber til en nyere fra en anden telefon.
- Et kryds på et forslag gælder den mangel, telefonen viste. Ændringen bærer `seen`: listens
  `mark`, det højeste `stock_events.id`, da der blev trykket. Får forslagets vare eller kategori
  nyt lager med et højere id, tæller krydset ikke længere. Det gælder også det lager,
  `stock_lines` selv lægger ind, så et gentaget kald ikke lægger noget på lager to gange.

Tvetydighed afgøres aldrig stille: en linje, hvis navn passer på flere produkter, bliver stående
med `needs_choice`, indtil nogen vælger.
"""

import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pantry_mcp import clock
from pantry_mcp.domain import Ambiguous, EventType, PantryError, Source
from pantry_mcp.services import baseline, imports, matching, stock
from pantry_mcp.services.tx import transaction

TEXT_MAX = 200
MAX_CHANGES = 500
ID = re.compile(r"[A-Za-z0-9_-]{8,64}")

UNIT_WORDS: dict[str, str] = {
    "stk": "stk", "stk.": "stk", "styk": "stk",
    "pk": "pakke", "pk.": "pakke", "pakke": "pakke", "pakker": "pakke",
    "g": "g", "gr": "g", "gram": "g", "kg": "kg", "kilo": "kg",
    "ml": "ml", "dl": "dl", "l": "l", "liter": "l",
    "dåse": "dåse", "dåser": "dåse", "pose": "pose", "poser": "pose",
    "flaske": "flaske", "flasker": "flaske", "bakke": "bakke", "bakker": "bakke",
    "portion": "portion", "portioner": "portion",
}

# "2 x æg" og "2x æg": x'et skal følges af mellemrum, så "2 xylitol" ikke mister et bogstav.
_LEADING_QUANTITY = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:x\s+)?(.*)", re.IGNORECASE)


# --- Offentlig flade -----------------------------------------------------------------------------


def get_list(conn: sqlite3.Connection) -> dict[str, Any]:
    """Hele listen: `{suggestions, free_lines, mark, generated_at}`. Skriver intet.

    `suggestions` er `baseline.get_shopping_suggestions` med to felter mere: `key` ("b:4") og
    `checked`. `free_lines` er de åbne frie linjer i den rækkefølge, de blev skrevet:
    `{key, text, name, quantity, unit, checked, added_by, added_at}`, hvor `name`, `quantity` og
    `unit` er `parse_line(text)`. `mark` er det højeste `stock_events.id`; en telefon sender det
    med som `seen`, når den krydser et forslag af. `generated_at` er serverens tid, så en telefon
    kan se, hvilken af to gemte udgaver der er nyest.
    """
    rows = conn.execute("SELECT * FROM shopping_lines WHERE removed_at IS NULL ORDER BY added_ms, rowid").fetchall()
    return {
        "suggestions": _suggestions(conn),
        "free_lines": [_free_line(r) for r in rows],
        "mark": _mark(conn),
        "generated_at": clock.now().isoformat(timespec="milliseconds"),
    }


def apply_changes(conn: sqlite3.Connection, changes: list[Any], *, source: Source) -> dict[str, Any]:
    """Anvend en telefons ændringer i rækkefølge i én transaktion (B4, B6).

    En ændring er `{op, kind, line, at, ...}`. `op` er ændringens nøgle (8-64 tegn
    `[A-Za-z0-9_-]`), valgt af telefonen. `at` er trykkets tid i millisekunder; den sættes ned til
    serverens nu, så en telefon med uret foran ikke kan låse en linje.
    - `add`: `line` er "f:<id>", `text` linjen. Findes id'et i forvejen (også fjernet), sker intet.
    - `check`: `line` er "b:<id>" eller "f:<id>", `checked` true eller false. På "b:" kræves
      `seen`: listens `mark`. Vinder kun over det gemte kryds, hvis `(at, op)` er større. Ukendt
      eller fjernet linje: intet sker.
    - `remove`: `line` er "f:<id>". Sætter `removed_at`, hvis den ikke allerede er sat.

    Hver ændring valideres for sig. En ugyldig ændring afvises med en dansk besked og stopper ikke
    resten, så én dårlig ændring aldrig blokerer en telefons kø.
    Svar: `{applied, ignored, rejected: [{op, message}]}`. `ignored` tæller ændringer uden
    virkning: gentagelser, ældre kryds og linjer, der ikke findes.
    """
    applied, ignored, rejected = 0, 0, []
    with transaction(conn):
        now_ms, mark = _now_ms(), _mark(conn)
        for raw in changes:
            try:
                change = _parse_change(raw, now_ms=now_ms, mark=mark)
            except PantryError as e:
                rejected.append({"op": raw.get("op") if isinstance(raw, dict) else None, "message": str(e)})
                continue
            recorded = conn.execute("INSERT OR IGNORE INTO shopping_operations (id) VALUES (?)", (raw["op"],))
            if recorded.rowcount and _apply(conn, change, source=source):
                applied += 1
            else:
                ignored += 1
    return {"applied": applied, "ignored": ignored, "rejected": rejected}


def add_lines(conn: sqlite3.Connection, texts: list[str], *, source: Source, dry_run: bool = False) -> dict[str, Any]:
    """Skriv frie linjer på listen for en kalder uden egne nøgler (assistenten).

    Idempotent på indhold: står der allerede en åben linje med samme ord (store og små bogstaver
    ens, se `matching.normalize`), tilføjes den ikke igen. En sprogmodel finder ikke selv på
    nøgler, så det er den form for idempotens, den kan bruge. Telefonen bruger `apply_changes`,
    hvor id'et er nøglen, fordi to telefoner godt må skrive "mælk" hver for sig.
    Svar: `{added, existing, dry_run}` med linjerne i samme form som `free_lines` i `get_list`.
    """
    cleaned = [_clean_text(t) for t in texts]
    added, existing = [], []
    with transaction(conn, dry_run=dry_run):
        rows = conn.execute("SELECT * FROM shopping_lines WHERE removed_at IS NULL").fetchall()
        open_lines = {matching.normalize(r["text"]): r for r in rows}
        now_ms = _now_ms()
        for text in cleaned:
            row = open_lines.get(matching.normalize(text))
            if row is not None:
                existing.append(_free_line(row))
                continue
            line_id = secrets.token_urlsafe(12)
            conn.execute("INSERT INTO shopping_lines (id, text, added_ms, added_by) VALUES (?, ?, ?, ?)",
                         (line_id, text, now_ms, str(source)))
            row = conn.execute("SELECT * FROM shopping_lines WHERE id = ?", (line_id,)).fetchone()
            open_lines[matching.normalize(text)] = row
            added.append(_free_line(row))
    return {"added": added, "existing": existing, "dry_run": dry_run}


def stock_lines(
    conn: sqlite3.Connection,
    keys: list[str],
    choices: dict[str, dict[str, Any]] | None = None,
    *,
    source: Source,
    actor: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Læg afkrydsede linjer på lager, og fjern dem fra listen (B5).

    Kun linjer, der står på listen og er krydset af, lægges på lager; resten springes over. En fri
    linje får bagefter `removed_at` og `stock_item_id`. Et forslags kryds holder op med at tælle,
    fordi varen har fået nyt lager. Et gentaget kald lægger derfor intet på lager to gange.

    Pr. linje:
    - Forslag for et produkt: `missing` i baselinens enhed.
    - Forslag for en kategori: kræver et valg, for der er intet produkt. Kandidaterne er
      kategoriens produkter, senest lagt på lager først. Et nyt navn oprettes med kategorien.
    - Fri linje: `parse_line(text)`. Navnet matches med `matching.resolve_product(create=True)`,
      så "æg" ikke rammer "Æggenudler". Flere hit kræver et valg. Uden mængde lægges 1 på lager.
    `choices[key]` er `{"product_id": 12}` (en kandidat) eller `{"name": "Penne"}` (en anden vare).
    Zonen er `imports.suggest_location`. Hændelserne får `source_ref` "indkoeb:<key>".

    Svar: `{outcomes, dry_run}` med ét udfald pr. nøgle i samme rækkefølge:
    `{key, status: "stocked", item}`, `{key, status: "needs_choice", question, candidates}` eller
    `{key, status: "skipped", reason}`. En `PantryError` (fx ingen zoner eller et ukendt
    produkt-id) ruller hele kaldet tilbage.
    """
    choices = choices or {}
    with transaction(conn, dry_run=dry_run):
        outcomes = [_stock_one(conn, key, choices.get(key) or {}, source=source, actor=actor) for key in keys]
    return {"outcomes": outcomes, "dry_run": dry_run}


def parse_line(text: str) -> dict[str, Any]:
    """Læs mængde og enhed i starten af en fri linje: `{quantity, unit, name}`.

    "2 mælk" → (2.0, None, "mælk"). "500 g hakket okse" → (500.0, "g", "hakket okse").
    "1,5 l letmælk" → (1.5, "l", "letmælk"). "2 x æg" og "2x æg" → (2.0, None, "æg").
    "2 dåser tomater" → (2.0, "dåse", "tomater"). "bagepapir" → (None, None, "bagepapir").
    Kun et tal først tæller: "Kokosmælk 17-19%" er et navn. Bliver navnet tomt ("2 g"), eller er
    tallet 0, er hele teksten navnet.
    """
    whole = " ".join(text.split())
    match = _LEADING_QUANTITY.fullmatch(whole)
    if match:
        quantity, rest, unit = float(match[1].replace(",", ".")), match[2], None
        first, _, after = rest.partition(" ")
        if first.casefold() in UNIT_WORDS:
            unit, rest = UNIT_WORDS[first.casefold()], after
        if quantity > 0 and rest:
            return {"quantity": quantity, "unit": unit, "name": rest}
    return {"quantity": None, "unit": None, "name": whole}


# --- Nøgler og ændringer --------------------------------------------------------------------------


@dataclass(frozen=True)
class _BaselineKey:
    baseline_id: int


@dataclass(frozen=True)
class _FreeKey:
    line_id: str


@dataclass(frozen=True, order=True)
class _Stamp:
    """Et kryds' version. Sorteres på tid og så på nøgle: en total orden, så alle telefoner ender
    med samme kryds, uanset i hvilken rækkefølge ændringerne når frem."""

    ms: int
    op: str


@dataclass(frozen=True)
class _Add:
    ms: int
    line_id: str
    text: str


@dataclass(frozen=True)
class _CheckLine:
    stamp: _Stamp
    line_id: str
    checked: bool


@dataclass(frozen=True)
class _CheckSuggestion:
    stamp: _Stamp
    baseline_id: int
    checked: bool
    seen: int


@dataclass(frozen=True)
class _Remove:
    line_id: str


_Change = _Add | _CheckLine | _CheckSuggestion | _Remove


def _parse_key(text: Any) -> _BaselineKey | _FreeKey:
    if isinstance(text, str):
        kind, _, rest = text.partition(":")
        if kind == "b" and len(rest) <= 19 and rest.isascii() and rest.isdigit():
            baseline_id = int(rest)
            if 1 <= baseline_id <= 2**63 - 1:
                return _BaselineKey(baseline_id)
        if kind == "f" and ID.fullmatch(rest):
            return _FreeKey(rest)
    raise PantryError(f"Ukendt linje: {text!r}.")


def _parse_change(raw: Any, *, now_ms: int, mark: int) -> _Change:
    """Grænsen for én ændring fra en telefon: felter, nøgler, tekst og tal."""
    if not isinstance(raw, dict):
        raise PantryError("En ændring skal være et objekt.")
    op, at, kind = raw.get("op"), raw.get("at"), raw.get("kind")
    if not isinstance(op, str) or not ID.fullmatch(op):
        raise PantryError("Ændringen mangler en gyldig op.")
    if not _count(at):
        raise PantryError("Ændringen mangler tidspunktet at i millisekunder.")
    stamp = _Stamp(min(at, now_ms), op)
    key = _parse_key(raw.get("line"))
    match kind, key:
        case "add", _FreeKey(line_id):
            return _Add(stamp.ms, line_id, _clean_text(raw.get("text")))
        case "check", _:
            checked = raw.get("checked")
            if not isinstance(checked, bool):
                raise PantryError("checked skal være true eller false.")
            if isinstance(key, _FreeKey):
                return _CheckLine(stamp, key.line_id, checked)
            seen = raw.get("seen")
            if not _count(seen):
                raise PantryError("Et kryds på et forslag skal have seen: listens mark.")
            return _CheckSuggestion(stamp, key.baseline_id, checked, min(seen, mark))
        case "remove", _FreeKey(line_id):
            return _Remove(line_id)
    raise PantryError(f"Ukendt ændring {kind!r} på {raw.get('line')!r}.")


def _apply(conn: sqlite3.Connection, change: _Change, *, source: Source) -> bool:
    """Skriv én ændring. Svarer, om den gjorde noget."""
    match change:
        case _Add(ms, line_id, text):
            return conn.execute(
                "INSERT OR IGNORE INTO shopping_lines (id, text, added_ms, added_by) VALUES (?, ?, ?, ?)",
                (line_id, text, ms, str(source)),
            ).rowcount == 1
        case _CheckLine(stamp, line_id, checked):
            row = conn.execute("SELECT checked_ms, check_op FROM shopping_lines WHERE id = ? AND removed_at IS NULL",
                               (line_id,)).fetchone()
            if row is None or not _wins(stamp, _stored(row)):
                return False
            conn.execute("UPDATE shopping_lines SET checked = ?, checked_ms = ?, check_op = ? WHERE id = ?",
                         (int(checked), stamp.ms, stamp.op, line_id))
            return True
        case _CheckSuggestion(stamp, baseline_id, checked, seen):
            if not conn.execute("SELECT 1 FROM baseline WHERE id = ?", (baseline_id,)).fetchone():
                return False
            row = conn.execute("SELECT checked_ms, check_op FROM shopping_checks WHERE baseline_id = ?",
                               (baseline_id,)).fetchone()
            if not _wins(stamp, _stored(row)):
                return False
            conn.execute(
                """INSERT INTO shopping_checks (baseline_id, checked, checked_ms, check_op, seen_event)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (baseline_id) DO UPDATE SET checked = excluded.checked, checked_ms = excluded.checked_ms,
                       check_op = excluded.check_op, seen_event = excluded.seen_event""",
                (baseline_id, int(checked), stamp.ms, stamp.op, seen),
            )
            return True
        case _Remove(line_id):
            return conn.execute("UPDATE shopping_lines SET removed_at = ? WHERE id = ? AND removed_at IS NULL",
                                (clock.iso(clock.now()), line_id)).rowcount == 1


def _wins(new: _Stamp, old: _Stamp | None) -> bool:
    """LWW: `new` erstatter `old`, når den er større. Lig med betyder samme ændring: ingen virkning."""
    return old is None or new > old


def _stored(row: sqlite3.Row | None) -> _Stamp | None:
    return _Stamp(row["checked_ms"], row["check_op"]) if row and row["checked_ms"] is not None else None


# --- Læsning -------------------------------------------------------------------------------------


def _suggestions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    counting = _counting_checks(conn)
    return [{**s, "key": f"b:{s['baseline_id']}", "checked": s["baseline_id"] in counting}
            for s in baseline.get_shopping_suggestions(conn)]


def _counting_checks(conn: sqlite3.Connection) -> set[int]:
    """Baseline-id'er, hvis kryds tæller: krydset af, og puljen har intet nyt lager efter `seen_event`.

    Puljen er produktet for en produkt-baseline og kategoriens produkter for en kategori. Nyt lager
    er en hændelse med `delta > 0`, som ikke er en flytning."""
    checks = conn.execute(
        """SELECT c.baseline_id, c.seen_event, b.product_id, b.category FROM shopping_checks c
           JOIN baseline b ON b.id = c.baseline_id WHERE c.checked = 1"""
    ).fetchall()
    if not checks:
        return set()
    restocks = conn.execute(
        """SELECT e.id, s.product_id, p.category FROM stock_events e
           JOIN stock_items s ON s.id = e.stock_item_id JOIN products p ON p.id = s.product_id
           WHERE e.id > ? AND e.delta > 0 AND e.type <> ?""",
        (min(c["seen_event"] for c in checks), str(EventType.MOVED)),
    ).fetchall()
    return {c["baseline_id"] for c in checks
            if not any(r["id"] > c["seen_event"] and _in_pool(c, r) for r in restocks)}


def _in_pool(check: sqlite3.Row, restock: sqlite3.Row) -> bool:
    if check["product_id"] is not None:
        return restock["product_id"] == check["product_id"]
    return _fold(restock["category"]) == _fold(check["category"])


def _free_line(row: sqlite3.Row) -> dict[str, Any]:
    return {"key": f"f:{row['id']}", "text": row["text"], **parse_line(row["text"]), "checked": bool(row["checked"]),
            "added_by": row["added_by"],
            "added_at": clock.iso(datetime.fromtimestamp(row["added_ms"] / 1000, clock.TZ))}


# --- Læg på lager (B5) ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Put:
    product_id: int
    quantity: float
    unit: str | None
    category: str | None


@dataclass(frozen=True)
class _Ask:
    question: str
    candidates: list[dict[str, Any]]


@dataclass(frozen=True)
class _Skip:
    reason: str


def _stock_one(conn: sqlite3.Connection, key: str, choice: dict[str, Any], *, source: Source,
               actor: str | None) -> dict[str, Any]:
    try:
        parsed = _parse_key(key)
    except PantryError as e:
        return {"key": key, "status": "skipped", "reason": str(e)}
    match parsed:
        case _BaselineKey(baseline_id):
            plan = _plan_suggestion(conn, baseline_id, choice)
        case _FreeKey(line_id):
            plan = _plan_free(conn, line_id, choice)
    match plan:
        case _Skip(reason):
            return {"key": key, "status": "skipped", "reason": reason}
        case _Ask(question, candidates):
            return {"key": key, "status": "needs_choice", "question": question, "candidates": candidates}
    item = _put(conn, plan, key, source=source, actor=actor)
    if isinstance(parsed, _FreeKey):
        conn.execute("UPDATE shopping_lines SET removed_at = ?, stock_item_id = ? WHERE id = ?",
                     (clock.iso(clock.now()), item["id"], parsed.line_id))
    return {"key": key, "status": "stocked", "item": item}


def _plan_suggestion(conn: sqlite3.Connection, baseline_id: int, choice: dict[str, Any]) -> _Put | _Ask | _Skip:
    suggestion = next((s for s in _suggestions(conn) if s["baseline_id"] == baseline_id), None)
    if suggestion is None:
        return _Skip("Står ikke længere på listen.")
    if not suggestion["checked"]:
        return _Skip("Er ikke krydset af.")
    row = conn.execute("SELECT product_id, category FROM baseline WHERE id = ?", (baseline_id,)).fetchone()
    if row["product_id"] is not None:
        return _Put(row["product_id"], suggestion["missing"], suggestion["unit"], None)
    category = row["category"]
    if not choice:
        return _Ask(f"Hvilken vare i {category} blev det?", _category_candidates(conn, category))
    product = _chosen(conn, choice, unit=suggestion["unit"], category=category)
    if not isinstance(product, int):
        return product
    return _Put(product, suggestion["missing"], suggestion["unit"], category)


def _plan_free(conn: sqlite3.Connection, line_id: str, choice: dict[str, Any]) -> _Put | _Ask | _Skip:
    row = conn.execute("SELECT text, checked FROM shopping_lines WHERE id = ? AND removed_at IS NULL",
                       (line_id,)).fetchone()
    if row is None:
        return _Skip("Står ikke længere på listen.")
    if not row["checked"]:
        return _Skip("Er ikke krydset af.")
    parsed = parse_line(row["text"])
    product = _chosen(conn, choice or {"name": parsed["name"]}, unit=parsed["unit"], category=None)
    if not isinstance(product, int):
        return product
    return _Put(product, parsed["quantity"] or 1.0, parsed["unit"], None)


def _chosen(conn: sqlite3.Connection, choice: dict[str, Any], *, unit: str | None,
            category: str | None) -> int | _Ask | _Skip:
    """Produktet for et valg: `{product_id}` som det er, `{name}` matchet med oprettelse."""
    if choice.get("product_id") is not None:
        return int(choice["product_id"])
    name = " ".join(str(choice.get("name") or "").split())
    try:
        return matching.resolve_product(conn, name=name, create=True,
                                        defaults={"category": category, "default_unit": unit})
    except Ambiguous as e:
        return _Ask(f"'{name}' passer på flere varer. Vælg den rigtige:", e.candidates)
    except PantryError as e:
        return _Skip(str(e))


def _put(conn: sqlite3.Connection, put: _Put, key: str, *, source: Source, actor: str | None) -> dict[str, Any]:
    product = conn.execute("SELECT name, category FROM products WHERE id = ?", (put.product_id,)).fetchone()
    if product is None:
        raise PantryError(f"Der findes intet produkt med id {put.product_id}.")
    zone = imports.suggest_location(conn, put.product_id, product["category"] or put.category)
    item = {"name": product["name"], "product_id": put.product_id, "quantity": put.quantity, "unit": put.unit,
            "location": zone["id"], "category": put.category, "source_ref": f"indkoeb:{key}"}
    return stock.add_stock(conn, [item], source=source, actor=actor)["items"][0]


def _category_candidates(conn: sqlite3.Connection, category: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT p.id, p.category FROM products p LEFT JOIN stock_items s ON s.product_id = p.id
           GROUP BY p.id ORDER BY MAX(s.id) IS NULL, MAX(s.id) DESC, p.id"""
    ).fetchall()
    ids = [r["id"] for r in rows if _fold(r["category"]) == _fold(category)]
    return matching.candidates(conn, ids)[:matching.MAX_CANDIDATES]


# --- Små hjælpere --------------------------------------------------------------------------------


def _clean_text(text: Any) -> str:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        raise PantryError("En linje på indkøbslisten må ikke være tom.")
    if len(cleaned) > TEXT_MAX:
        raise PantryError(f"En linje på indkøbslisten må højst have {TEXT_MAX} tegn.")
    return cleaned


def _count(value: Any) -> bool:
    """Et heltal på 0 eller mere, som JSON giver det. `True` er et int i Python, men ikke her."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _fold(text: str | None) -> str:
    return (text or "").strip().casefold()


def _mark(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM stock_events").fetchone()[0]


def _now_ms() -> int:
    return int(clock.now().timestamp() * 1000)
