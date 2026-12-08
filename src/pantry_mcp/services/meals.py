"""Madplan med antaget forbrug.

Ingen registrerer forbrug, så lageret skrider. Madplanen er den bedste kilde: når en planlagt ret
er passeret, antager Pantry, at den blev lavet, trækker ingredienserne fra (`source='assumption'`)
og spørger bagefter kort, hvor meget der faktisk blev brugt.

Livsforløb:
- `register_meal_plan` gemmer retterne og reserverer varer: én `meal_ingredients`-række pr.
  reserveret lagervare (plus en række uden vare for det, der mangler). En plan med samme titel og
  datoer gemmes kun én gang, så et gentaget kald ikke trækker forbruget fra to gange.
- `materialize_assumptions` tager planlagte retter med `date < today`, trækker fra og opretter
  `consumption_assumptions` (`pending`). Retten får status `cooked`; det frigiver reservationen og
  gør funktionen idempotent. Antagelser, hvis spørgsmål har været vist i `AUTO_CONFIRM_DAYS`, bliver
  `confirmed`.
- `get_pending_confirmations` laver højst `MAX_QUESTIONS` spørgsmål, ét pr. ret og produkt.
- `confirm_consumption` bekræfter, retter (via `adjust_stock`, hændelsestype `adjusted`) eller
  afviser. `mark_meal(..., "skipped")` ruller rettens antagelser tilbage.

`consumption_assumptions.assumed_delta` holder den aktuelle nettoeffekt på varen (negativ), så en
senere tilbagerulning altid lægger præcis det tilbage, der er trukket.
"""

import math
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from pantry_mcp import clock
from pantry_mcp.domain import AUTO_CONFIRM_DAYS, MAX_QUESTIONS, LocationKind, PantryError, Source
from pantry_mcp.services import stock
from pantry_mcp.services.recipes import (
    draw,
    draw_order,
    find_stock,
    is_staple,
    normalize_unit,
    product_items,
    q,
    unit_factor,
)
from pantry_mcp.services.tx import transaction

MEAL_STATUSES = ("planned", "cooked", "skipped")
WEEKDAYS = ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag")
MONTHS = ("januar", "februar", "marts", "april", "maj", "juni", "juli", "august", "september", "oktober",
          "november", "december")

# Dyre varer spørges der om først. Kategorier og ord, der peger på kød, fisk og ost.
_VALUABLE_CATEGORIES = ("kød", "fisk", "fjerkræ", "skaldyr", "ost")
_VALUABLE_WORDS = frozenset({"kylling", "laks", "torsk", "rejer", "bacon", "skinke", "ost", "parmesan",
                             "mozzarella", "feta", "lam", "pølser"})
_EPS = 1e-9
_SRC = Source.ASSUMPTION


# --- registrering --------------------------------------------------------------


