from datetime import datetime

import pytest

from pantry_mcp import clock
from pantry_mcp.config import Settings
from pantry_mcp.db import open_db
from pantry_mcp.server import build_server
from pantry_mcp.tools import Context

FROZEN = datetime(2026, 12, 7, 12, 0, tzinfo=clock.TZ)


@pytest.fixture
def frozen_now(monkeypatch):
    """Fryser clock.now(). Returnerer en funktion, der flytter tiden: set_now(datetime)."""
    state = {"now": FROZEN}
    monkeypatch.setattr(clock, "now", lambda: state["now"])

    def set_now(dt: datetime) -> None:
        state["now"] = dt

    return set_now


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=tmp_path / "pantry.db", token="test-token", off_lookup=False,
                    host="127.0.0.1", port=0)


@pytest.fixture
def conn(settings, frozen_now):
    c = open_db(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def server(settings, conn):
    """MCP-serveren med alle tools registreret. Kald tools med `await server.call_tool(name, args)`."""
    srv, _ = build_server(settings, Context(conn=conn, settings=settings))
    return srv
