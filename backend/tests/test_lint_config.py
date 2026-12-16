"""Import sorting must not depend on which modules exist on disk when ruff runs.

Ruff decides whether an import is first-party by looking for the module under the `src`
directories, and caches its verdict per file content. In a test-first workflow a test imports a
module that is written afterwards, so a `--fix` run before the module exists files that import
under third-party, and the cached "clean" verdict outlives the module's creation. CI has no
cache and sees the real picture. Declaring the package first-party makes the answer the same in
both cases.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _ruff_settings() -> dict:
    return tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]


def test_the_package_is_declared_first_party() -> None:
    isort = _ruff_settings()["lint"]["isort"]
    assert "migrateiq" in isort["known-first-party"]


def test_imports_sort_the_same_whether_or_not_the_module_exists_yet(tmp_path: Path) -> None:
    """migrateiq.common exists in this project and migrateiq.common.settings does not."""
    ruff = _ruff_settings()
    isort = ruff["lint"].get("isort", {})
    first_party = ", ".join(f'"{name}"' for name in isort.get("known-first-party", []))
    (tmp_path / "pyproject.toml").write_text(
        "\n".join(
            [
                "[tool.ruff]",
                f"line-length = {ruff['line-length']}",
                'src = ["src"]',
                "[tool.ruff.lint]",
                'select = ["I"]',
                "[tool.ruff.lint.isort]",
                f"known-first-party = [{first_party}]",
            ]
        ),
        encoding="utf-8",
    )
    package = tmp_path / "src" / "migrateiq" / "common"
    package.mkdir(parents=True)
    (tmp_path / "src" / "migrateiq" / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (package / "aws.py").write_text("")  # exists; settings.py deliberately does not
    sorted_imports = (
        "import pytest\n"
        "\n"
        "from migrateiq.common import aws\n"
        "from migrateiq.common.settings import load_settings\n"
        "\n"
        "print(pytest, aws, load_settings)\n"
    )
    target = tmp_path / "check.py"
    target.write_text(sorted_imports, encoding="utf-8")

    result = subprocess.run(  # noqa: S603 - fixed arguments, no user input
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--config",
         str(tmp_path / "pyproject.toml"), str(target)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
