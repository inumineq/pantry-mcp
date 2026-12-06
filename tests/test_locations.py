from datetime import timedelta

import pytest

from pantry_mcp import clock
from pantry_mcp.domain import Ambiguous, PantryError
from pantry_mcp.services import locations, stock


def add(conn, name, location, **extra):
    return stock.add_stock(conn, [{"name": name, "quantity": 1, "location": location, **extra}],
                           source="mcp")["items"][0]


def names(conn):
    return [loc["name"] for loc in stock.list_locations(conn)]


async def call(server, **args):
    result = await server.call_tool("manage_locations", args)
    assert not result.is_error, result.content
    return result.structured_content


# --- standardzoner -------------------------------------------------------------


def test_default_zones_are_generic_one_per_kind(conn):
    zones = [(loc["name"], loc["kind"]) for loc in stock.list_locations(conn)]
    assert zones == [("Køleskab", "fridge"), ("Fryser", "freezer"), ("Skab", "pantry"), ("Lager", "storage")]


@pytest.mark.parametrize(("ref", "expected"), [("køl", "Køleskab"), ("frys", "Fryser"), ("skab", "Skab"),
                                               ("lag", "Lager"), ("køleskabet", "Køleskab"), ("fryseren", "Fryser")])
def test_resolve_location_prefixes_hit_the_default_zones(conn, ref, expected):
    assert stock.resolve_location(conn, ref)["name"] == expected


# --- add -----------------------------------------------------------------------


def test_add_puts_the_zone_last_and_kind_drives_shelf_life_and_labels(conn):
    res = locations.add_location(conn, "Fryser i garagen", "freezer")
    assert res["location"]["kind"] == "freezer"
    assert names(conn)[-1] == "Fryser i garagen"
    item = add(conn, "Rester", "skab", best_before="2027-06-01")
    moved = stock.move_stock(conn, item["id"], "Fryser i garagen")["items"][0]
    assert moved["best_before"] == (clock.today() + timedelta(days=90)).isoformat()
    assert add(conn, "Suppe", "fryser i garagen", label=True)["label_code"] == "F-001"


def test_a_second_zone_of_a_kind_makes_the_prefix_ambiguous_but_exact_names_work(conn):
    locations.add_location(conn, "Fryser i garagen", "freezer")
    with pytest.raises(Ambiguous):
        stock.resolve_location(conn, "frys")
    assert stock.resolve_location(conn, "fryser")["name"] == "Fryser"


@pytest.mark.parametrize(("name", "kind", "message"), [
    ("køleskab", "fridge", "findes allerede"),
    ("  ", "fridge", "skal have et navn"),
    ("42", "pantry", "kun være tal"),
    ("Garage", "garage", "Ukendt zonetype"),
])
def test_add_rejects_bad_input(conn, name, kind, message):
    with pytest.raises(PantryError, match=message):
        locations.add_location(conn, name, kind)
    assert len(names(conn)) == 4


def test_add_dry_run_writes_nothing(conn):
    res = locations.add_location(conn, "Vinkøleskab", "fridge", dry_run=True)
    assert res["dry_run"] and res["locations"][-1]["name"] == "Vinkøleskab"
    assert "Vinkøleskab" not in names(conn)


# --- rename --------------------------------------------------------------------


def test_rename_keeps_the_items(conn):
    item = add(conn, "Ris", "skab")
    res = locations.rename_location(conn, "skab", "Skab over komfur")
    assert res["location"]["name"] == "Skab over komfur"
    assert stock.stock_view(conn, item["id"])["location"] == "Skab over komfur"


def test_rename_to_another_zones_name_fails_but_changing_case_is_fine(conn):
    with pytest.raises(PantryError, match="findes allerede"):
        locations.rename_location(conn, "Skab", "FRYSER")
    assert locations.rename_location(conn, "Skab", "SKAB")["location"]["name"] == "SKAB"


# --- remove --------------------------------------------------------------------


def test_remove_an_empty_zone(conn):
    res = locations.remove_location(conn, "Lager")
    assert res["removed"] and res["location"]["name"] == "Lager"
    assert names(conn) == ["Køleskab", "Fryser", "Skab"]


def test_remove_refuses_a_zone_with_items_until_they_are_moved(conn):
    item = add(conn, "Saft", "lager")
    with pytest.raises(PantryError, match="Flyt dem"):
        locations.remove_location(conn, "Lager")
    stock.move_stock(conn, item["id"], "skab")
    stock.consume_stock(conn, item["id"], "all")
    assert locations.remove_location(conn, "Lager")["removed"]


def test_remove_refuses_a_zone_that_holds_history(conn):
    item = add(conn, "Saft", "lager")
    stock.consume_stock(conn, item["id"], "all")
    with pytest.raises(PantryError, match="historikken"):
        locations.remove_location(conn, "Lager")


def test_remove_keeps_at_least_one_zone(conn):
    for zone in ["Lager", "Skab", "Fryser"]:
        locations.remove_location(conn, zone)
    with pytest.raises(PantryError, match="mindst én zone"):
        locations.remove_location(conn, "Køleskab")


def test_remove_dry_run_writes_nothing(conn):
    assert locations.remove_location(conn, "Lager", dry_run=True)["dry_run"]
    assert "Lager" in names(conn)


# --- reorder -------------------------------------------------------------------


def test_reorder_puts_named_zones_first_and_keeps_the_rest_in_order(conn):
    res = locations.reorder_locations(conn, ["skab", "Lager"])
    assert [loc["name"] for loc in res["locations"]] == ["Skab", "Lager", "Køleskab", "Fryser"]
    assert names(conn) == ["Skab", "Lager", "Køleskab", "Fryser"]


def test_reorder_rejects_duplicates_and_unknown_zones(conn):
    with pytest.raises(PantryError, match="mere end én gang"):
        locations.reorder_locations(conn, ["skab", "Skab"])
    with pytest.raises(PantryError, match="Kender ikke zonen"):
        locations.reorder_locations(conn, ["garage"])


# --- tool ----------------------------------------------------------------------


async def test_tool_add_rename_reorder_remove(server):
    added = await call(server, action="add", name="Vinreol", kind="storage")
    assert (added["status"], added["location"]["kind"]) == ("ok", "storage")
    renamed = await call(server, action="rename", name="Vinreol", new_name="Vinskab")
    assert renamed["location"]["name"] == "Vinskab"
    ordered = await call(server, action="reorder", order=["Vinskab"])
    assert ordered["locations"][0]["name"] == "Vinskab"
    removed = await call(server, action="remove", name="Vinskab")
    assert [loc["name"] for loc in removed["locations"]] == ["Køleskab", "Fryser", "Skab", "Lager"]


async def test_tool_add_without_kind_is_an_error(server):
    res = await call(server, action="add", name="Garage")
    assert res["status"] == "error" and "kind" in res["message"]


async def test_tool_remove_with_items_is_an_error(server):
    await server.call_tool("add_stock", {"items": [{"name": "Ris", "quantity": 1, "location": "skab"}]})
    res = await call(server, action="remove", name="Skab")
    assert res["status"] == "error" and "move_stock" in res["message"]
