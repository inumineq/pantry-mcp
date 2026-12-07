import json

import pytest

from pantry_mcp.domain import PantryError
from pantry_mcp.services import imports, stock

SOURCE = "butik:test"


def line(name, quantity=1, **extra):
    return {"name": name, "quantity": quantity, **extra}


def run(conn, lines, ref="ordre-1", **kw):
    return imports.import_items(conn, SOURCE, ref, lines, **kw)


def snapshot(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY id").fetchall()
            for t in ("stock_items", "stock_events", "products", "aliases", "imports")}


def add(conn, name, location, **extra):
    return stock.add_stock(conn, [{"name": name, "quantity": 1, "location": location, **extra}],
                           source="mcp")["items"][0]


ORDER = [
    line("Letmælk 1,5% øko.", 2, product_ref="1001", category="Mejeri"),
    line("Frosne ærter", 1, product_ref="1002", category="Frost"),
    line("Havregryn", 1, product_ref="1003", category="Kolonial"),
    line("Tandpasta", 1, product_ref="1004", skip=True),
]


# --- dry run -------------------------------------------------------------------


def test_dry_run_is_default_and_writes_nothing(conn):
    before = snapshot(conn)
    result = run(conn, ORDER)
    assert result["dry_run"] is True
    assert result["import_id"] is None
    assert snapshot(conn) == before
    statuses = [(r["name"], r["status"]) for r in result["lines"]]
    assert statuses == [("Letmælk 1,5% øko.", "new"), ("Frosne ærter", "new"), ("Havregryn", "new"),
                        ("Tandpasta", "skipped")]
    assert result["counts"] == {"matched": 0, "new": 3, "ambiguous": 0, "skipped": 1}


def test_dry_run_shows_items_as_they_would_be(conn):
    result = run(conn, ORDER)
    milk = result["lines"][0]
    assert milk["item"]["quantity"] == 2
    assert milk["item"]["unit"] == "pakke"
    assert milk["item"]["location"] == "Køleskab"
    assert "item" not in result["lines"][3]


# --- lokationsforslag ------------------------------------------------------------


def test_location_from_category_table(conn):
    locations = [r["location"] for r in run(conn, ORDER[:3])["lines"]]
    assert locations == ["Køleskab", "Fryser", "Skab"]


def test_location_without_category_is_first_pantry_zone(conn):
    assert run(conn, [line("Ukendt ting")])["lines"][0]["location"] == "Skab"


def test_location_follows_where_the_product_was_last(conn):
    add(conn, "Smør", "lager", category="Mejeri")
    assert run(conn, [line("Smør", category="Mejeri")])["lines"][0]["location"] == "Lager"


def test_location_overrides_by_line_number_ref_and_name(conn):
    result = run(conn, ORDER[:3], location_overrides={"1": "fryser", "1002": "lager", "havregryn": "køl"})
    assert [r["location"] for r in result["lines"]] == ["Fryser", "Lager", "Køleskab"]


# --- import ----------------------------------------------------------------------


def test_import_adds_stock_with_source_import_and_raw_json(conn):
    result = run(conn, ORDER, dry_run=False)
    assert result["import_id"] is not None
    assert result["counts"]["new"] == 3
    names = sorted(i["product"] for i in stock.list_stock(conn))
    assert names == ["Frosne ærter", "Havregryn", "Letmælk 1,5% øko."]
    sources = {r[0] for r in conn.execute("SELECT source FROM stock_events")}
    assert sources == {"import"}
    meta = json.loads(conn.execute("SELECT meta_json FROM stock_events LIMIT 1").fetchone()[0])
    assert meta == {"source_ref": "butik:test:ordre-1"}

    raw = json.loads(conn.execute("SELECT raw_json FROM imports").fetchone()[0])
    assert raw["external_ref"] == "ordre-1"
    assert [ln["name"] for ln in raw["lines"]] == [ln["name"] for ln in ORDER]
    assert raw["lines"][3]["skip"] is True
    assert raw["result"][3]["status"] == "skipped"


def test_skipped_lines_are_not_stocked_or_created(conn):
    run(conn, ORDER, dry_run=False)
    assert conn.execute("SELECT COUNT(*) FROM products WHERE name = 'Tandpasta'").fetchone()[0] == 0


def test_same_order_twice_is_rejected(conn):
    run(conn, ORDER, dry_run=False)
    with pytest.raises(PantryError, match="allerede importeret"):
        run(conn, ORDER, dry_run=False)
    with pytest.raises(PantryError, match="allerede importeret"):
        run(conn, ORDER)  # også ved dry_run
    assert conn.execute("SELECT COUNT(*) FROM stock_items").fetchone()[0] == 3


def test_same_ref_from_another_source_is_a_different_order(conn):
    run(conn, ORDER[:1], dry_run=False)
    imports.import_items(conn, "kvittering", "ordre-1", ORDER[:1], dry_run=False)
    assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 2


