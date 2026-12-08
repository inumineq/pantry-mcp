import re
import sqlite3
from pathlib import Path

from pantry_mcp import __version__
from pantry_mcp.backup import create_backup, prune_backups


def test_backup_uses_sqlite_backup_api_and_keeps_generations(tmp_path):
    database = tmp_path / "pantry.db"
    with sqlite3.connect(database) as source:
        source.execute("CREATE TABLE items (name TEXT)")
        source.execute("INSERT INTO items VALUES ('Letmælk')")

    first = create_backup(database, tmp_path / "backups", "2026-12-08T00-00-00Z")
    assert first.stat().st_mode & 0o777 == 0o600
    second = create_backup(database, tmp_path / "backups", "2026-12-09T00-00-00Z")
    prune_backups(tmp_path / "backups", keep=1)

    with sqlite3.connect(second) as restored:
        assert restored.execute("SELECT name FROM items").fetchone() == ("Letmælk",)
    assert not first.exists()
    assert second.exists()


def test_compose_image_defaults_match_package_version():
    root = Path(__file__).resolve().parents[1]
    expected = f"${{PANTRY_VERSION:-{__version__}}}"
    for path in (root / "deploy/compose.yaml", root / "deploy/compose.tailscale.yaml"):
        image = re.search(r"ghcr\.io/inumineq/pantry-mcp:(\S+)", path.read_text()).group(1)
        assert image == expected
    env_version = re.search(r"^PANTRY_VERSION=(.+)$", (root / "deploy/.env.example").read_text(), re.M)
    assert env_version.group(1) == __version__
    docs = (root / "docs/self-hosting.md").read_text()
    assert "mkdir -p deploy/backups" in docs
    assert "-v \"${PANTRY_BACKUP_PATH:-./deploy/backups}:/backups:ro\"" in docs
