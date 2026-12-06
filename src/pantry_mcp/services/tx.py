"""Transaktioner på en autocommit-forbindelse (`isolation_level=None`)."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import count

_savepoints = count(1)


@contextmanager
def transaction(conn: sqlite3.Connection, *, dry_run: bool = False) -> Iterator[sqlite3.Connection]:
    """Kør en blok atomart: `BEGIN IMMEDIATE` … `COMMIT`, eller `ROLLBACK` ved fejl.

    Med `dry_run=True` rulles altid tilbage, også når blokken lykkes; læsninger inde i blokken ser
    ændringerne. Kaldes den inde i en igangværende transaktion, bruges et savepoint, så services
    kan kalde hinanden (fx en opskrift, der trækker flere varer fra i én transaktion).
    """
    if conn.in_transaction:
        name = f"sp_{next(_savepoints)}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
            raise
        if dry_run:
            conn.execute(f"ROLLBACK TO {name}")
        conn.execute(f"RELEASE {name}")
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("ROLLBACK" if dry_run else "COMMIT")
