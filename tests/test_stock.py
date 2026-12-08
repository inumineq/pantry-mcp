import json
import math
import random
from datetime import datetime, timedelta

import pytest

from pantry_mcp import clock
from pantry_mcp.domain import Ambiguous, PantryError
from pantry_mcp.services import stock
from pantry_mcp.services.tx import transaction

TODAY = "2026-12-07"  # frozen_now i conftest


def add(conn, name, quantity, location, **extra):
    """Læg én vare på lager og returnér dens visning."""
    return stock.add_stock(conn, [{"name": name, "quantity": quantity, "location": location, **extra}],
                           source="mcp")["items"][0]


def events(conn, item_id):
    return conn.execute("SELECT * FROM stock_events WHERE stock_item_id = ? ORDER BY id", (item_id,)).fetchall()


def snapshot(conn):
    """Alt, hvad en skrivning kan ændre."""
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY id").fetchall()
            for t in ("stock_items", "stock_events", "products", "aliases")}


def days(n):
    return (clock.today() + timedelta(days=n)).isoformat()


# --- zoner -------------------------------------------------------------------


@pytest.mark.parametrize("ref", ["Fryser", "fryser", "frys", "fryseren", "FRYSER", 2, "2", "freezer"])
def test_resolve_location_accepts_name_prefix_id_and_kind(conn, ref):
    assert stock.resolve_location(conn, ref)["name"] == "Fryser"


def test_resolve_location_handles_danish_letters(conn):
    assert stock.resolve_location(conn, "køl")["name"] == "Køleskab"
    assert stock.resolve_location(conn, "lag")["name"] == "Lager"


def test_unknown_location_lists_the_zones(conn):
    with pytest.raises(PantryError, match="Køleskab, Fryser, Skab, Lager"):
        stock.resolve_location(conn, "garage")


def test_list_locations_counts_active_items(conn):
    add(conn, "Bolognese", 6, "fryser")
    counts = {loc["name"]: loc["items"] for loc in stock.list_locations(conn)}
    assert counts == {"Køleskab": 0, "Fryser": 1, "Skab": 0, "Lager": 0}


# --- tilføj ------------------------------------------------------------------


def test_add_estimates_best_before_from_default_shelf_life(conn):
    conn.execute("INSERT INTO products (name, default_shelf_life_days, created_at)"
                 " VALUES ('Letmælk 1,5% øko.', 7, 'x')")
    item = add(conn, "Letmælk 1,5% øko.", 1, "køl")
    assert (item["best_before"], item["best_before_estimated"], item["days_left"]) == (days(7), True, 7)


@pytest.mark.parametrize("location,days_ahead", [("køl", 7), ("fryser", 90), ("skab", 180), ("lager", None)])
def test_add_estimates_best_before_from_zone_kind(conn, location, days_ahead):
    item = add(conn, "Vare uden produktstandard", 1, location)
    assert (item["best_before"], item["best_before_estimated"], item["days_left"]) == (
        (days(days_ahead), True, days_ahead) if days_ahead else (None, False, None))


def test_freezer_estimate_takes_precedence_over_category(conn):
    item = add(conn, "Kyllingebryst", 1, "fryser", category="Kød")
    assert (item["best_before"], item["best_before_estimated"], item["days_left"]) == (days(90), True, 90)


@pytest.mark.parametrize("name,category", [
    ("Kartofler", "Frugt og grønt"), ("Løg", "Frugt og grønt"), ("Knækbrød", "Brød"),
    ("Tortillas", "Brød"),
])
def test_category_estimates_only_apply_in_fridge(conn, name, category):
    item = add(conn, name, 1, "skab", category=category)
    assert (item["days_left"], item["best_before_estimated"]) == (180, True)


def test_add_does_not_change_existing_stock_dates(conn):
    old = add(conn, "Ældre vare", 1, "skab")
    conn.execute("UPDATE stock_items SET best_before = NULL, best_before_estimated = 0 WHERE id = ?", (old["id"],))
    new = add(conn, "Ny vare", 1, "skab")
    prior = conn.execute("SELECT best_before, best_before_estimated FROM stock_items WHERE id = ?",
                         (old["id"],)).fetchone()
    assert tuple(prior) == (None, 0)
    assert new["best_before_estimated"] is True


