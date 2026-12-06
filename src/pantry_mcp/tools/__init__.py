"""MCP-værktøjer. Hvert modul ejes af én arbejdspakke og eksporterer `register(server, ctx)`.

Tools er tynde: de oversætter argumenter, kalder en funktion i `pantry_mcp.services`
og pakker svaret med `guarded`. Forretningslogik hører til i services.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from pantry_mcp.config import Settings
from pantry_mcp.domain import Ambiguous, PantryError, ambiguous, error


@dataclass
class Context:
    conn: sqlite3.Connection
    settings: Settings


def guarded(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Gør forventede fejl til strukturerede svar. Uventede fejl bobler op."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except Ambiguous as e:
            return ambiguous(e)
        except PantryError as e:
            return error(str(e))

    return wrapper
