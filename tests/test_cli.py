import pytest

from pantry_mcp import __version__
from pantry_mcp.cli import main


def test_version_flag_prints_the_package_version(capsys):
    with pytest.raises(SystemExit) as exit_:
        main(["--version"])
    assert exit_.value.code == 0
    assert capsys.readouterr().out.strip() == f"pantry-mcp {__version__}"