def test_long_life_categories_do_not_get_zone_expiry_estimates(conn):
    rice = add(conn, "Ris", 1, "skab", category="Kolonial")
    paper = add(conn, "Toiletpapir", 1, "lager", category="Husholdning")
    assert rice["best_before"] is None
    assert paper["best_before"] is None


def test_add_with_known_best_before_is_not_estimated(conn):
    item = add(conn, "Kokosmælk 17-19% øko.", 3, "skab", best_before="2027-03-01")
    assert (item["best_before"], item["best_before_estimated"]) == ("2027-03-01", False)


def test_add_rejects_bad_input_and_writes_nothing(conn):
    before = snapshot(conn)
    for bad in [{"name": "Smør", "quantity": 0, "location": "køl"},
                {"name": "Smør", "quantity": 1, "location": "garage"},
                {"name": "Smør", "quantity": 1, "location": "køl", "best_before": "i morgen"},
                {"name": "Smør", "quantity": math.inf, "location": "køl"},
                {"name": "Smør", "quantity": math.nan, "location": "køl"}]:
        with pytest.raises(PantryError):
            stock.add_stock(conn, [{"name": "Ost", "quantity": 1, "location": "køl"}, bad], source="mcp")
    assert snapshot(conn) == before


def test_add_does_not_turn_a_new_name_into_a_longer_known_one(conn):
    add(conn, "Æggenudler", 1, "skab", unit="pakke")
    assert add(conn, "Æg", 10, "køl")["product"] == "Æg"
    assert conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0] == 0


def test_add_with_product_id_uses_that_product_even_when_the_name_is_shared(conn):
    for brand in ("Mejeri A", "Mejeri B"):
        conn.execute("INSERT INTO products (name, brand, created_at) VALUES ('Letmælk', ?, 'x')", (brand,))
    with pytest.raises(Ambiguous):
        add(conn, "Letmælk", 1, "køl")
    chosen = conn.execute("SELECT id FROM products WHERE brand = 'Mejeri B'").fetchone()[0]
    assert add(conn, "Letmælk", 1, "køl", product_id=chosen)["product_id"] == chosen
    with pytest.raises(PantryError):
        add(conn, "Letmælk", 1, "køl", product_id=999)


def test_add_logs_an_added_event_with_source_ref(conn):
    item = stock.add_stock(conn, [{"name": "Kokosmælk", "quantity": 3, "location": "skab", "source_ref": "linje-1",
                                   "product_ref": "1001"}],
                           source="import", ref_source="handle:test")["items"][0]
    [ev] = events(conn, item["id"])
    assert (ev["type"], ev["delta"], ev["source"]) == ("added", 3.0, "import")
    assert json.loads(ev["meta_json"]) == {"source_ref": "linje-1"}
    assert conn.execute("SELECT value FROM aliases WHERE kind = 'store_ref'").fetchone()[0] == "handle:test:1001"


def test_label_codes_follow_zone_kind_and_count_per_letter(conn):
    codes = [add(conn, n, 1, loc, label=True)["label_code"]
             for n, loc in [("Bolognese", "fryser"), ("Suppe", "fryser"), ("Rester", "køl"), ("Syltetøj", "skab"),
                            ("Saft", "lager"), ("Lasagne", "fryser")]]
    assert codes == ["F-001", "F-002", "K-001", "S-001", "L-001", "F-003"]
    assert add(conn, "Brød", 1, "fryser")["label_code"] is None


# --- forbrug -----------------------------------------------------------------


def test_consume_by_name_takes_earliest_best_before_first(conn):
    late = add(conn, "Letmælk 1,5% øko.", 1, "køl", best_before="2026-12-15")
    early = add(conn, "Letmælk 1,5% øko.", 1, "køl", best_before="2026-12-10")
    res = stock.consume_stock(conn, "letmælk", 1)
    assert [i["id"] for i in res["items"]] == [early["id"]]
    assert stock.stock_view(conn, early["id"])["status"] == "consumed"
    assert stock.stock_view(conn, late["id"])["quantity"] == 1.0


