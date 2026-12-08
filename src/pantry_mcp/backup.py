import logging
import os
import sqlite3
import time
from datetime import UTC
from pathlib import Path

from pantry_mcp.clock import now

logger = logging.getLogger(__name__)


def create_backup(database: Path, directory: Path, timestamp: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"pantry-{timestamp}.db"
    temporary = destination.with_suffix(".db.tmp")
    prior_umask = os.umask(0o077)
    try:
        source = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        target = sqlite3.connect(temporary)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
        os.umask(prior_umask)
    return destination


def prune_backups(directory: Path, keep: int) -> None:
    for temporary in directory.glob("pantry-*.db.tmp"):
        temporary.unlink()
    backups = sorted(directory.glob("pantry-*.db"), reverse=True)
    for backup in backups[keep:]:
        backup.unlink()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    database = Path(os.environ.get("PANTRY_DB", "/data/pantry.db"))
    directory = Path(os.environ.get("PANTRY_BACKUP_DIR", "/backups"))
    interval = int(os.environ.get("PANTRY_BACKUP_INTERVAL", "86400"))
    retention = int(os.environ.get("PANTRY_BACKUP_RETENTION", "7"))
    if interval < 1:
        raise ValueError("PANTRY_BACKUP_INTERVAL skal være mindst 1 sekund")
    if retention < 1:
        raise ValueError("PANTRY_BACKUP_RETENTION skal være mindst 1 generation")
    while True:
        try:
            newest = max(directory.glob("pantry-20*.db"), key=lambda path: path.stat().st_mtime, default=None)
            elapsed = time.time() - newest.stat().st_mtime if newest else interval
            if elapsed < interval:
                time.sleep(interval - elapsed)
            timestamp = now().astimezone(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
            backup = create_backup(database, directory, timestamp)
            logger.info("Backup oprettet: %s", backup.name)
            prune_backups(directory, retention)
            logger.info("Backupgenerationer ryddet op; beholder %s", retention)
            time.sleep(interval)
        except sqlite3.Error:
            logger.exception("Backup kunne ikke oprettes; prøver igen om %s sekunder", interval)
            time.sleep(interval)


if __name__ == "__main__":
    main()
