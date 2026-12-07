"""Pakken deklarerer selv det, den bruger, i stedet for at stole på, at `mcp` trækker det med."""

import ast
import re
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "pantry_mcp"
# Bruges uden import: FastAPI kræver python-multipart for at læse formularer (`Form()` i appen), og
# zoneinfo læser tzdata, når systemet ingen tidszonedatabase har (Windows).
RUNTIME_ONLY = {"python-multipart", "tzdata"}


def _name(requirement: str) -> str:
    return re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0].lower().replace("_", "-")


def _declared() -> set[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    return {_name(r) for r in project["dependencies"]}


def _imported_top_level() -> set[str]:
    names: set[str] = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            if isinstance(node, ast.Import):
                names |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names - set(sys.stdlib_module_names) - {"pantry_mcp"}


def test_every_third_party_import_is_a_direct_dependency():
    dists = packages_distributions()
    needed = {_name(d) for module in _imported_top_level() for d in dists.get(module, [module])}
    assert needed - _declared() == set()


def test_runtime_only_dependencies_are_declared():
    assert RUNTIME_ONLY <= _declared()
