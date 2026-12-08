import pytest

from pantry_mcp import cli
from pantry_mcp.domain import PantryError
from pantry_mcp.services import baseline, stock


def add(conn, name, quantity, location="køl", **extra):
    return stock.add_stock(conn, [{"name": name, "quantity": quantity, "location": location, **extra}],
                           source="mcp")["items"][0]


def manage(conn, action, **kw):
    return baseline.manage_baseline(conn, action, **kw)


def suggestions(conn):
    return {s["name"]: s for s in baseline.get_shopping_suggestions(conn)}


def reserve(conn, stock_item, quantity):
    """Planlæg en ret, der reserverer `quantity` af varen (som WP4 gør)."""
    conn.execute("INSERT INTO meal_plans (title, start_date, end_date, source, created_at)"
                 " VALUES ('Uge', '2026-12-07', '2026-12-13', 'chat', 'x')")
    conn.execute("INSERT INTO meals (meal_plan_id, date, name) VALUES (1, '2026-12-08', 'Grød')")
    conn.execute("INSERT INTO meal_ingredients (meal_id, product_id, name, planned_quantity, unit, stock_item_id)"
                 " VALUES (1, ?, 'x', ?, ?, ?)",
                 (stock_item["product_id"], quantity, stock_item["unit"], stock_item["id"]))


# --- manage_baseline ---------------------------------------------------------------


def test_add_product_baseline_creates_unknown_product(conn):
    view = manage(conn, "add", name="Havregryn", min_quantity=1, unit="pakke", category="Kolonial",
                  search_term="havregryn øko", preferred_store="butik")["baseline"][0]
    assert view["kind"] == "product" and view["name"] == "Havregryn"
    product = conn.execute("SELECT * FROM products WHERE id = ?", (view["product_id"],)).fetchone()
    assert (product["category"], product["default_unit"]) == ("Kolonial", "pakke")


def test_add_category_baseline(conn):
    view = manage(conn, "add", category="Pasta", min_quantity=3, unit="pakke")["baseline"][0]
    assert view == {**view, "kind": "category", "name": "Pasta", "product_id": None}


def test_add_twice_is_an_error(conn):
    manage(conn, "add", name="Letmælk", min_quantity=2, unit="l")
    with pytest.raises(PantryError, match="allerede en baseline"):
        manage(conn, "add", name="letmælk", min_quantity=3, unit="l")


def test_add_requires_quantity_and_unit(conn):
    with pytest.raises(PantryError, match="min_quantity og unit"):
        manage(conn, "add", name="Letmælk")


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_min_quantity_must_be_a_finite_number(conn, bad):
    with pytest.raises(PantryError, match="min_quantity"):
        manage(conn, "add", name="Letmælk", min_quantity=bad, unit="l")
    with pytest.raises(PantryError, match="Række 2: min_quantity"):
        baseline.import_baseline_csv(conn, f"name,min_quantity,unit\nRis,{bad},kg\n")
    assert baseline.list_baseline(conn) == []


def test_update_by_name_and_by_id(conn):
    b = manage(conn, "add", name="Letmælk", min_quantity=2, unit="l")["baseline"][0]
    assert manage(conn, "update", name="Letmælk", min_quantity=4)["baseline"][0]["min_quantity"] == 4
    updated = manage(conn, "update", baseline_id=b["id"], note="til kaffen")["baseline"][0]
    assert (updated["min_quantity"], updated["note"], updated["unit"]) == (4, "til kaffen", "l")


def test_remove_and_list(conn):
    manage(conn, "add", name="Letmælk", min_quantity=2, unit="l")
    manage(conn, "add", category="Pasta", min_quantity=3, unit="pakke")
    assert manage(conn, "remove", category="pasta")["removed"] is True
    assert [b["name"] for b in manage(conn, "list")["baseline"]] == ["Letmælk"]