def test_consume_more_than_one_item_continues_in_fifo_order(conn):
    a = add(conn, "Æg", 4, "køl", best_before="2026-12-10")
    b = add(conn, "Æg", 10, "køl", best_before="2026-12-20")
    res = stock.consume_stock(conn, "æg", 6)
    assert [(i["id"], i["quantity"], i["status"]) for i in res["items"]] == [(a["id"], 0.0, "consumed"),
                                                                            (b["id"], 8.0, "active")]
    assert (res["consumed"], res["shortfall"]) == (6.0, 0.0)


def test_consume_coarse_amount_is_a_fraction_of_the_chosen_item(conn):
    item = add(conn, "Kokosmælk", 400, "køl", unit="ml")
    assert stock.consume_stock(conn, item["id"], "halvt")["items"][0]["quantity"] == 200.0
    assert stock.consume_stock(conn, item["id"], "tomt")["items"][0]["status"] == "consumed"


def test_consume_by_label_code(conn):
    item = add(conn, "Bolognese", 6, "fryser", label=True)
    assert stock.consume_stock(conn, "f-001", 2)["items"][0]["quantity"] == 4.0
    assert item["label_code"] == "F-001"


def test_consume_beyond_stock_empties_and_reports_shortfall(conn):
    add(conn, "Smør", 1, "køl")
    res = stock.consume_stock(conn, "smør", 3)
    assert (res["consumed"], res["shortfall"], res["items"][0]["status"]) == (1.0, 2.0, "consumed")
    assert "Underskud: der manglede 2 stk." in res["message"]


def test_consume_warns_when_it_uses_reserved_stock(conn):
    item = add(conn, "Hakket oksekød", 500, "køl", unit="g")
    conn.execute("INSERT INTO meal_plans (title, start_date, end_date, source, created_at)"
                 " VALUES ('Uge', ?, ?, 'chat', 'x')", (TODAY, TODAY))
    meal = conn.execute("INSERT INTO meals (meal_plan_id, date, name, status)"
                        " VALUES (1, ?, 'Bolognese', 'planned')", (TODAY,)).lastrowid
    conn.execute("INSERT INTO meal_ingredients (meal_id, name, planned_quantity, unit, stock_item_id)"
                 " VALUES (?, 'oksekød', 400, 'g', ?)", (meal, item["id"]))

    res = stock.consume_stock(conn, item["id"], 200)

    assert res["reserved_consumed"] == 100
    assert "100 g reserveret" in res["message"]


def test_consume_same_product_in_two_zones_is_ambiguous_without_location(conn):
    add(conn, "Bolognese", 4, "fryser")
    fridge = add(conn, "Bolognese", 2, "køl")
    with pytest.raises(Ambiguous) as e:
        stock.consume_stock(conn, "bolognese", 1)
    assert {c["location"] for c in e.value.candidates} == {"Fryser", "Køleskab"}
    res = stock.consume_stock(conn, "bolognese", 1, location="køl")
    assert [(i["id"], i["quantity"]) for i in res["items"]] == [(fridge["id"], 1.0)]


def test_consume_ambiguous_name_lists_products(conn):
    add(conn, "Letmælk 1,5% øko.", 1, "køl")
    add(conn, "Letmælk 0,5%", 1, "køl")
    with pytest.raises(Ambiguous) as e:
        stock.consume_stock(conn, "letmælk", 1)
    assert {c["name"] for c in e.value.candidates} == {"Letmælk 1,5% øko.", "Letmælk 0,5%"}


def test_consume_ignores_products_that_are_not_in_stock(conn):
    add(conn, "Letmælk 1,5% øko.", 1, "køl")
    conn.execute("INSERT INTO products (name, created_at) VALUES ('Letmælk 0,5%', 'x')")
    assert stock.consume_stock(conn, "letmælk", 1)["items"][0]["product"] == "Letmælk 1,5% øko."


def test_consume_of_a_used_up_product_does_not_fall_through_to_a_longer_name(conn):
    eggs = add(conn, "Æg", 2, "køl")
    noodles = add(conn, "Æggenudler", 1, "skab", unit="pakke")
    stock.consume_stock(conn, eggs["id"], "all")
    with pytest.raises(PantryError, match="Fandt ingen 'æg' på lager"):
        stock.consume_stock(conn, "æg", 2)
    assert stock.stock_view(conn, noodles["id"])["quantity"] == 1.0


