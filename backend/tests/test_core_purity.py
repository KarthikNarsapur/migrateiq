"""core/ is pure business logic: no AWS, no network, no process execution, no unsafe evaluation."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1] / "src" / "migrateiq" / "core"

FORBIDDEN_MODULES = {
    "boto3",
    "botocore",
    "aws_lambda_powertools",
    "socket",
    "ssl",
    "urllib",
    "http",
    "requests",
    "httpx",
    "aiohttp",
    "ftplib",
    "smtplib",
    "subprocess",
    "multiprocessing",
    "ctypes",
    "pickle",
    "cPickle",
    "marshal",
    "shelve",
    "dill",
    "yaml",
    "xmlrpc",
    "telnetlib",
}
FORBIDDEN_BUILTIN_CALLS = {"eval", "exec", "compile", "__import__"}
FORBIDDEN_METHOD_CALLS = {"system", "popen", "spawn", "fork", "eval", "exec"}


def _sources() -> list[Path]:
    return sorted(CORE.rglob("*.py"))


def test_core_exists_and_has_modules() -> None:
    names = {p.name for p in _sources()}
    assert {
        "__init__.py",
        "inventory.py",
        "pricing.py",
        "sizing.py",
        "tco.py",
        "_xlsx_safety.py",
    } <= names


@pytest.mark.parametrize("path", _sources(), ids=lambda p: p.name)
def test_no_forbidden_imports(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    assert not imported & FORBIDDEN_MODULES, imported & FORBIDDEN_MODULES


@pytest.mark.parametrize("path", _sources(), ids=lambda p: p.name)
def test_no_unsafe_calls(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    builtins_called: set[str] = set()
    methods_called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                builtins_called.add(func.id)
            elif isinstance(func, ast.Attribute):
                methods_called.add(func.attr)
    assert not builtins_called & FORBIDDEN_BUILTIN_CALLS, builtins_called & FORBIDDEN_BUILTIN_CALLS
    assert not methods_called & FORBIDDEN_METHOD_CALLS, methods_called & FORBIDDEN_METHOD_CALLS


@pytest.mark.parametrize("path", _sources(), ids=lambda p: p.name)
def test_core_does_not_import_handlers_or_common(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "migrateiq.handlers" not in text
    assert "migrateiq.common" not in text


def test_the_package_data_file_is_declared() -> None:
    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert '"migrateiq.core"' in pyproject
    assert "*.json" in pyproject
    assert (CORE / "rvtools_columns.json").exists()