def register_meal_plan(
    conn: sqlite3.Connection,
    title: str,
    meals: list[dict[str, Any]],
    *,
    source: str = "chat",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Gem en madplan og reservér varer. Ret: `{date, name, recipe_ref?, ingredients[{name, quantity?, unit?}]}`.

    Reservationen tager kun det ledige (`available`) og fordeler sig over flere varer, hvis det
    kræves. Det, der ikke kan reserveres, står i rettens `missing`. Basisvarer og ingredienser uden
    mængde gemmes uden reservation. Mangler en ingrediens enhed, bruges `stk`.

    Idempotent: findes en plan med samme titel og datoer, som har en ret, der ikke er sprunget over,
    gemmes intet. Svaret er den gemte plan med `already_registered=True` og en `message`.
    """
    if not title or not title.strip():
        raise PantryError("Madplanen skal have en titel.")
    if not meals:
        raise PantryError("Madplanen har ingen retter.")
    title = title.strip()
    parsed = [_parse_meal(m) for m in meals]
    start, end = min(m["date"] for m in parsed), max(m["date"] for m in parsed)
    with transaction(conn, dry_run=dry_run):
        saved = conn.execute(
            """SELECT id FROM meal_plans p WHERE title = ? AND start_date = ? AND end_date = ?
               AND EXISTS (SELECT 1 FROM meals m WHERE m.meal_plan_id = p.id AND m.status != 'skipped')""",
            (title, start, end),
        ).fetchone()
        if saved:
            plan_id = saved["id"]
        else:
            plan_id = conn.execute(
                "INSERT INTO meal_plans (title, start_date, end_date, source, created_at) VALUES (?, ?, ?, ?, ?)",
                (title, start, end, source, clock.iso(clock.now())),
            ).lastrowid
            for meal in parsed:
                meal_id = conn.execute("INSERT INTO meals (meal_plan_id, date, name, recipe_ref) VALUES (?, ?, ?, ?)",
                                       (plan_id, meal["date"], meal["name"], meal.get("recipe_ref"))).lastrowid
                for ing in meal["ingredients"]:
                    _reserve(conn, meal_id, ing)
        meal_ids = [r["id"] for r in conn.execute("SELECT id FROM meals WHERE meal_plan_id = ? ORDER BY id",
                                                  (plan_id,))]
        views = [{**meal_view(conn, mid), "missing": _missing(conn, mid)} for mid in meal_ids]
    result = {"meal_plan_id": plan_id, "title": title, "meals": views, "dry_run": dry_run,
              "already_registered": saved is not None}
    if saved:
        result["message"] = (f"Madplanen '{title}' ({start} til {end}) er allerede gemt med id {plan_id}, så intet er "
                             "gemt igen. Skal den erstattes, så sæt dens retter til skipped med mark_meal, og gem "
                             "den nye bagefter.")
    return result


def _reserve(conn: sqlite3.Connection, meal_id: int, ing: dict[str, Any]) -> None:
    """Skriv rækkerne for én ingrediens: en pr. reserveret vare og en uden vare for det, der mangler."""
    name, quantity, unit = ing["name"], ing.get("quantity"), ing.get("unit") or "stk"
    product_id, items, _ = find_stock(conn, name)
    insert = ("INSERT INTO meal_ingredients (meal_id, product_id, name, planned_quantity, unit, stock_item_id)"
              " VALUES (?, ?, ?, ?, ?, ?)")
    if is_staple(name) or quantity is None:
        conn.execute(insert, (meal_id, product_id, name, quantity or 0, unit, None))
        return
    takes, taken, _ = draw(items, quantity, unit, field="available")
    for item, amount in takes:
        # Gemmes i varens enhed, så `reserved` i stock_view summerer rigtigt. Kunne enheden ikke
        # omregnes, er der talt antal (samme tal); opskriftens enhed beholdes, så usikkerheden følger med.
        row_unit = item["unit"] if unit_factor(unit, item["unit"]) is not None else unit
        _insert_ingredient(conn, insert, (meal_id, product_id, name, amount, row_unit, item["id"]))
    short = q(quantity - taken)
    if short > _EPS:
        _insert_ingredient(conn, insert, (meal_id, product_id, name, short, unit, None))


def _insert_ingredient(conn: sqlite3.Connection, sql: str, values: tuple[Any, ...]) -> None:
    try:
        conn.execute(sql, values)
    except sqlite3.IntegrityError as exc:
        if "meal_ingredients.unit" in str(exc):
            raise PantryError("Ingrediensen skal have en gyldig enhed, f.eks. stk.") from exc
        raise


def _missing(conn: sqlite3.Connection, meal_id: int) -> list[dict[str, Any]]:
    """Rettens ingredienser uden reservation. `uncertain`: en del er reserveret i en enhed, der ikke kunne
    omregnes, så der er talt antal."""
    rows = conn.execute(
        """SELECT mi.name, mi.planned_quantity, mi.unit, mi.stock_item_id, s.unit AS item_unit
           FROM meal_ingredients mi LEFT JOIN stock_items s ON s.id = mi.stock_item_id
           WHERE mi.meal_id = ? ORDER BY mi.id""", (meal_id,)).fetchall()
    counted = {r["name"] for r in rows if r["stock_item_id"] and unit_factor(r["unit"], r["item_unit"]) is None}
    return [{"name": r["name"], "missing": float(r["planned_quantity"]), "unit": r["unit"],
             "uncertain": r["name"] in counted}
            for r in rows if r["stock_item_id"] is None and r["planned_quantity"] > _EPS and not is_staple(r["name"])]


def _parse_meal(meal: dict[str, Any]) -> dict[str, Any]:
    name = str(meal.get("name") or "").strip()
    if not name:
        raise PantryError("Hver ret skal have et navn.")
    try:
        day = date.fromisoformat(str(meal.get("date") or "").strip()).isoformat()
    except ValueError:
        raise PantryError(f"Retten '{name}' mangler en dato i formatet ÅÅÅÅ-MM-DD.") from None
    ingredients = []
    for ing in meal.get("ingredients") or []:
        ing_name = str(ing.get("name") or "").strip()
        quantity = ing.get("quantity")
        if not ing_name:
            raise PantryError(f"En ingrediens i '{name}' mangler et navn.")
        if quantity is not None and (isinstance(quantity, bool) or not math.isfinite(quantity) or quantity <= 0):
            raise PantryError(f"Mængden for '{ing_name}' i '{name}' skal være et tal større end 0.")
        ingredients.append({"name": ing_name, "quantity": None if quantity is None else float(quantity),
                            "unit": ing.get("unit")})
    return {"name": name, "date": day, "recipe_ref": meal.get("recipe_ref"), "ingredients": ingredients}


def meal_view(conn: sqlite3.Connection, meal_id: int) -> dict[str, Any]:
    meal = _meal(conn, meal_id)
    rows = conn.execute(
        """SELECT mi.*, l.name AS location FROM meal_ingredients mi
           LEFT JOIN stock_items s ON s.id = mi.stock_item_id LEFT JOIN locations l ON l.id = s.location_id
           WHERE mi.meal_id = ? ORDER BY mi.id""", (meal_id,)).fetchall()
    return {
        "id": meal["id"], "meal_plan_id": meal["meal_plan_id"], "date": meal["date"], "name": meal["name"],
        "recipe_ref": meal["recipe_ref"], "status": meal["status"],
        "ingredients": [{"name": r["name"], "quantity": float(r["planned_quantity"]), "unit": r["unit"],
                         "stock_item_id": r["stock_item_id"], "location": r["location"]} for r in rows],
    }


# --- antagelser ------------------------------------------------------------------


def materialize_assumptions(conn: sqlite3.Connection) -> dict[str, int]:
    """Antag forbruget for passerede retter og autobekræft gamle antagelser. Idempotent.

    Planlagte retter med `date < today` trækkes fra og får status `cooked`, så de aldrig trækkes
    igen. Ubesvarede antagelser, hvis spørgsmål blev vist for mindst `AUTO_CONFIRM_DAYS` siden,
    bliver `confirmed`.
    """
    today = clock.today().isoformat()
    with transaction(conn):
        due = conn.execute("SELECT id FROM meals WHERE status = 'planned' AND date < ? ORDER BY date, id",
                           (today,)).fetchall()
        created = sum(_assume_meal(conn, r["id"]) for r in due)
        cutoff = clock.now() - timedelta(days=AUTO_CONFIRM_DAYS)
        pending = conn.execute("SELECT id, asked_at FROM consumption_assumptions WHERE status = 'pending'").fetchall()
        old = [r["id"] for r in pending if r["asked_at"] and datetime.fromisoformat(r["asked_at"]) <= cutoff]
        for aid in old:
            conn.execute("UPDATE consumption_assumptions SET status = 'confirmed', resolved_at = ? WHERE id = ?",
                         (clock.iso(clock.now()), aid))
    return {"meals": len(due), "assumptions": created, "auto_confirmed": len(old)}


def _assume_meal(conn: sqlite3.Connection, meal_id: int) -> int:
    """Træk rettens ingredienser fra, opret antagelser og sæt status `cooked`. Antal antagelser."""
    rows = conn.execute("SELECT * FROM meal_ingredients WHERE meal_id = ? ORDER BY id", (meal_id,)).fetchall()
    created = 0
    for row in rows:
        if is_staple(row["name"]) or row["planned_quantity"] <= _EPS:
            continue
        for item, amount in draw(_candidates(conn, row), row["planned_quantity"], row["unit"])[0]:
            stock.consume_stock(conn, item["id"], amount, source=_SRC)
            conn.execute(
                "INSERT INTO consumption_assumptions (meal_id, stock_item_id, assumed_delta, created_at)"
                " VALUES (?, ?, ?, ?)", (meal_id, item["id"], -amount, clock.iso(clock.now())))
            created += 1
    conn.execute("UPDATE meals SET status = 'cooked' WHERE id = ?", (meal_id,))
    return created


def _candidates(conn: sqlite3.Connection, row: sqlite3.Row) -> list[dict[str, Any]]:
    """Varer at trække fra: den reserverede først, så andre aktive varer af samme produkt."""
    product_id = row["product_id"]
    if product_id is None:
        product_id, _, _ = find_stock(conn, row["name"])
    items = product_items(conn, product_id) if product_id is not None else []
    reserved = [i for i in items if i["id"] == row["stock_item_id"]]
    return reserved + [i for i in items if i["id"] != row["stock_item_id"]]


def get_pending_confirmations(conn: sqlite3.Connection, limit: int = MAX_QUESTIONS, *,
                              mark_asked: bool = True) -> dict[str, Any]:
    """De vigtigste ubesvarede antagelser som færdige spørgsmål på dansk, højst `limit`.

    Ét spørgsmål pr. ret og produkt. Dyre varer (kød, fisk, ost) og letfordærvelige (køl, kort
    holdbarhed) kommer først. Basisvarer udelades. Kalder `materialize_assumptions` først.
    """
    materialize_assumptions(conn)
    limit = max(1, min(int(limit), MAX_QUESTIONS))
    groups = [g for g in _groups(conn, "a.status = 'pending'") if not is_staple(g["ingredient"])]
    groups.sort(key=_priority)
    chosen = groups[:limit]
    if mark_asked:
        now = clock.iso(clock.now())
        with transaction(conn):
            for g in chosen:
                for aid in g["assumption_ids"]:
                    conn.execute("UPDATE consumption_assumptions SET asked_at = COALESCE(asked_at, ?) WHERE id = ?",
                                 (now, aid))
    questions = [{k: v for k, v in g.items() if not k.startswith("_")} for g in chosen]
    return {"questions": questions, "remaining": len(groups) - len(chosen)}


def _groups(conn: sqlite3.Connection, where: str, args: tuple = ()) -> list[dict[str, Any]]:
    """Antagelser samlet pr. (ret, produkt) med plan, antaget mængde og spørgsmål."""
    rows = conn.execute(
        f"""SELECT a.*, s.product_id, s.unit FROM consumption_assumptions a
            JOIN stock_items s ON s.id = a.stock_item_id WHERE {where} ORDER BY a.id""", args).fetchall()
    by_key: dict[tuple[int, int], list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        by_key[(r["meal_id"], r["product_id"])].append(r)
    today = clock.today()
    out = []
    for (meal_id, product_id), group in by_key.items():
        meal = _meal(conn, meal_id)
        unit = group[0]["unit"]
        ingredient_rows = conn.execute("SELECT * FROM meal_ingredients WHERE meal_id = ? AND product_id = ?",
                                       (meal_id, product_id)).fetchall()
        planned, uncertain = 0.0, False
        for r in ingredient_rows:
            factor = unit_factor(r["unit"], unit)
            uncertain |= factor is None
            planned += r["planned_quantity"] * (factor or 1.0)
        ingredient = ingredient_rows[0]["name"] if ingredient_rows else stock.stock_view(
            conn, group[0]["stock_item_id"])["product"]
        assumed = q(sum(-r["assumed_delta"] for r in group))
        views = [stock.stock_view(conn, r["stock_item_id"]) for r in group]
        meal_date = date.fromisoformat(meal["date"])
        out.append({
            "assumption_id": group[0]["id"], "assumption_ids": [r["id"] for r in group], "meal_id": meal_id,
            "meal": meal["name"], "date": meal["date"], "product": views[0]["product"], "ingredient": ingredient,
            "planned": q(planned), "assumed": assumed, "unit": unit, "uncertain": uncertain,
            "question": _question(meal["name"], meal_date, today, ingredient, q(planned), assumed, unit, uncertain),
            "_views": views, "_meal_date": meal_date,
        })
    return out


def _priority(g: dict[str, Any]) -> tuple:
    """Lavest først: høj værdi og kort holdbarhed foran, ældste ret ved lighed."""
    view = min(g["_views"], key=draw_order)
    category = (view["category"] or "").casefold()
    names = set(w.casefold() for w in (g["product"] + " " + g["ingredient"]).split())
    valuable = any(c in category for c in _VALUABLE_CATEGORIES) or bool(names & _VALUABLE_WORDS) or any(
        "kød" in w for w in names)
    kind = view["location_kind"]
    perishable = {LocationKind.FRIDGE: 2, LocationKind.FREEZER: 1}.get(kind, 0)
    days_left = view["days_left"] if view["days_left"] is not None else 10_000
    if days_left <= 3:
        perishable += 1
    return (-(2 * valuable + perishable), days_left, g["_meal_date"], g["assumption_id"])


def _question(meal: str, meal_date: date, today: date, ingredient: str, planned: float, assumed: float, unit: str,
              uncertain: bool) -> str:
    text = f"Du lavede {_lower_first(meal)} {when(meal_date, today)}. Planen siger {_amount(planned, unit, ingredient)}"
    if assumed < planned - _EPS:
        text += f", men der var kun {_amount(assumed, unit)} på lager, så jeg har trukket {_fmt(assumed)} fra"
    text += "."
    if uncertain:
        text += " Opskriftens enhed passede ikke med lagerets, så jeg har regnet i antal."
    return text + " Hvor mange brugte du?" if normalize_unit(unit) == "stk" else text + " Hvor meget brugte du?"


def when(meal_date: date, today: date) -> str:
    """"i går", "i tirsdags" eller "søndag den 29. november"."""
    days = (today - meal_date).days
    if days <= 0:
        return "i dag"
    if days == 1:
        return "i går"
    weekday = WEEKDAYS[meal_date.weekday()]
    if days < 7:
        return f"i {weekday}s"
    return f"{weekday} den {meal_date.day}. {MONTHS[meal_date.month - 1]}"


def _fmt(x: float) -> str:
    return f"{x:g}" if float(x).is_integer() else f"{x:.2f}".rstrip("0").replace(".", ",")


def _amount(x: float, unit: str, name: str | None = None) -> str:
    parts = [_fmt(x)] + ([] if normalize_unit(unit) == "stk" else [unit])
    if name:
        parts.append(_lower_first(name))
    return " ".join(parts)


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


# --- svar ------------------------------------------------------------------------


def confirm_consumption(
    conn: sqlite3.Connection,
    *,
    assumption_id: int | None = None,
    meal_id: int | None = None,
    actual_quantity: float | None = None,
    remaining_quantity: float | None = None,
    rejected: bool = False,
    source: str = _SRC,
    actor: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Besvar et spørgsmål. Et `assumption_id` gælder hele spørgsmålet (ret + produkt).

    - Uden mængde: bekræft. Et `meal_id` bekræfter alle ubesvarede antagelser for retten ("ja").
    - `actual_quantity`: så meget blev brugt (i spørgsmålets enhed). Forskellen rettes på lageret.
    - `remaining_quantity`: så meget er der tilbage af varen nu.
    - `rejected=True`: varen blev ikke brugt; det trukne lægges tilbage.
    Rettelser går gennem `adjust_stock` og logges som `adjusted` med `source` og `actor` (den, der
    svarer). Standard er `source='assumption'`.
    """
    if (assumption_id is None) == (meal_id is None):
        raise PantryError("Angiv enten assumption_id eller meal_id.")
    given = [actual_quantity is not None, remaining_quantity is not None, rejected]
    if sum(given) > 1:
        raise PantryError("Angiv højst én af actual_quantity, remaining_quantity og rejected.")
    for value in (actual_quantity, remaining_quantity):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise PantryError("Mængden skal være et tal på 0 eller mere.")

    with transaction(conn, dry_run=dry_run):
        materialize_assumptions(conn)
        if meal_id is not None:
            _meal(conn, meal_id)
            if actual_quantity is not None or remaining_quantity is not None:
                raise PantryError("En rettelse gælder én vare: brug assumption_id fra spørgsmålet.")
            # "ja" bekræfter det ubesvarede; en afvisning ruller alt rettens forbrug tilbage.
            where = "a.status != 'rejected'" if rejected else "a.status = 'pending'"
            groups = _groups(conn, f"a.meal_id = ? AND {where}", (meal_id,))
            if not groups:
                raise PantryError("Retten har ingen antagelser at besvare.")
        else:
            row = conn.execute("SELECT * FROM consumption_assumptions WHERE id = ?", (assumption_id,)).fetchone()
            if row is None:
                raise PantryError(f"Antagelsen med id {assumption_id} findes ikke.")
            if row["status"] == "rejected":
                raise PantryError("Antagelsen er allerede afvist.")
            product_id = stock.stock_view(conn, row["stock_item_id"])["product_id"]
            groups = [g for g in _groups(conn, "a.meal_id = ? AND a.status != 'rejected'", (row["meal_id"],))
                      if g["_views"][0]["product_id"] == product_id]

        resolved, touched = [], []
        for g in groups:
            if rejected:
                target, status = 0.0, "rejected"
            elif actual_quantity is not None:
                target, status = float(actual_quantity), "corrected"
            elif remaining_quantity is not None:
                left = sum(v["quantity"] for v in _fresh(conn, g))
                target, status = max(g["assumed"] + left - float(remaining_quantity), 0.0), "corrected"
            else:
                target, status = g["assumed"], "confirmed"
            # En afvisning lægger tilbage uden at nogen har set varen; den bekræftes ikke.
            taken, shortfall = _set_taken(conn, g["assumption_ids"], target, source=source, actor=actor,
                                          confirm=not rejected)
            now = clock.iso(clock.now())
            for aid in g["assumption_ids"]:
                conn.execute("UPDATE consumption_assumptions SET status = ?, resolved_at = ? WHERE id = ?",
                             (status, now, aid))
            resolved.append({"assumption_ids": g["assumption_ids"], "meal": g["meal"], "product": g["product"],
                             "status": status, "taken": taken, "unit": g["unit"], "shortfall": shortfall})
            touched += [v["id"] for v in g["_views"]]
        items = [stock.stock_view(conn, i) for i in dict.fromkeys(touched)]
    return {"resolved": resolved, "items": items, "dry_run": dry_run}


def _fresh(conn: sqlite3.Connection, group: dict[str, Any]) -> list[dict[str, Any]]:
    ids = dict.fromkeys(v["id"] for v in group["_views"])
    return [stock.stock_view(conn, i) for i in ids]


def _set_taken(conn: sqlite3.Connection, assumption_ids: list[int], target: float, *, source: str,
               actor: str | None, confirm: bool) -> tuple[float, float]:
    """Ret lageret, så antagelserne tilsammen har trukket `target`. Returnerer (taget, mangel).

    Mindre end nu: læg tilbage i omvendt rækkefølge. Mere: træk fra varerne i rækkefølge, så længe
    der er noget. Hver ændring går gennem `adjust_stock` (hændelsestype `adjusted`, bekræfter varen
    kun med `confirm`), og `assumed_delta` opdateres til nettoeffekten.
    """
    rows = [conn.execute("SELECT * FROM consumption_assumptions WHERE id = ?", (aid,)).fetchone()
            for aid in assumption_ids]
    taken = {r["id"]: -float(r["assumed_delta"]) for r in rows}
    diff = q(target - sum(taken.values()))
    order = rows if diff > 0 else list(reversed(rows))
    for r in order:
        if abs(diff) <= _EPS:
            break
        current = float(conn.execute("SELECT quantity FROM stock_items WHERE id = ?",
                                     (r["stock_item_id"],)).fetchone()[0])
        change = min(diff, current) if diff > 0 else -min(-diff, taken[r["id"]])
        if abs(change) <= _EPS:
            continue
        stock.adjust_stock(conn, r["stock_item_id"], q(current - change), source=source, actor=actor,
                           confirm=confirm)
        taken[r["id"]] = q(taken[r["id"]] + change)
        diff = q(diff - change)
        conn.execute("UPDATE consumption_assumptions SET assumed_delta = ? WHERE id = ?", (-taken[r["id"]], r["id"]))
    return q(sum(taken.values())), max(diff, 0.0)


def mark_meal(conn: sqlite3.Connection, meal_id: int, status: str, *, source: str = _SRC, actor: str | None = None,
              dry_run: bool = False) -> dict[str, Any]:
    """Sæt en rets status. Tilbagelægning logges med `source` og `actor`; nye antagelser altid som
    `source='assumption'`.

    - `skipped`: retten blev ikke lavet. Reservationen frigives, og trukne antagelser lægges tilbage.
    - `cooked`: retten er lavet. Var den planlagt, trækkes ingredienserne fra nu som antagelser.
    - `planned`: tilbage til planen; evt. antagelser lægges tilbage, og varerne reserveres igen.
    """
    if status not in MEAL_STATUSES:
        raise PantryError(f"Ukendt status '{status}'. Brug en af: {', '.join(MEAL_STATUSES)}.")
    with transaction(conn, dry_run=dry_run):
        materialize_assumptions(conn)
        meal = _meal(conn, meal_id)
        rolled_back = 0
        if status == "cooked":
            if meal["status"] != "cooked":
                _assume_meal(conn, meal_id)
        else:
            active = conn.execute("SELECT id FROM consumption_assumptions WHERE meal_id = ? AND status != 'rejected'"
                                  " ORDER BY id", (meal_id,)).fetchall()
            for r in active:
                _set_taken(conn, [r["id"]], 0.0, source=source, actor=actor, confirm=False)
                conn.execute("UPDATE consumption_assumptions SET status = 'rejected', resolved_at = ? WHERE id = ?",
                             (clock.iso(clock.now()), r["id"]))
            rolled_back = len(active)
            conn.execute("UPDATE meals SET status = ? WHERE id = ?", (status, meal_id))
        view = meal_view(conn, meal_id)
        items = [stock.stock_view(conn, i["stock_item_id"]) for i in view["ingredients"] if i["stock_item_id"]]
    return {"meal": view, "rolled_back": rolled_back, "items": items, "dry_run": dry_run}


def _meal(conn: sqlite3.Connection, meal_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    if row is None:
        raise PantryError(f"Retten med id {meal_id} findes ikke.")
    return row
