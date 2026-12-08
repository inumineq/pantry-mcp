import os
import sqlite3
import time
from datetime import UTC
from pathlib import Path

from pantry_mcp.clock import now


def create_backup(database: Path, directory: Path, timestamp: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"pantry-{timestamp}.db"
    temporary = destination.with_suffix(".db.tmp")
    source = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    target = sqlite3.connect(temporary)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    temporary.replace(destination)
    return destination


def prune_backups(directory: Path, keep: int) -> None:
    backups = sorted(directory.glob("pantry-*.db"), reverse=True)
    for backup in backups[keep:]:
        backup.unlink()


def main() -> None:
    database = Path(os.environ.get("PANTRY_DB", "/data/pantry.db"))
    directory = Path(os.environ.get("PANTRY_BACKUP_DIR", "/backups"))
    interval = int(os.environ.get("PANTRY_BACKUP_INTERVAL", "86400"))
    retention = int(os.environ.get("PANTRY_BACKUP_RETENTION", "7"))
    while True:
        timestamp = now().astimezone(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
        create_backup(database, directory, timestamp)
        prune_backups(directory, retention)
        time.sleep(interval)


if __name__ == "__main__":
    main()
