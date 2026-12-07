import sqlite3

import pytest

from pantry_mcp.domain import LocationKind, PantryError
from pantry_mcp.services import starter
from pantry_mcp.services.starter import Focus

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
