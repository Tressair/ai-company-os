"""Every module under app/ must at least compile. A syntax error in a module no test imports (app/cli.py
once had one) would otherwise reach main unnoticed and break commands such as `python -m app.cli brain-sync`."""
import py_compile
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"


@pytest.mark.parametrize("path", sorted(APP.rglob("*.py")), ids=lambda p: str(p.relative_to(APP)))
def test_module_compiles(path, tmp_path):
    py_compile.compile(str(path), cfile=str(tmp_path / "out.pyc"), doraise=True)