def test_second_import_matches_product_ref_directly_without_fts(conn):
    first = run(conn, ORDER[:1], dry_run=False)
    product_id = first["lines"][0]["product_id"]
    # To produkter mere, som navnet "Letmælk" rammer via FTS: navnet alene er nu tvetydigt.
    add(conn, "Letmælk 0,5%", "køl")
    add(conn, "Letmælk laktosefri", "køl")
    result = run(conn, [line("Letmælk", 1, product_ref="1001")], ref="ordre-2", dry_run=False)
    assert result["lines"][0]["status"] == "matched"
    assert result["lines"][0]["product_id"] == product_id
    assert conn.execute("SELECT COUNT(*) FROM products WHERE name LIKE 'Letmælk%'").fetchone()[0] == 3


def test_existing_product_matched_by_name_keeps_its_unit(conn):
    add(conn, "Æg", "køl", unit="stk")
    result = run(conn, [line("Æg", 10)])
    assert result["lines"][0]["status"] == "matched"
    assert result["lines"][0]["unit"] == "stk"


def test_all_lines_skipped_still_records_the_import(conn):
    result = run(conn, [line("Opvaskemiddel", skip=True)], dry_run=False)
    assert result["import_id"] is not None
    assert conn.execute("SELECT COUNT(*) FROM stock_items").fetchone()[0] == 0


def test_invalid_quantity_rolls_back_everything(conn):
    with pytest.raises(PantryError):
        run(conn, [line("Smør"), line("Ost", 0)], dry_run=False)
    assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM stock_items").fetchone()[0] == 0


# --- tvetydighed -------------------------------------------------------------------


@pytest.fixture
def two_milks(conn):
    a = add(conn, "Letmælk 1,5%", "køl")["product_id"]
    b = add(conn, "Letmælk laktosefri", "køl")["product_id"]
    return a, b


def test_dry_run_lists_candidates_for_ambiguous_line(conn, two_milks):
    result = run(conn, [line("Letmælk", product_ref="1001"), line("Smør")])
    ambiguous = result["lines"][0]
    assert ambiguous["status"] == "ambiguous"
    assert {c["product_id"] for c in ambiguous["candidates"]} == set(two_milks)
    assert "item" not in ambiguous
    assert result["lines"][1]["status"] == "new"


def test_ambiguous_line_without_choice_rejects_the_import(conn, two_milks):
    before = snapshot(conn)
    with pytest.raises(imports.NeedsResolution) as exc:
        run(conn, [line("Smør"), line("Letmælk", product_ref="1001")], dry_run=False)
    assert exc.value.lines[0]["line"] == 2
    assert len(exc.value.lines[0]["candidates"]) == 2
    assert snapshot(conn) == before


def test_product_id_resolves_ambiguity_and_is_remembered(conn, two_milks):
    chosen = two_milks[1]
    result = run(conn, [line("Letmælk", product_ref="1001", product_id=chosen)], dry_run=False)
    assert result["lines"][0]["status"] == "matched"
    assert result["lines"][0]["item"]["product_id"] == chosen
    # Næste ordre: samme vare uden product_id matcher direkte, både via ref og via navn.
    again = run(conn, [line("Letmælk", product_ref="1001"), line("Letmælk")], ref="ordre-2")
    assert [r["product_id"] for r in again["lines"]] == [chosen, chosen]


def test_unknown_product_id_is_an_error(conn):
    with pytest.raises(PantryError, match="intet produkt med id 999"):
        run(conn, [line("Letmælk", product_id=999)])


# --- tool --------------------------------------------------------------------------


async def call(server, name, **args):
    result = await server.call_tool(name, args)
    assert not result.is_error, result.content
    return result.structured_content


async def test_tool_flow_dry_run_then_confirm(server, conn):
    lines = [{"name": "Letmælk 1,5% øko.", "quantity": 1, "product_ref": "1001", "category": "Mejeri"},
             {"name": "Tandpasta", "quantity": 1, "skip": True}]
    preview = await call(server, "import_items", source=SOURCE, external_ref="ordre-1", lines=lines)
    assert preview["status"] == "ok" and preview["dry_run"] is True
    assert stock.list_stock(conn) == []

    done = await call(server, "import_items", source=SOURCE, external_ref="ordre-1", lines=lines, dry_run=False)
    assert done["status"] == "ok"
    assert [i["product"] for i in stock.list_stock(conn)] == ["Letmælk 1,5% øko."]

    again = await call(server, "import_items", source=SOURCE, external_ref="ordre-1", lines=lines, dry_run=False)
    assert again["status"] == "error" and "allerede importeret" in again["message"]


async def test_tool_rejects_unresolved_ambiguity(server, conn, two_milks):
    lines = [{"name": "Letmælk", "quantity": 1}]
    result = await call(server, "import_items", source=SOURCE, external_ref="ordre-1", lines=lines, dry_run=False)
    assert result["status"] == "ambiguous"
    assert result["unresolved"][0]["line"] == 1
    assert len(result["unresolved"][0]["candidates"]) == 2


async def test_shopping_tool_previews_then_adds_a_free_line_once(server):
    args = {"lines": ["2 æbler"]}
    preview = await call(server, "add_to_shopping_list", **args, dry_run=True)
    assert preview["added"][0]["text"] == "2 æbler"
    assert (await call(server, "get_shopping_suggestions"))["free_lines"] == []

    result = await call(server, "add_to_shopping_list", **args)
    assert result["added"][0]["added_by"] == "mcp"
    replay = await call(server, "add_to_shopping_list", **args)
    assert replay["added"] == []
    assert len((await call(server, "get_shopping_suggestions"))["free_lines"]) == 1