def test_dry_run_writes_nothing(conn):
    manage(conn, "add", name="Letmælk", min_quantity=2, unit="l", dry_run=True)
    assert baseline.list_baseline(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0


def test_unknown_action_and_missing_baseline(conn):
    with pytest.raises(PantryError, match="Ukendt handling"):
        manage(conn, "delete")
    with pytest.raises(PantryError, match="ingen baseline"):
        manage(conn, "remove", category="Pasta")


# --- indkøbsforslag ------------------------------------------------------------------


def test_suggestion_is_baseline_minus_available(conn):
    add(conn, "Letmælk", 1, unit="l")
    manage(conn, "add", name="Letmælk", min_quantity=3, unit="l", search_term="letmælk øko", preferred_store="butik")
    s = suggestions(conn)["Letmælk"]
    assert (s["missing"], s["unit"], s["have"], s["uncertain"]) == (2, "l", 1, False)
    assert (s["search_term"], s["preferred_store"]) == ("letmælk øko", "butik")


def test_unconfirmed_stock_still_counts_and_is_exposed_for_review(conn):
    item = add(conn, "Letmælk", 1, unit="l")
    manage(conn, "add", name="Letmælk", min_quantity=3, unit="l")
    conn.execute("UPDATE stock_items SET last_confirmed_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                 (item["id"],))

    s = suggestions(conn)["Letmælk"]

    assert (s["have"], s["missing"]) == (1, 2)
    assert s["unconfirmed"][0] == {"stock_item_id": item["id"], "quantity": 1, "unit": "l",
                                   "location": "Køleskab", "location_id": 1}


def test_unconfirmed_stock_in_other_unit_is_not_exposed_as_counted(conn):
    add(conn, "Letmælk", 1, unit="stk")
    manage(conn, "add", name="Letmælk", min_quantity=2, unit="l")
    item_id = conn.execute("SELECT id FROM stock_items").fetchone()[0]
    conn.execute("UPDATE stock_items SET last_confirmed_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                 (item_id,))

    s = suggestions(conn)["Letmælk"]

    assert s["have"] == 0
    assert s["unconfirmed"] == []
    assert s["uncertain"] is True


def test_no_suggestion_when_baseline_is_met(conn):
    add(conn, "Letmælk", 3, unit="l")
    manage(conn, "add", name="Letmælk", min_quantity=2, unit="l")
    assert suggestions(conn) == {}


def test_search_term_defaults_to_name(conn):
    manage(conn, "add", name="Havregryn", min_quantity=1, unit="pakke")
    assert suggestions(conn)["Havregryn"]["search_term"] == "Havregryn"


def test_reserved_stock_does_not_count(conn):
    item = add(conn, "Havregryn", 2, location="skab", unit="pakke")
    manage(conn, "add", name="Havregryn", min_quantity=2, unit="pakke")
    assert suggestions(conn) == {}
    reserve(conn, item, 1.5)
    assert suggestions(conn)["Havregryn"]["missing"] == 1.5


def test_category_baseline_sums_all_products_in_category(conn):
    add(conn, "Spaghetti", 1, location="skab", unit="pakke", category="Pasta")
    add(conn, "Penne", 1, location="skab", unit="pakke", category="Pasta")
    add(conn, "Ris", 5, location="skab", unit="pakke", category="Ris")
    manage(conn, "add", category="Pasta", min_quantity=3, unit="pakke")
    s = suggestions(conn)["Pasta"]
    assert (s["have"], s["missing"]) == (2, 1)


def test_consumed_items_do_not_count(conn):
    add(conn, "Letmælk", 2, unit="l")
    stock.consume_stock(conn, "Letmælk", "all")
    manage(conn, "add", name="Letmælk", min_quantity=1, unit="l")
    assert suggestions(conn)["Letmælk"]["missing"] == 1


def test_other_units_are_not_compared_but_flagged_uncertain(conn):
    add(conn, "Letmælk", 2, unit="pakke")
    manage(conn, "add", name="Letmælk", min_quantity=1, unit="l")
    s = suggestions(conn)["Letmælk"]
    assert (s["have"], s["missing"], s["uncertain"]) == (0, 1, True)
    assert s["other_units"] == [{"quantity": 2, "unit": "pakke"}]


def test_unit_comparison_ignores_case_and_trailing_dot(conn):
    add(conn, "Æg", 10, unit="Stk.")
    manage(conn, "add", name="Æg", min_quantity=6, unit="stk")
    assert suggestions(conn) == {}


# --- CSV -------------------------------------------------------------------------------


CSV = """name,min_quantity,unit,category,preferred_store,search_term,note
Letmælk 1,5% øko.,2,l,Mejeri,butik,letmælk øko,
Havregryn,1,pakke,Kolonial,,,
,3,pakke,Pasta,,pasta,alle slags
"""

# Navnet indeholder komma, så det skal citeres i en kommasepareret fil.
CSV = CSV.replace("Letmælk 1,5% øko.,", '"Letmælk 1,5% øko.",', 1)


def test_csv_import_creates_product_and_category_lines(conn):
    result = baseline.import_baseline_csv(conn, CSV)
    assert (result["created"], result["updated"], result["unchanged"]) == (3, 0, 0)
    by_name = {b["name"]: b for b in result["baseline"]}
    assert by_name["Letmælk 1,5% øko."]["search_term"] == "letmælk øko"
    assert by_name["Pasta"]["kind"] == "category"
    assert by_name["Havregryn"]["kind"] == "product"


def test_csv_rerun_is_idempotent(conn):
    baseline.import_baseline_csv(conn, CSV)
    again = baseline.import_baseline_csv(conn, CSV)
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 0, 3)
    assert conn.execute("SELECT COUNT(*) FROM baseline").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 2


def test_csv_rerun_updates_changed_rows(conn):
    baseline.import_baseline_csv(conn, CSV)
    changed = CSV.replace("Havregryn,1,", "Havregryn,2,")
    result = baseline.import_baseline_csv(conn, changed)
    assert (result["created"], result["updated"], result["unchanged"]) == (0, 1, 2)
    assert {b["name"]: b["min_quantity"] for b in result["baseline"]}["Havregryn"] == 2


def test_csv_with_semicolons_and_decimal_comma(conn):
    text = "﻿name;min_quantity;unit;category;preferred_store;search_term;note\nRis;1,5;kg;Kolonial;;;\n"
    result = baseline.import_baseline_csv(conn, text)
    assert result["baseline"][0]["min_quantity"] == 1.5


def test_csv_errors(conn):
    with pytest.raises(PantryError, match="kolonnerne"):
        baseline.import_baseline_csv(conn, "navn,antal\nRis,1\n")
    with pytest.raises(PantryError, match="Række 2"):
        baseline.import_baseline_csv(conn, "name,min_quantity,unit\nRis,mange,kg\n")
    assert baseline.list_baseline(conn) == []


def test_cli_import_baseline(settings, tmp_path, capsys, monkeypatch):
    path = tmp_path / "baseline.csv"
    path.write_text(CSV, encoding="utf-8")
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls: settings))
    cli.main(["import-baseline", str(path)])
    cli.main(["import-baseline", str(path)])
    out = capsys.readouterr().out.splitlines()
    assert out == ["3 oprettet, 0 opdateret, 0 uændret.", "0 oprettet, 0 opdateret, 3 uændret."]


# --- tools -----------------------------------------------------------------------------


async def call(server, tool, **args):
    result = await server.call_tool(tool, args)
    assert not result.is_error, result.content
    return result.structured_content


async def test_tools_manage_baseline_and_suggestions(server, conn):
    item = add(conn, "Letmælk", 1, unit="l")
    added = await call(server, "manage_baseline", action="add", name="Letmælk", min_quantity=2, unit="l")
    assert added["status"] == "ok"
    conn.execute("UPDATE stock_items SET last_confirmed_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                 (item["id"],))
    result = await call(server, "get_shopping_suggestions")
    assert [(s["name"], s["missing"]) for s in result["suggestions"]] == [("Letmælk", 1)]
    assert result["suggestions"][0]["unconfirmed"][0]["stock_item_id"] == item["id"]

    dup = await call(server, "manage_baseline", action="add", name="Letmælk", min_quantity=2, unit="l")
    assert dup["status"] == "error"