@pytest.mark.parametrize("write", [
    lambda conn: stock.consume_stock(conn, "ost", 1),
    lambda conn: stock.adjust_stock(conn, "ost", 0),
    lambda conn: stock.move_stock(conn, "ost", "fryser"),
    lambda conn: stock.discard_stock(conn, "is", reason="for gammel"),
], ids=["consume", "adjust", "move", "discard"])
def test_writes_by_name_do_not_match_inside_other_words(conn, write):
    add(conn, "Leverpostej", 1, "køl")
    add(conn, "Basmatiris", 1, "skab", unit="kg")
    before = snapshot(conn)
    with pytest.raises(PantryError, match="Fandt ingen"):
        write(conn)
    assert snapshot(conn) == before


@pytest.mark.parametrize("amount", [0, -1, "lidt", "nan", "inf", "1e999", math.nan, math.inf])
def test_consume_rejects_bad_amounts(conn, amount):
    add(conn, "Smør", 1, "køl")
    with pytest.raises(PantryError):
        stock.consume_stock(conn, "smør", amount)


def test_consume_unknown_or_used_up_item_is_an_error(conn):
    item = add(conn, "Smør", 1, "køl")
    stock.consume_stock(conn, item["id"], "all")
    with pytest.raises(PantryError, match="ikke på lager"):
        stock.consume_stock(conn, item["id"], 1)
    with pytest.raises(PantryError, match="Fandt ingen"):
        stock.consume_stock(conn, "smør", 1)


# --- ret, flyt, kassér -------------------------------------------------------


def test_adjust_sets_quantity_and_confirms(conn, frozen_now):
    item = add(conn, "Ris", 1000, "skab", unit="g")
    frozen_now(datetime(2027, 3, 1, 9, 0, tzinfo=clock.TZ))
    assert stock.stock_view(conn, item["id"])["unconfirmed"] is True
    res = stock.adjust_stock(conn, "ris", 1000)
    view = res["items"][0]
    assert (view["quantity"], view["unconfirmed"], view["last_confirmed_at"]) == (1000.0, False,
                                                                                 "2027-03-01T09:00:00+01:00")
    assert events(conn, item["id"])[-1]["reason"] == "bekræftet"
    assert stock.adjust_stock(conn, item["id"], 250)["items"][0]["quantity"] == 250.0


def test_adjust_to_zero_consumes_and_positive_reactivates(conn):
    item = add(conn, "Smør", 1, "køl")
    assert stock.adjust_stock(conn, item["id"], 0)["items"][0]["status"] == "consumed"
    assert stock.adjust_stock(conn, item["id"], 1)["items"][0]["status"] == "active"


def test_adjust_by_name_must_hit_one_item(conn):
    add(conn, "Letmælk", 1, "køl")
    add(conn, "Letmælk", 1, "køl")
    with pytest.raises(Ambiguous):
        stock.adjust_stock(conn, "letmælk", 2)


def test_partial_move_splits_the_item(conn):
    item = add(conn, "Bolognese", 6, "fryser", unit="portion", label=True)
    res = stock.move_stock(conn, "bolognese", "køl", quantity=2)
    old, new = res["items"]
    assert (old["id"], old["quantity"], old["location"], old["label_code"]) == (item["id"], 4.0, "Fryser", "F-001")
    assert (new["quantity"], new["unit"], new["location"], new["product_id"]) == (2.0, "portion", "Køleskab",
                                                                                 item["product_id"])
    assert new["label_code"] == "K-001"
    assert [(e["type"], e["delta"]) for e in events(conn, new["id"])] == [("moved", 2.0)]
    assert [(e["type"], e["delta"]) for e in events(conn, old["id"])] == [("added", 6.0), ("moved", -2.0)]


def test_thawing_gives_two_days_and_freezing_gives_ninety(conn):
    item = add(conn, "Kyllingebryst", 2, "køl", best_before="2026-12-09")
    frozen = stock.move_stock(conn, item["id"], "fryser")["items"][0]
    assert (frozen["id"], frozen["best_before"], frozen["best_before_estimated"]) == (item["id"], days(90), True)
    thawed = stock.move_stock(conn, item["id"], "køl")["items"][0]
    assert (thawed["best_before"], thawed["best_before_estimated"]) == (days(2), True)


