import sqlite3

from pantry_mcp.backup import create_backup, prune_backups


def test_backup_uses_sqlite_backup_api_and_keeps_generations(tmp_path):
    database = tmp_path / "pantry.db"
    with sqlite3.connect(database) as source:
        source.execute("CREATE TABLE items (name TEXT)")
        source.execute("INSERT INTO items VALUES ('Letmælk')")

    first = create_backup(database, tmp_path / "backups", "2026-12-08T00-00-00Z")
    second = create_backup(database, tmp_path / "backups", "2026-12-09T00-00-00Z")
    prune_backups(tmp_path / "backups", keep=1)

    with sqlite3.connect(second) as restored:
        assert restored.execute("SELECT name FROM items").fetchone() == ("Letmælk",)
    assert not first.exists()
    assert second.exists()
