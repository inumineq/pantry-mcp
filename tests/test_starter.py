import sqlite3
from itertools import permutations

import pytest

from pantry_mcp.domain import LocationKind, PantryError
from pantry_mcp.services import baseline, locations, matching, starter, stock
from pantry_mcp.services.starter import Focus

PACKAGE_UNITS = {"pakke", "pose", "dåse", "flaske", "glas", "stk"}

# --- fokus -------------------------------------------------------------------------------------


def test_without_a_choice_every_zone_kind_is_in_focus(conn):
    assert starter.get_focus(conn) is None
    assert set(starter.focus_zones(None)) == set(LocationKind)


@pytest.mark.parametrize("focus", list(Focus))
def test_focus_is_saved_for_the_household(conn, focus):
    assert starter.set_focus(conn, focus.value) is focus
    assert starter.get_focus(conn) is focus


def test_a_new_focus_replaces_the_old_one(conn):
    starter.set_focus(conn, "freezer")
    starter.set_focus(conn, "everything")
    assert starter.get_focus(conn) is Focus.EVERYTHING
    assert conn.execute("SELECT COUNT(*) FROM household_focus").fetchone()[0] == 1


def test_focus_zones_follow_the_choice():
    assert starter.focus_zones(Focus.FREEZER) == (LocationKind.FREEZER,)
    assert set(starter.focus_zones(Focus.STAPLES)) == {LocationKind.FREEZER, LocationKind.FRIDGE, LocationKind.PANTRY}
    assert set(starter.focus_zones(Focus.EVERYTHING)) == set(LocationKind)


def test_an_unknown_focus_is_refused_and_nothing_is_saved(conn):
    with pytest.raises(PantryError, match="Ukendt fokus"):
        starter.set_focus(conn, "kælderen")
    assert starter.get_focus(conn) is None


@pytest.mark.parametrize("sql", [
    "INSERT INTO household_focus (id, focus, chosen_at) VALUES (1, 'kælderen', 'x')",
    "INSERT INTO household_focus (id, focus, chosen_at) VALUES (2, 'freezer', 'x')",
])
def test_the_table_holds_one_known_focus(conn, sql):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql)


# --- startpakkens data -------------------------------------------------------------------------


def test_the_pack_has_30_to_40_staples_in_freezer_fridge_and_pantry():
    base = [i for i in starter.pack().items if i.variant is None]
    staples = [i for i in base if i.zone is not LocationKind.STORAGE]
    assert 30 <= len(staples) <= 40
    assert {i.zone for i in staples} == {LocationKind.FREEZER, LocationKind.FRIDGE, LocationKind.PANTRY}
    assert any(i.zone is LocationKind.STORAGE for i in base)


def test_every_variant_is_a_small_declared_addition():
    pack = starter.pack()
    assert {i.variant for i in pack.items} - {None} == set(pack.variants) == {"born", "vegetar"}
    for key in pack.variants:
        assert 3 <= sum(i.variant == key for i in pack.items) <= 6


def test_every_item_has_a_zone_kind_an_amount_and_a_package_unit():
    for item in starter.pack().items:
        assert isinstance(item.zone, LocationKind), item
        assert item.quantity > 0 and item.min_quantity > 0, item
        assert item.unit in PACKAGE_UNITS, item


def test_pack_names_are_unique_and_never_match_each_other():
    """Er alle ord i ét navn hele ord i et andet ("Ost" og "Revet ost"), bliver de samme produkt."""
    names = [i.name for i in starter.pack().items]
    assert len({n.casefold() for n in names}) == len(names)
    for a, b in permutations(names, 2):
        assert not set(matching.words(a)) <= set(matching.words(b)), (a, b)


# --- startpakken lægges på lager ---------------------------------------------------------------


def _counts(conn):
    tables = ("products", "aliases", "stock_items", "stock_events", "baseline")
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}


def _active(conn):
    return [tuple(r) for r in conn.execute(
        """SELECT p.name, l.kind, s.quantity, s.unit FROM stock_items s JOIN products p ON p.id = s.product_id
           JOIN locations l ON l.id = s.location_id WHERE s.status = 'active' ORDER BY p.name""")]


def _baselines(conn):
    return [tuple(r) for r in conn.execute(
        "SELECT p.name, b.min_quantity, b.unit FROM baseline b JOIN products p ON p.id = b.product_id ORDER BY p.name")]


def test_ticked_items_go_on_stock_in_their_zone_with_a_baseline(conn):
    result = starter.apply(conn, ["Frosne ærter", "Letmælk", "Hakkede tomater"], source="app")
    assert result["counts"] == {"added": 3, "on_stock": 0, "ambiguous": 0, "baseline_added": 3}
    assert _active(conn) == [("Frosne ærter", "freezer", 1.0, "pose"), ("Hakkede tomater", "pantry", 2.0, "dåse"),
                             ("Letmælk", "fridge", 2.0, "stk")]
    assert _baselines(conn) == [("Frosne ærter", 1.0, "pose"), ("Hakkede tomater", 2.0, "dåse"),
                                ("Letmælk", 1.0, "stk")]
    sources = conn.execute("SELECT type, source FROM stock_events").fetchall()
    assert [tuple(r) for r in sources] == [("added", "app")] * 3


def test_with_two_zones_of_a_kind_the_first_one_is_used(conn):
    locations.add_location(conn, "Kummefryser", "freezer")
    starter.apply(conn, ["Fiskefilet"], source="app")
    assert stock.list_stock(conn)[0]["location"] == "Fryser"
    freezer = [s for s in starter.offer(conn)["sections"] if s["kind"] == "freezer"]
    assert [s["zone"] for s in freezer] == ["Fryser"]