def test_move_between_non_freezer_zones_keeps_best_before(conn):
    item = add(conn, "Kokosmælk", 1, "lager", best_before="2027-03-01")
    moved = stock.move_stock(conn, item["id"], "skab")["items"][0]
    assert (moved["location"], moved["best_before"], moved["best_before_estimated"]) == (
        "Skab", "2027-03-01", False)
    assert json.loads(events(conn, item["id"])[-1]["meta_json"]) == {"from_location_id": 4, "to_location_id": 3}


def test_move_rejects_same_zone_and_too_much(conn):
    item = add(conn, "Bolognese", 6, "fryser")
    with pytest.raises(PantryError, match="allerede"):
        stock.move_stock(conn, item["id"], "fryser")
    with pytest.raises(PantryError):
        stock.move_stock(conn, item["id"], "køl", quantity=7)


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_adjust_move_and_discard_reject_non_finite_numbers(conn, bad):
    item = add(conn, "Smør", 2, "køl")
    before = snapshot(conn)
    for write in (lambda: stock.adjust_stock(conn, item["id"], bad),
                  lambda: stock.move_stock(conn, item["id"], "fryser", quantity=bad),
                  lambda: stock.discard_stock(conn, item["id"], reason="mugnet", amount=bad)):
        with pytest.raises(PantryError):
            write()
    assert snapshot(conn) == before


def test_discard_logs_reason_and_marks_discarded(conn):
    item = add(conn, "Agurk", 2, "køl")
    part = stock.discard_stock(conn, "agurk", reason="mugnet", amount=1)
    assert (part["items"][0]["quantity"], part["items"][0]["status"], part["discarded"]) == (1.0, "active", 1.0)
    rest = stock.discard_stock(conn, item["id"], reason="for gammel")
    assert rest["items"][0]["status"] == "discarded"
    assert [(e["type"], e["delta"], e["reason"]) for e in events(conn, item["id"])][1:] == [
        ("discarded", -1.0, "mugnet"), ("discarded", -1.0, "for gammel")]


def test_discard_requires_a_reason(conn):
    add(conn, "Agurk", 2, "køl")
    with pytest.raises(PantryError):
        stock.discard_stock(conn, "agurk", reason=" ")


# --- dry_run og hændelseslog ---------------------------------------------------


def test_dry_run_writes_nothing_but_shows_the_result(conn):
    item = add(conn, "Bolognese", 6, "fryser", label=True)
    before = snapshot(conn)
    calls = [
        lambda: stock.add_stock(conn, [{"name": "Ny vare", "quantity": 1, "location": "køl", "label": True,
                                        "product_ref": "9", "ean": "5700000000009"}], source="mcp", dry_run=True),
        lambda: stock.consume_stock(conn, "bolognese", 2, dry_run=True),
        lambda: stock.adjust_stock(conn, item["id"], 3, dry_run=True),
        lambda: stock.move_stock(conn, "F-001", "køl", quantity=2, dry_run=True),
        lambda: stock.discard_stock(conn, item["id"], reason="test", dry_run=True),
    ]
    results = [call() for call in calls]
    assert snapshot(conn) == before
    assert all(r["dry_run"] for r in results)
    assert results[0]["items"][0]["product"] == "Ny vare"
    assert results[1]["items"][0]["quantity"] == 4.0
    assert [i["location"] for i in results[3]["items"]] == ["Fryser", "Køleskab"]
    assert results[4]["items"][0]["status"] == "discarded"


def test_dry_run_does_not_leave_fts_match_aliases(conn):
    conn.execute("INSERT INTO products (name, created_at) VALUES ('Kokosmælk 17-19% øko.', 'x')")
    stock.add_stock(conn, [{"name": "kokosmælk", "quantity": 1, "location": "skab"}], source="mcp", dry_run=True)
    assert conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0] == 0


