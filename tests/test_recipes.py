import pytest

from pantry_mcp.domain import PantryError
from pantry_mcp.services import recipes, stock


def add(conn, name, quantity, location, **extra):
    return stock.add_stock(conn, [{"name": name, "quantity": quantity, "location": location, **extra}],
                           source="mcp")["items"][0]


def snapshot(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY id").fetchall() for t in ("stock_items", "stock_events")}


# --- enheder og basisvarer -------------------------------------------------------


@pytest.mark.parametrize("src, dst, factor", [("kg", "g", 1000), ("g", "kg", 0.001), ("dl", "ml", 100),
                                              ("l", "dl", 10), ("ml", "l", 0.001), ("stk.", "stk", 1),
                                              (None, "stk", 1), ("Dåse", "dåse", 1)])
def test_unit_factor_within_one_dimension(src, dst, factor):
    assert recipes.unit_factor(src, dst) == pytest.approx(factor)


@pytest.mark.parametrize("src, dst", [("g", "ml"), ("dåse", "ml"), ("stk", "g"), ("kg", "l")])
def test_unit_factor_refuses_across_dimensions(src, dst):
    assert recipes.unit_factor(src, dst) is None


@pytest.mark.parametrize("name, staple", [("salt", True), ("Olivenolie ekstra jomfru", True), ("sort peber", True),
                                          ("vand", True), ("peberfrugt", False), ("æg", False),
                                          ("kokosmælk", False)])
def test_staples(name, staple):
    assert recipes.is_staple(name) is staple


# --- check_recipe ----------------------------------------------------------------


def test_check_recipe_sorts_into_have_partial_and_missing(conn):
    add(conn, "Æg", 4, "køl")
    add(conn, "Kokosmælk", 400, "skab", unit="ml")
    res = recipes.check_recipe(conn, [
        {"name": "æg", "quantity": 6},
        {"name": "kokosmælk", "quantity": 4, "unit": "dl"},
        {"name": "hakkede tomater", "quantity": 400, "unit": "g"},
        {"name": "salt"},
    ])
    assert [(i["name"], i["available"], i["missing"]) for i in res["partial"]] == [("æg", 4.0, 2.0)]
    assert [i["name"] for i in res["have"]] == ["kokosmælk", "salt"]
    assert res["have"][0]["uncertain"] is False
    assert res["have"][1]["staple"] is True
    assert [(i["name"], i["missing"]) for i in res["missing"]] == [("hakkede tomater", 400.0)]


def test_check_recipe_converts_mass_and_marks_uncertain_counts(conn):
    add(conn, "Hvedemel", 1, "skab", unit="kg")
    add(conn, "Kokosmælk", 3, "skab", unit="stk")
    res = recipes.check_recipe(conn, [{"name": "hvedemel", "quantity": 1500, "unit": "g"},
                                      {"name": "kokosmælk", "quantity": 2, "unit": "dåse"}])
    [flour] = res["partial"]
    assert (flour["available"], flour["missing"], flour["uncertain"]) == (1000.0, 500.0, False)
    [coconut] = res["have"]
    assert coconut["uncertain"] is True
    assert "antal" in coconut["note"]


def test_grams_against_packs_count_as_one_pack(conn):
    beef = add(conn, "Hakket oksekød", 3, "køl", unit="pakke")
    lasagne = [{"name": "hakket oksekød", "quantity": 400, "unit": "g"}]
    check = recipes.check_recipe(conn, lasagne)
    assert ([h["uncertain"] for h in check["have"]], check["partial"]) == ([True], [])
    res = recipes.consume_recipe(conn, lasagne, dry_run=False)
    assert res["consumed"][0]["shortfall"] == 0.0
    assert stock.stock_view(conn, beef["id"])["quantity"] == 2.0


def test_check_recipe_respects_reservations(conn):
    eggs = add(conn, "Æg", 6, "køl")
    conn.execute("INSERT INTO meal_plans (title, start_date, end_date, source, created_at)"
                 " VALUES ('Uge', '2026-12-08', '2026-12-08', 'chat', 'x')")
    conn.execute("INSERT INTO meals (meal_plan_id, date, name) VALUES (1, '2026-12-08', 'Shakshuka')")
    conn.execute("INSERT INTO meal_ingredients (meal_id, name, planned_quantity, unit, stock_item_id)"
                 " VALUES (1, 'æg', 4, 'stk', ?)", (eggs["id"],))
    res = recipes.check_recipe(conn, [{"name": "æg", "quantity": 3}])
    assert [(i["available"], i["missing"]) for i in res["partial"]] == [(2.0, 1.0)]


def test_ingredients_do_not_match_inside_other_words(conn):
    liver = add(conn, "Leverpostej", 1, "køl")
    add(conn, "Basmatiris", 1, "skab", unit="kg")
    res = recipes.check_recipe(conn, [{"name": "ost", "quantity": 100, "unit": "g"}, {"name": "is", "quantity": 1}])
    assert [i["name"] for i in res["missing"]] == ["ost", "is"]
    res = recipes.consume_recipe(conn, [{"name": "ost", "quantity": 1}], dry_run=False)
    assert (res["consumed"], [m["name"] for m in res["missing"]]) == ([], ["ost"])
    assert stock.stock_view(conn, liver["id"])["quantity"] == 1.0


def test_check_recipe_without_quantity_only_checks_presence(conn):
    add(conn, "Æg", 1, "køl")
    res = recipes.check_recipe(conn, [{"name": "æg"}, {"name": "persille"}])
    assert [i["name"] for i in res["have"]] == ["æg"]
    assert [i["name"] for i in res["missing"]] == ["persille"]


def test_check_recipe_rejects_bad_input(conn):
    with pytest.raises(PantryError):
        recipes.check_recipe(conn, [])
    with pytest.raises(PantryError):
        recipes.check_recipe(conn, [{"name": "æg", "quantity": -1}])
    with pytest.raises(PantryError):
        recipes.check_recipe(conn, [{"name": "æg", "quantity": float("inf")}])


# --- consume_recipe --------------------------------------------------------------


def test_consume_recipe_is_dry_run_by_default(conn):
    add(conn, "Æg", 6, "køl")
    before = snapshot(conn)
    res = recipes.consume_recipe(conn, [{"name": "æg", "quantity": 4}])
    assert res["dry_run"] is True
    assert res["consumed"][0]["items"][0]["quantity"] == 2.0
    assert snapshot(conn) == before


def test_consume_recipe_draws_fifo_skips_staples_and_logs(conn):
    early = add(conn, "Æg", 4, "køl", best_before="2026-12-10")
    late = add(conn, "Æg", 10, "køl", best_before="2026-12-20")
    coconut = add(conn, "Kokosmælk", 400, "skab", unit="ml")
    res = recipes.consume_recipe(conn, [{"name": "æg", "quantity": 6},
                                        {"name": "kokosmælk", "quantity": 2, "unit": "dl"},
                                        {"name": "salt", "quantity": 1, "unit": "tsk"},
                                        {"name": "koriander", "quantity": 1}], dry_run=False)
    assert [s["name"] for s in res["skipped"]] == ["salt"]
    assert [m["name"] for m in res["missing"]] == ["koriander"]
    assert stock.stock_view(conn, early["id"])["status"] == "consumed"
    assert stock.stock_view(conn, late["id"])["quantity"] == 8.0
    assert stock.stock_view(conn, coconut["id"])["quantity"] == 200.0
    for item in (early, late, coconut):
        assert stock.replay_quantity(conn, item["id"]) == stock.stock_view(conn, item["id"])["quantity"]


def test_consume_recipe_takes_from_fridge_before_freezer(conn):
    frozen = add(conn, "Bolognese", 4, "fryser", unit="portion", best_before="2026-12-09")
    thawed = add(conn, "Bolognese", 2, "køl", unit="portion", best_before="2026-12-11")
    recipes.consume_recipe(conn, [{"name": "bolognese", "quantity": 3, "unit": "portion"}], dry_run=False)
    assert stock.stock_view(conn, thawed["id"])["status"] == "consumed"
    assert stock.stock_view(conn, frozen["id"])["quantity"] == 3.0


def test_consume_recipe_reports_shortfall(conn):
    add(conn, "Æg", 2, "køl")
    [eggs] = recipes.consume_recipe(conn, [{"name": "æg", "quantity": 6}], dry_run=False)["consumed"]
    assert (eggs["taken"], eggs["shortfall"]) == (2.0, 4.0)


# --- tools -----------------------------------------------------------------------


async def call(server, name, **args):
    result = await server.call_tool(name, args)
    assert not result.is_error, result.content
    return result.structured_content


async def test_tool_check_recipe(server, conn):
    add(conn, "Æg", 4, "køl")
    res = await call(server, "check_recipe", ingredients=[{"name": "æg", "quantity": 6}, {"name": "salt"}])
    assert res["status"] == "ok"
    assert [i["missing"] for i in res["partial"]] == [2.0]


async def test_tool_consume_recipe_defaults_to_dry_run(server, conn):
    eggs = add(conn, "Æg", 6, "køl")
    res = await call(server, "consume_recipe", ingredients=[{"name": "æg", "quantity": 6}])
    assert (res["status"], res["dry_run"]) == ("ok", True)
    assert stock.stock_view(conn, eggs["id"])["quantity"] == 6.0
    await call(server, "consume_recipe", ingredients=[{"name": "æg", "quantity": 6}], dry_run=False)
    assert stock.stock_view(conn, eggs["id"])["status"] == "consumed"