def test_repeating_the_whole_pack_adds_nothing(conn):
    names = [i.name for i in starter.pack().items]
    first = starter.apply(conn, names, source="app")
    assert first["counts"] == {"added": len(names), "on_stock": 0, "ambiguous": 0, "baseline_added": len(names)}
    after_first = _counts(conn)
    second = starter.apply(conn, names, source="app")
    assert second["counts"] == {"added": 0, "on_stock": len(names), "ambiguous": 0, "baseline_added": 0}
    assert _counts(conn) == after_first


def test_a_known_product_is_reused_with_its_own_unit(conn):
    stock.add_stock(conn, [{"name": "Letmælk 1,5% øko.", "quantity": 1, "unit": "pakke", "location": "Køleskab"}],
                    source="import")
    stock.consume_stock(conn, "Letmælk 1,5% øko.", "brugt", source="app")
    result = starter.apply(conn, ["Letmælk"], source="app")
    assert result["items"][0]["product"] == "Letmælk 1,5% øko."
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 1
    assert _active(conn) == [("Letmælk 1,5% øko.", "fridge", 2.0, "pakke")]
    assert _baselines(conn) == [("Letmælk 1,5% øko.", 1.0, "pakke")]


def test_stock_already_there_is_left_alone_but_gets_a_baseline(conn):
    stock.add_stock(conn, [{"name": "Smør", "quantity": 3, "unit": "pakke", "location": "Skab"}], source="app")
    events = _counts(conn)["stock_events"]
    result = starter.apply(conn, ["Smør"], source="app")
    assert (result["items"][0]["status"], result["items"][0]["baseline"]) == ("on_stock", "added")
    assert _active(conn) == [("Smør", "pantry", 3.0, "pakke")]
    assert _counts(conn)["stock_events"] == events
    assert _baselines(conn) == [("Smør", 1.0, "pakke")]


def test_an_existing_baseline_is_kept(conn):
    baseline.manage_baseline(conn, "add", name="Hakkede tomater", min_quantity=6, unit="dåse")
    result = starter.apply(conn, ["Hakkede tomater"], source="app")
    assert result["items"][0]["baseline"] == "exists"
    assert _baselines(conn) == [("Hakkede tomater", 6.0, "dåse")]


def test_an_ambiguous_name_is_skipped_with_candidates(conn):
    stock.add_stock(conn, [{"name": "Æg 10 stk", "quantity": 1, "location": "Køleskab"},
                           {"name": "Æg fritgående", "quantity": 1, "location": "Køleskab"}], source="app")
    before = _counts(conn)
    result = starter.apply(conn, ["Æg", "Smør"], source="app")
    egg = result["items"][0]
    assert egg["status"] == "ambiguous"
    assert {c["name"] for c in egg["candidates"]} == {"Æg 10 stk", "Æg fritgående"}
    assert result["counts"] == {"added": 1, "on_stock": 0, "ambiguous": 1, "baseline_added": 1}
    assert _counts(conn)["products"] == before["products"] + 1
    assert _baselines(conn) == [("Smør", 1.0, "pakke")]


@pytest.mark.parametrize("names", [["Letmælk", "Kaviar"], []])
def test_an_unknown_or_empty_choice_writes_nothing(conn, names):
    before = _counts(conn)
    with pytest.raises(PantryError):
        starter.apply(conn, names, source="app")
    assert _counts(conn) == before


def test_dry_run_writes_nothing(conn):
    before = _counts(conn)
    result = starter.apply(conn, ["Letmælk", "Æg"], source="app", dry_run=True)
    assert result["dry_run"] and result["counts"]["added"] == 2
    assert _counts(conn) == before


# --- det, startpakken tilbyder -----------------------------------------------------------------


def _offered(offer):
    return [i for group in (*offer["sections"], *offer["variants"]) for i in group["items"]]


def test_without_focus_every_zone_is_offered(conn):
    offer = starter.offer(conn)
    assert offer["focus"] is None
    assert [s["zone"] for s in offer["sections"]] == ["Køleskab", "Fryser", "Skab", "Lager"]
    assert [v["key"] for v in offer["variants"]] == ["born", "vegetar"]
    assert len(_offered(offer)) == len(starter.pack().items)


def test_a_freezer_focus_offers_only_the_freezer(conn):
    starter.set_focus(conn, "freezer")
    offer = starter.offer(conn)
    assert [s["kind"] for s in offer["sections"]] == ["freezer"]
    expected = {i.name for i in starter.pack().items if i.zone is LocationKind.FREEZER}
    assert {i["name"] for i in _offered(offer)} == expected
    assert {i["zone"] for i in _offered(offer)} == {"Fryser"}
    assert any(i.variant for i in starter.pack().items if i.name in expected)


def test_zone_kinds_the_household_removed_are_not_offered(conn):
    starter.set_focus(conn, "staples")
    locations.remove_location(conn, "Skab")
    offer = starter.offer(conn)
    assert [s["zone"] for s in offer["sections"]] == ["Køleskab", "Fryser"]
    pantry = {i.name for i in starter.pack().items if i.zone is LocationKind.PANTRY}
    assert not pantry & {i["name"] for i in _offered(offer)}


def test_the_offer_marks_what_is_on_stock_and_writes_nothing(conn):
    stock.add_stock(conn, [{"name": "Letmælk 1,5% øko.", "quantity": 1, "unit": "pakke", "location": "Køleskab"}],
                    source="import")
    before = _counts(conn)
    offered = {i["name"]: i for i in _offered(starter.offer(conn))}
    assert offered["Letmælk"]["on_stock"] and offered["Letmælk"]["unit"] == "pakke"
    assert [n for n, i in offered.items() if i["on_stock"]] == ["Letmælk"]
    assert _counts(conn) == before