def test_replay_quantity_matches_quantity_after_random_operations(conn):
    rng = random.Random(7)
    for name, loc in [("Bolognese", "fryser"), ("Letmælk", "køl"), ("Ris", "skab")]:
        add(conn, name, 10, loc, label=True)
    zones = ["fryser", "køl", "skab", "lager"]
    for _ in range(200):
        rows = conn.execute("SELECT id, quantity FROM stock_items WHERE status = 'active'").fetchall()
        op = rng.choice(["consume", "adjust", "move", "discard", "add"]) if rows else "add"
        row = rng.choice(rows) if rows else None
        try:
            if op == "consume":
                stock.consume_stock(conn, row["id"], rng.choice([0.5, 1, 2.25, "halvt", 30]))
            elif op == "adjust":
                stock.adjust_stock(conn, row["id"], rng.choice([0, 1.5, 4, row["quantity"]]))
            elif op == "move":
                stock.move_stock(conn, row["id"], rng.choice(zones),
                                 quantity=rng.choice([None, row["quantity"] / 3]))
            elif op == "discard":
                stock.discard_stock(conn, row["id"], reason="test", amount=rng.choice([None, 0.3, "halvt"]))
            else:
                add(conn, rng.choice(["Bolognese", "Letmælk", "Ris"]), rng.choice([1, 2.5]), rng.choice(zones))
        except (PantryError, Ambiguous):
            pass
    ids = [r[0] for r in conn.execute("SELECT id FROM stock_items")]
    assert len(ids) > 20
    for sid in ids:
        qty = conn.execute("SELECT quantity FROM stock_items WHERE id = ?", (sid,)).fetchone()[0]
        assert stock.replay_quantity(conn, sid) == pytest.approx(qty, abs=1e-6)


def test_every_status_change_is_logged(conn):
    item = add(conn, "Smør", 1, "køl")
    stock.consume_stock(conn, item["id"], 1)
    assert json.loads(events(conn, item["id"])[-1]["meta_json"]) == {"status": "consumed"}


# --- visning og læsning --------------------------------------------------------


def test_view_has_the_shared_shape_and_counts_reservations(conn):
    item = add(conn, "Hakket oksekød", 500, "køl", unit="g", category="Kød", best_before="2026-12-09")
    conn.execute("INSERT INTO meal_plans (title, start_date, end_date, source, created_at)"
                 " VALUES ('Uge', ?, ?, 'chat', 'x')", (TODAY, TODAY))
    for status, qty in [("planned", 400), ("skipped", 100)]:
        meal = conn.execute("INSERT INTO meals (meal_plan_id, date, name, status) VALUES (1, ?, 'Bolognese', ?)",
                            (TODAY, status)).lastrowid
        conn.execute("INSERT INTO meal_ingredients (meal_id, name, planned_quantity, unit, stock_item_id)"
                     " VALUES (?, 'oksekød', ?, 'g', ?)", (meal, qty, item["id"]))
    view = stock.stock_view(conn, item["id"])
    assert view == {
        "id": item["id"], "product_id": item["product_id"], "product": "Hakket oksekød", "brand": None,
        "category": "Kød", "location": "Køleskab", "location_kind": "fridge",
        "quantity": 500.0, "unit": "g", "reserved": 400.0, "available": 100.0,
        "best_before": "2026-12-09", "best_before_estimated": False, "days_left": 2,
        "unconfirmed": False, "last_confirmed_at": "2026-12-07T12:00:00+01:00",
        "label_code": None, "note": None, "status": "active",
    }


def test_list_stock_filters_by_zone_and_category_and_hides_used_items(conn):
    add(conn, "Bolognese", 6, "fryser", category="Frost")
    milk = add(conn, "Letmælk", 1, "køl", category="Mejeri")
    add(conn, "Smør", 1, "køl", category="Mejeri")
    stock.consume_stock(conn, milk["id"], "all")
    assert [i["product"] for i in stock.list_stock(conn, location="fryseren")] == ["Bolognese"]
    assert [i["product"] for i in stock.list_stock(conn, category="mejeri")] == ["Smør"]
    assert len(stock.list_stock(conn, include_inactive=True)) == 3


def test_search_stock_finds_compound_words_and_shows_all_hits(conn):
    add(conn, "Kokosmælk 17-19% øko.", 3, "skab")
    add(conn, "Letmælk 1,5% øko.", 1, "køl")
    assert [i["product"] for i in stock.search_stock(conn, "kokosmælk")] == ["Kokosmælk 17-19% øko."]
    assert {i["product"] for i in stock.search_stock(conn, "mælk")} == {"Kokosmælk 17-19% øko.",
                                                                        "Letmælk 1,5% øko."}
    assert stock.search_stock(conn, "ost") == []


