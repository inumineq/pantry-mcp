import pytest

from pantry_mcp import cli
from pantry_mcp.config import Settings


@pytest.mark.parametrize("xdg", ["", "relativ/sti"])
def test_empty_or_relative_xdg_data_home_falls_back_to_home(monkeypatch, tmp_path, xdg):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", xdg)
    monkeypatch.delenv("PANTRY_DB", raising=False)
    assert Settings.from_env().db_path == tmp_path / ".local" / "share" / "pantry-mcp" / "pantry.db"


@pytest.mark.parametrize("port", ["abc", "0", "70000"])
def test_a_bad_port_is_refused_with_a_clear_message(monkeypatch, port):
    monkeypatch.setenv("PANTRY_PORT", port)
    with pytest.raises(ValueError, match=f"PANTRY_PORT skal være et portnummer mellem 1 og 65535, ikke '{port}'"):
        Settings.from_env()


def test_the_cli_stops_on_bad_settings_without_a_traceback(monkeypatch):
    monkeypatch.setenv("PANTRY_PORT", "abc")
    with pytest.raises(SystemExit) as stopped:
        cli.main(["serve"])
    assert str(stopped.value.code).startswith("pantry-mcp: PANTRY_PORT skal være et portnummer")
