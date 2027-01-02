#!/usr/bin/env python3
"""Build the Lambda runtime package: a deterministic zip for python3.12 on arm64.

    python3 scripts/package_lambda.py [--output dist/lambda.zip]

The zip holds the hash-pinned runtime dependencies from backend/requirements-runtime.txt at its root
and the backend/src/migrateiq package beside them (only .py, .json and .typed files, so
every core/price_snapshots/<region>.json is included), and the two scripts in COLLECTORS. No tests, no bytecode, no pip scripts.

Safety rules, all enforced here and covered by backend/tests/test_package_lambda.py:

* The requirements file is refused unless every line is `name==version` with at least one
  `--hash=sha256:` and nothing else (no options, URLs, editable or nested requirements).
* pip runs with --require-hashes --only-binary=:all: --no-deps, for the Lambda platform (not the
  build machine's), through an argument list: no shell, no eval.
* The zip is byte for byte reproducible: sorted entries, fixed timestamps and permissions.

stdout carries only the lowercase hex SHA-256 of the zip, so a workflow can capture it. Progress
goes to stderr. Nothing here reads credentials or the environment beyond what pip itself reads.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REQUIREMENTS = ROOT / "backend" / "requirements-runtime.txt"
DEFAULT_SOURCE = ROOT / "backend" / "src" / "migrateiq"
# The public collector scripts. services/account_access.py and azure_access.py run these same files
# for connected accounts.
COLLECTORS = (
    ROOT / "collector" / "migrateiq_collect.py",
    ROOT / "collector" / "migrateiq_collect_azure.py",
)
DEFAULT_OUTPUT = ROOT / "dist" / "lambda.zip"

PLATFORM = "manylinux2014_aarch64"
PYTHON_VERSION = "3.12"
IMPLEMENTATION = "cp"
ABI = "cp312"

# 1980-01-01 00:00:00, the earliest time a zip entry can hold.
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o644 << 16

_REQUIREMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9.!+_-]+$")
_HASH = re.compile(r"^--hash=sha256:[0-9a-f]{64}$")


class PackagingError(Exception):
    """A refusal or failure that should stop the build with a clear message."""


def check_requirements(path: Path) -> int:
    """Return the number of requirements, or raise if any is not exactly pinned and hashed."""
    if not path.is_file():
        raise PackagingError(f"requirements file not found: {path}")
    text = path.read_text(encoding="utf-8").replace("\\\r\n", " ").replace("\\\n", " ")
    count = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = line.split()
        requirement, options = tokens[0], tokens[1:]
        # An environment marker (`;`) would change what is installed: refuse it as well.
        if not _REQUIREMENT.match(requirement):
            raise PackagingError(f"requirement is not an exact name==version pin: {requirement}")
        hashes = [t for t in options if _HASH.match(t)]
        if not hashes:
            raise PackagingError(f"requirement has no --hash=sha256: entry: {requirement}")
        if len(hashes) != len(options):
            raise PackagingError(f"unexpected option on requirement: {requirement}")
        count += 1
    if count == 0:
        raise PackagingError(f"no requirements in {path}")
    return count


def install_dependencies(requirements: Path, target: Path) -> None:
    """Install the hash-pinned wheels for the Lambda platform into `target`."""
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--require-hashes",
        "--only-binary=:all:",
        "--no-deps",
        "--platform",
        PLATFORM,
        "--python-version",
        PYTHON_VERSION,
        "--implementation",
        IMPLEMENTATION,
        "--abi",
        ABI,
        "--target",
        str(target),
        "--no-compile",
        "--disable-pip-version-check",
        "--no-input",
        "--requirement",
        str(requirements),
    ]
    result = subprocess.run(command, check=False, shell=False, stdout=sys.stderr)  # noqa: S603
    if result.returncode != 0:
        raise PackagingError(f"pip install failed with exit code {result.returncode}")


def _excluded_dependency(relative: Path) -> bool:
    parts = relative.parts
    return "__pycache__" in parts or relative.suffix in {".pyc", ".pyo"} or parts[0] == "bin"


# Only these file types of the application package are shipped: code, data (such as
# core/price_snapshots/*.json) and the PEP 561 marker. Anything else in the source tree stays out.
SOURCE_SUFFIXES = {".py", ".json", ".typed"}
# One file per AWS Region; the build log says how many there are.
SNAPSHOT_PREFIX = "migrateiq/core/price_snapshots/"


def _excluded_source(relative: Path) -> bool:
    parts = relative.parts
    name = relative.name
    return (
        relative.suffix not in SOURCE_SUFFIXES
        or "__pycache__" in parts
        or "tests" in parts
        or name.startswith("test_")
        or name == "conftest.py"
    )


def _collect(root: Path, prefix: str, excluded) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise PackagingError(f"symbolic link in package input: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if excluded(relative):
            continue
        found[(Path(prefix) / relative).as_posix()] = path
    return found


def write_zip(entries: dict[str, Path], output: Path) -> None:
    """Write a reproducible zip: sorted names, fixed times and modes, one compression level."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".partial")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = FILE_MODE
            zf.writestr(info, entries[name].read_bytes(), compresslevel=9)
    temporary.replace(output)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(requirements: Path, source: Path, output: Path) -> str:
    """Build the package and return its SHA-256. Raises PackagingError on any refusal."""
    count = check_requirements(requirements)
    if not (source / "__init__.py").is_file():
        raise PackagingError(f"source package not found: {source}")
    print(f"requirements: {count} pinned and hashed", file=sys.stderr)

    work = Path(tempfile.mkdtemp(prefix="migrateiq-package-"))
    try:
        dependencies = work / "deps"
        dependencies.mkdir()
        install_dependencies(requirements, dependencies)
        entries = _collect(dependencies, "", _excluded_dependency)
        # With lxml importable openpyxl stops parsing workbook XML through defusedxml, and the
        # inventory parser then refuses every workbook (unsafe_configuration).
        lxml = sorted(name for name in entries if name.split("/")[0].lower().startswith("lxml"))
        if lxml:
            raise PackagingError(f"lxml must not be packaged: {lxml[0]}")
        own = _collect(source, "migrateiq", _excluded_source)
        own.update({script.name: script for script in COLLECTORS})
        clashes = sorted(set(entries) & set(own))
        if clashes:
            raise PackagingError(f"a dependency overlaps the application package: {clashes[0]}")
        entries.update(own)
        snapshots = sum(1 for name in entries if name.startswith(SNAPSHOT_PREFIX))
        print(f"price snapshots included: {snapshots}", file=sys.stderr)
        write_zip(entries, output)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"files: {len(entries)}", file=sys.stderr)
    return sha256_of(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--requirements", type=Path, default=DEFAULT_REQUIREMENTS)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    args = parser.parse_args(argv)
    try:
        digest = build(args.requirements, args.source, args.output)
    except PackagingError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