def test_get_expiring_includes_overdue_and_skips_undated(conn):
    add(conn, "Yoghurt", 1, "køl", best_before="2026-12-05")
    add(conn, "Letmælk", 1, "køl", best_before="2026-12-09")
    add(conn, "Ost", 1, "køl", best_before="2026-12-20")
    add(conn, "Bolognese", 6, "fryser")
    assert [(i["product"], i["days_left"]) for i in stock.get_expiring(conn)] == [("Yoghurt", -2), ("Letmælk", 2)]
    assert len(stock.get_expiring(conn, days=14)) == 3


def test_set_best_before_updates_estimate_and_dry_run(conn):
    item = add(conn, "Yoghurt", 1, "køl")
    result = stock.set_best_before(conn, item["id"], "2026-12-20", dry_run=True)
    assert result["best_before"] == "2026-12-20"
    assert result["best_before_estimated"] is False
    assert stock.stock_view(conn, item["id"])["best_before_estimated"] is True
    stock.set_best_before(conn, item["id"], "2026-12-20")
    assert stock.stock_view(conn, item["id"])["best_before"] == "2026-12-20"


def test_set_best_before_can_clear_date(conn):
    item = add(conn, "Vare med dato", 1, "køl", best_before="2026-12-10")
    result = stock.set_best_before(conn, item["id"], "")
    assert (result["best_before"], result["best_before_estimated"]) == (None, False)
    assert stock.stock_view(conn, item["id"])["best_before"] is None


@pytest.mark.parametrize("value", ["ikke-en-dato", "2026-02-30"])
def test_set_best_before_rejects_invalid_date(conn, value):
    item = add(conn, "Yoghurt", 1, "køl")
    with pytest.raises(PantryError, match="dato"):
        stock.set_best_before(conn, item["id"], value)


def test_set_best_before_rejects_inactive_or_unknown_item(conn):
    item = add(conn, "Yoghurt", 1, "køl")
    stock.consume_stock(conn, item["id"], "all")
    with pytest.raises(PantryError, match="ikke længere"):
        stock.set_best_before(conn, item["id"], "2026-12-20")
    with pytest.raises(PantryError, match="ikke længere"):
        stock.set_best_before(conn, 99999, "2026-12-20")


def test_estimated_stock_appears_in_expiring_list(conn):
    item = add(conn, "Yoghurt", 1, "køl")
    expiring = stock.get_expiring(conn, days=7)
    assert [row["id"] for row in expiring] == [item["id"]]
    assert expiring[0]["best_before_estimated"] is True


# --- transaktioner -------------------------------------------------------------


def test_transaction_rolls_back_on_error_and_supports_nesting(conn):
    with pytest.raises(RuntimeError):
        with transaction(conn):
            conn.execute("INSERT INTO products (name, created_at) VALUES ('A', 'x')")
            raise RuntimeError
    with transaction(conn):
        conn.execute("INSERT INTO products (name, created_at) VALUES ('B', 'x')")
        with transaction(conn, dry_run=True):
            conn.execute("INSERT INTO products (name, created_at) VALUES ('C', 'x')")
        with pytest.raises(PantryError):
            with transaction(conn):
                conn.execute("INSERT INTO products (name, created_at) VALUES ('D', 'x')")
                raise PantryError("nej")
    assert [r[0] for r in conn.execute("SELECT name FROM products")] == ["B"]
    assert not conn.in_transaction


# --- tools gennem MCP-serveren -------------------------------------------------


async def call(server, name, **args):
    result = await server.call_tool(name, args)
    assert not result.is_error, result.content
    return result.structured_content


async def test_set_best_before_tool_updates_estimated_date(server, conn):
    item = add(conn, "Yoghurt", 1, "køl")
    result = await call(server, "set_best_before", item_id=item["id"], best_before="2026-12-20")
    assert result["best_before"] == "2026-12-20"
    assert result["best_before_estimated"] is False


async def test_acceptance_bolognese_in_the_freezer(server):
    added = await call(server, "add_stock", items=[{"name": "Bolognese", "quantity": 6, "unit": "portioner",
                                                    "location": "fryseren", "label": True}])
    assert added["status"] == "ok"
    assert added["items"][0]["label_code"] == "F-001"

    listed = await call(server, "list_stock", location="fryseren")
    assert listed["status"] == "ok"
    assert [(i["product"], i["quantity"], i["unit"], i["location"]) for i in listed["items"]] == [
        ("Bolognese", 6.0, "portioner", "Fryser")]


