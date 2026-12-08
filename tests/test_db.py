import sqlite3

import pytest

from pantry_mcp import db
from pantry_mcp.db import connect, migrate


def test_migrations_create_schema_and_seed(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ["locations", "products", "stock_items", "stock_events", "baseline", "imports", "aliases",
              "meal_plans", "meals", "meal_ingredients", "consumption_assumptions"]:
        assert t in tables
    names = [r["name"] for r in conn.execute("SELECT name FROM locations ORDER BY sort_order")]
    assert names == ["Køleskab", "Fryser", "Skab", "Lager"]


def test_migrate_is_idempotent(conn):
    version = migrate(conn)
    assert version >= 1
    assert migrate(conn) == version
    assert conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0] == 4


def test_migrate_tolerates_another_process_migrating_first(tmp_path, monkeypatch):
    path = tmp_path / "pantry.db"
    first, second = connect(path), connect(path)
    real = db._migrations

    def other_process_migrates_meanwhile():
        monkeypatch.setattr(db, "_migrations", real)
        migrate(second)
        return real()

    monkeypatch.setattr(db, "_migrations", other_process_migrates_meanwhile)
    latest = max(version for version, _ in real())
    assert migrate(first) == migrate(second) == latest
    assert first.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == len(real())


def test_stock_events_are_append_only(conn):
    conn.execute("INSERT INTO products (name, created_at) VALUES ('Mælk', 'x')")
    conn.execute("INSERT INTO stock_items (product_id, location_id, quantity, unit, added_at, last_confirmed_at)"
                 " VALUES (1, 1, 1, 'stk', 'x', 'x')")
    conn.execute("INSERT INTO stock_events (stock_item_id, type, delta, source, created_at)"
                 " VALUES (1, 'added', 1, 'mcp', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE stock_events SET delta = 2")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM stock_events")


def test_fts_indexes_products_and_name_aliases(conn):
    conn.execute("INSERT INTO products (name, created_at) VALUES ('Kokosmælk 17-19% øko.', 'x')")
    conn.execute("INSERT INTO aliases (product_id, kind, value) VALUES (1, 'name', 'kokos')")
    hits = conn.execute("SELECT product_id FROM product_search WHERE product_search MATCH 'kokos*'").fetchall()
    assert {h[0] for h in hits} == {1}


async def test_server_builds(server):
    names = {t.name for t in await server.list_tools()}
    assert names == {"list_locations", "list_stock", "search_stock", "get_expiring", "set_best_before", "add_stock",
                     "consume_stock", "adjust_stock", "move_stock", "discard_stock", "manage_locations",
                     "import_items", "manage_baseline", "get_shopping_suggestions", "add_to_shopping_list",
                     "check_recipe", "consume_recipe", "register_meal_plan", "get_pending_confirmations",
                     "confirm_consumption", "mark_meal"}
