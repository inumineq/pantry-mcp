import logging
import os
import sqlite3
import time
from datetime import UTC
from pathlib import Path

from pantry_mcp.clock import now

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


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
    try:
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def prune_backups(directory: Path, keep: int) -> None:
    for temporary in directory.glob("pantry-*.db.tmp"):
        temporary.unlink()
    backups = sorted(directory.glob("pantry-*.db"), reverse=True)
    for backup in backups[keep:]:
        backup.unlink()


def main() -> None:
    database = Path(os.environ.get("PANTRY_DB", "/data/pantry.db"))
    directory = Path(os.environ.get("PANTRY_BACKUP_DIR", "/backups"))
    interval = int(os.environ.get("PANTRY_BACKUP_INTERVAL", "86400"))
    retention = int(os.environ.get("PANTRY_BACKUP_RETENTION", "7"))
    if interval < 1:
        raise ValueError("PANTRY_BACKUP_INTERVAL skal være mindst 1 sekund")
    if retention < 1:
        raise ValueError("PANTRY_BACKUP_RETENTION skal være mindst 1 generation")
    while True:
        timestamp = now().astimezone(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
        backup = create_backup(database, directory, timestamp)
        logger.info("Backup oprettet: %s", backup.name)
        prune_backups(directory, retention)
        logger.info("Backupgenerationer ryddet op; beholder %s", retention)
        time.sleep(interval)


if __name__ == "__main__":
    main()