async def test_tool_list_locations(server):
    res = await call(server, "list_locations")
    assert [loc["name"] for loc in res["locations"]] == ["Køleskab", "Fryser", "Skab", "Lager"]


async def test_tool_search_and_expiring(server, conn):
    add(conn, "Kokosmælk 17-19% øko.", 3, "skab", best_before="2026-12-08")
    assert [i["product"] for i in (await call(server, "search_stock", query="kokosmælk"))["items"]] == [
        "Kokosmælk 17-19% øko."]
    assert [i["product"] for i in (await call(server, "get_expiring", days=2))["items"]] == ["Kokosmælk 17-19% øko."]


async def test_tool_consume_ambiguous_name_returns_candidates(server, conn):
    add(conn, "Letmælk 1,5% øko.", 1, "køl")
    add(conn, "Letmælk 0,5%", 1, "køl")
    res = await call(server, "consume_stock", ref="letmælk", amount=1)
    assert res["status"] == "ambiguous"
    assert res["query"] == "letmælk"
    assert len(res["candidates"]) == 2


async def test_tool_consume_coarse_amount_and_dry_run(server, conn):
    item = add(conn, "Kokosmælk", 400, "køl", unit="ml")
    res = await call(server, "consume_stock", ref=item["id"], amount="halvt", dry_run=True)
    assert (res["status"], res["dry_run"], res["items"][0]["quantity"]) == ("ok", True, 200.0)
    assert stock.stock_view(conn, item["id"])["quantity"] == 400.0


async def test_tool_consume_response_names_shortfall(server, conn):
    item = add(conn, "Smør", 1, "køl")
    result = await call(server, "consume_stock", ref=item["id"], amount=3)
    assert result["shortfall"] == 2
    assert "Underskud" in result["message"]


async def test_tool_consume_response_warns_about_reserved_stock(server, conn):
    item = add(conn, "Oksekød", 1, "køl", unit="pakke")
    conn.execute("INSERT INTO meal_plans (title, start_date, end_date, source, created_at)"
                 " VALUES ('Uge', ?, ?, 'chat', 'x')", (TODAY, TODAY))
    meal = conn.execute("INSERT INTO meals (meal_plan_id, date, name, status)"
                        " VALUES (1, ?, 'Aftensmad', 'planned')", (TODAY,)).lastrowid
    conn.execute("INSERT INTO meal_ingredients (meal_id, name, planned_quantity, unit, stock_item_id)"
                 " VALUES (?, 'oksekød', 1, 'pakke', ?)", (meal, item["id"]))

    result = await call(server, "consume_stock", ref=item["id"], amount=1)

    assert "reserveret til madplanen blev brugt" in result["message"]


async def test_tool_adjust_move_discard(server, conn):
    add(conn, "Bolognese", 6, "fryser", label=True)
    assert (await call(server, "adjust_stock", ref="F-001", quantity=5))["items"][0]["quantity"] == 5.0
    moved = await call(server, "move_stock", ref="bolognese", to_location="køl", quantity=1)
    assert [i["location"] for i in moved["items"]] == ["Fryser", "Køleskab"]
    gone = await call(server, "discard_stock", ref="bolognese", reason="for gammel", location="køl")
    assert gone["items"][0]["status"] == "discarded"


async def test_tools_reject_non_finite_numbers(server, conn):
    add(conn, "Smør", 2, "køl")
    for name, args in [("add_stock", {"items": [{"name": "Mel", "quantity": math.inf, "location": "skab"}]}),
                       ("consume_stock", {"ref": "smør", "amount": math.nan}),
                       ("adjust_stock", {"ref": "smør", "quantity": math.nan}),
                       ("move_stock", {"ref": "smør", "to_location": "fryser", "quantity": math.nan}),
                       ("discard_stock", {"ref": "smør", "reason": "mugnet", "amount": math.inf})]:
        res = await call(server, name, **args)
        assert res["status"] == "error" and "skal være et endeligt tal" in res["message"]
    assert stock.stock_view(conn, 1)["quantity"] == 2


async def test_tool_errors_are_structured(server):
    res = await call(server, "list_stock", location="garage")
    assert res["status"] == "error"
    assert "Fryser" in res["message"]
