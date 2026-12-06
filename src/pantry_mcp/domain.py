"""Fælles domænetyper og svarformat. Alle arbejdspakker bruger disse; tilføj, men omdøb ikke."""

from enum import StrEnum
from typing import Any


class LocationKind(StrEnum):
    FRIDGE = "fridge"
    FREEZER = "freezer"
    PANTRY = "pantry"
    STORAGE = "storage"


class StockStatus(StrEnum):
    ACTIVE = "active"
    CONSUMED = "consumed"
    DISCARDED = "discarded"


class EventType(StrEnum):
    ADDED = "added"
    CONSUMED = "consumed"
    MOVED = "moved"
    ADJUSTED = "adjusted"
    DISCARDED = "discarded"


class Source(StrEnum):
    MCP = "mcp"
    DASHBOARD = "dashboard"
    IMPORT = "import"
    SCAN = "scan"
    ASSUMPTION = "assumption"


# Dage før en vare vises som "ubekræftet", pr. zonetype.
CONFIRM_WINDOW_DAYS: dict[LocationKind, int] = {
    LocationKind.FRIDGE: 14,
    LocationKind.FREEZER: 90,
    LocationKind.PANTRY: 60,
    LocationKind.STORAGE: 60,
}

# Grove mængder til consume_stock. Tal accepteres også.
COARSE_AMOUNTS = {"all": 1.0, "half": 0.5, "tomt": 1.0, "halvt": 0.5, "brugt": 1.0}

AUTO_CONFIRM_DAYS = 7  # ubesvarede antagelser bekræftes automatisk efter så mange dage
MAX_QUESTIONS = 3       # maks. bekræftelsesspørgsmål ad gangen


class PantryError(Exception):
    """Forventet fejl, der vises for brugeren (ukendt zone, negativ mængde osv.)."""


class Ambiguous(Exception):
    """Et navn matchede flere produkter. Tool-laget svarer med kandidaterne i stedet for at gætte."""

    def __init__(self, query: str, candidates: list[dict[str, Any]]):
        super().__init__(query)
        self.query = query
        self.candidates = candidates


def ok(**payload: Any) -> dict[str, Any]:
    return {"status": "ok", **payload}


def ambiguous(err: Ambiguous) -> dict[str, Any]:
    return {"status": "ambiguous", "query": err.query, "candidates": err.candidates}


def error(message: str) -> dict[str, Any]:
    return {"status": "error", "message": message}
