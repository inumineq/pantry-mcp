import os
import subprocess
import sys

import pytest


def _start(tmp_path, **env) -> subprocess.CompletedProcess[str]:
    """Importér `clock` i en frisk proces, som når `pantry-mcp` starter."""
    clean = {k: v for k, v in os.environ.items() if k not in ("PANTRY_TZ", "TZ", "PYTHONTZPATH")}
    return subprocess.run([sys.executable, "-c", "from pantry_mcp import clock; print(clock.TZ.key)"],
                          env={**clean, **env}, capture_output=True, text=True, cwd=tmp_path)


def test_starts_without_a_system_time_zone_database(tmp_path):
    """Windows har ingen tidszonedatabase. En tom PYTHONTZPATH simulerer det på Linux og macOS."""
    (tmp_path / "tom").mkdir()
    result = _start(tmp_path, PYTHONTZPATH=str(tmp_path / "tom"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Europe/Copenhagen"


@pytest.mark.parametrize("env", [{"PANTRY_TZ": "Mars/Olympus"}, {"TZ": ":/etc/localtime"},
                                 {"PANTRY_TZ": "/etc/localtime"}])
def test_unknown_time_zone_falls_back_to_copenhagen_with_a_warning(tmp_path, env):
    result = _start(tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Europe/Copenhagen"
    assert next(iter(env.values())) in result.stderr


def test_valid_time_zone_is_used(tmp_path):
    result = _start(tmp_path, PANTRY_TZ="Europe/Oslo", TZ="Asia/Tokyo")
    assert result.stdout.strip() == "Europe/Oslo" and result.stderr == ""
