"""scripts/package_lambda.py: hash-pinned input only, reproducible zip, no tests or bytecode."""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from migrateiq.core.regions import REGION_NAMES
from migrateiq.services import account_access, azure_access

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "package_lambda.py"
GOOD_HASH = "a" * 64


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("package_lambda", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pkg() -> ModuleType:
    return _load()


def _requirements(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "requirements.txt"
    path.write_text(body, encoding="utf-8")
    return path


def _fake_install(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    def install(requirements: Path, target: Path) -> None:
        (target / "dep").mkdir()
        (target / "dep" / "__init__.py").write_text("X = 1\n")
        (target / "dep" / "__pycache__").mkdir()
        (target / "dep" / "__pycache__" / "m.cpython-312.pyc").write_bytes(b"\0")
        (target / "dep-1.0.dist-info").mkdir()
        (target / "dep-1.0.dist-info" / "METADATA").write_text("Name: dep\n")
        (target / "bin").mkdir()
        (target / "bin" / "tool").write_text("#!/bin/sh\n")

    monkeypatch.setattr(module, "install_dependencies", install)


def _source(tmp_path: Path, snapshot: bool = True) -> Path:
    src = tmp_path / "src" / "migrateiq"
    (src / "core").mkdir(parents=True)
    (src / "__init__.py").write_text("")
    (src / "core" / "__init__.py").write_text("")
    (src / "core" / "rvtools_columns.json").write_text("{}")
    if snapshot:
        (src / "core" / "price_snapshots").mkdir()
        for region in ("us-east-1", "ap-south-1"):
            (src / "core" / "price_snapshots" / f"{region}.json").write_text(f'{{"r": "{region}"}}')
    (src / "tests").mkdir()
    (src / "tests" / "test_x.py").write_text("")
    (src / "core" / "test_y.py").write_text("")
    (src / "core" / "__pycache__").mkdir()
    (src / "core" / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"\0")
    return src


GOOD = f"dep==1.0 \\\n    --hash=sha256:{GOOD_HASH} \\\n    --hash=sha256:{'b' * 64}\n"


def test_the_real_runtime_requirements_pass_the_check(pkg: ModuleType) -> None:
    assert pkg.check_requirements(ROOT / "backend" / "requirements-runtime.txt") >= 6


@pytest.mark.parametrize(
    "body",
    [
        "dep==1.0\n",  # no hash
        "dep>=1.0 \\\n  --hash=sha256:" + GOOD_HASH + "\n",  # not exact
        "dep==1.0 \\\n  --hash=md5:abcd\n",  # wrong algorithm
        "dep==1.0 \\\n  --hash=sha256:" + GOOD_HASH + " \\\n  --index-url=http://x\n",
        "-e .\n",
        "-r other.txt\n",
        "--extra-index-url http://evil\ndep==1.0 --hash=sha256:" + GOOD_HASH + "\n",
        "dep @ https://example.com/dep.whl --hash=sha256:" + GOOD_HASH + "\n",
        "dep==1.0 ; python_version<'3.13' --hash=sha256:" + GOOD_HASH + "\n",
        "# only a comment\n",
    ],
)
def test_requirements_without_exact_pins_and_hashes_are_refused(
    pkg: ModuleType, tmp_path: Path, body: str
) -> None:
    with pytest.raises(pkg.PackagingError):
        pkg.check_requirements(_requirements(tmp_path, body))


def test_build_refuses_before_running_pip_when_hashes_are_missing(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_run(*_a: object, **_k: object) -> None:
        raise AssertionError("pip must not run for an unhashed requirements file")

    monkeypatch.setattr(pkg, "install_dependencies", must_not_run)
    with pytest.raises(pkg.PackagingError):
        pkg.build(_requirements(tmp_path, "dep==1.0\n"), _source(tmp_path), tmp_path / "o.zip")
    assert not (tmp_path / "o.zip").exists()


def test_pip_is_called_for_the_lambda_platform_with_hashes_required(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        assert kwargs.get("shell") is False
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(pkg.subprocess, "run", run)
    pkg.install_dependencies(_requirements(tmp_path, GOOD), tmp_path / "t")
    (command,) = seen
    for flag in ("--require-hashes", "--only-binary=:all:", "--no-deps", "--no-compile"):
        assert flag in command
    assert command[command.index("--platform") + 1] == "manylinux2014_aarch64"
    assert command[command.index("--python-version") + 1] == "3.12"
    assert command[command.index("--implementation") + 1] == "cp"
    assert "--target" in command


def test_a_failing_pip_stops_the_build(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pkg.subprocess, "run", lambda c, **k: subprocess.CompletedProcess(c, 1))
    with pytest.raises(pkg.PackagingError):
        pkg.install_dependencies(_requirements(tmp_path, GOOD), tmp_path / "t")


def test_zip_has_no_tests_bytecode_or_scripts_and_keeps_data_files(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(pkg, monkeypatch)
    out = tmp_path / "out" / "lambda.zip"
    digest = pkg.build(_requirements(tmp_path, GOOD), _source(tmp_path), out)
    names = zipfile.ZipFile(out).namelist()
    assert names == sorted(names)
    assert "migrateiq/core/price_snapshots/ap-south-1.json" in names
    assert "migrateiq/core/price_snapshots/us-east-1.json" in names
    assert "migrateiq/core/rvtools_columns.json" in names
    assert "dep/__init__.py" in names
    assert "dep-1.0.dist-info/METADATA" in names
    assert not [n for n in names if "tests" in n.split("/") or n.endswith((".pyc", ".pyo"))]
    assert not [n for n in names if n.split("/")[-1].startswith("test_")]
    assert not [n for n in names if n.startswith("bin/")]
    assert not [n for n in names if n.split("/")[0].lower().startswith("lxml")]
    assert digest == hashlib.sha256(out.read_bytes()).hexdigest()
    # The readers run the very scripts that customers can download, from the paths they expect.
    for module, script in (
        (account_access, "migrateiq_collect.py"),
        (azure_access, "migrateiq_collect_azure.py"),
    ):
        assert zipfile.ZipFile(out).read(script) == (ROOT / "collector" / script).read_bytes()
        path = Path(module.__file__)
        root = path.parents[2]
        assert path.relative_to(root).parent.as_posix() == "migrateiq/services"
        assert root / script == module.COLLECTOR
    assert azure_access.STARTER.is_file() and azure_access.STARTER.suffix in pkg.SOURCE_SUFFIXES


@pytest.mark.parametrize("entry", ["lxml/__init__.py", "lxml-6.1.3.dist-info/METADATA"])
def test_a_dependency_set_that_brings_lxml_is_refused(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """With lxml importable openpyxl stops parsing workbook XML through defusedxml, and the
    inventory parser then refuses every workbook. Fail the build, not every upload."""

    def install(requirements: Path, target: Path) -> None:
        path = target / entry
        path.parent.mkdir(parents=True)
        path.write_text("")

    monkeypatch.setattr(pkg, "install_dependencies", install)
    with pytest.raises(pkg.PackagingError, match="lxml"):
        pkg.build(_requirements(tmp_path, GOOD), _source(tmp_path), tmp_path / "lambda.zip")


def test_only_code_and_json_data_files_of_the_source_are_shipped(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(pkg, monkeypatch)
    src = _source(tmp_path)
    for stray in (".env", "notes.txt", "key.pem", "core/data.csv", "core/x.so", "README.md"):
        (src / stray).write_text("secret")
    (src / "py.typed").write_text("")
    out = tmp_path / "lambda.zip"
    pkg.build(_requirements(tmp_path, GOOD), src, out)
    mine = sorted(n for n in zipfile.ZipFile(out).namelist() if n.startswith("migrateiq/"))
    assert mine == [
        "migrateiq/__init__.py",
        "migrateiq/core/__init__.py",
        "migrateiq/core/price_snapshots/ap-south-1.json",
        "migrateiq/core/price_snapshots/us-east-1.json",
        "migrateiq/core/rvtools_columns.json",
        "migrateiq/py.typed",
    ]


def test_build_without_a_price_snapshot_still_succeeds(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(pkg, monkeypatch)
    out = tmp_path / "lambda.zip"
    pkg.build(_requirements(tmp_path, GOOD), _source(tmp_path, snapshot=False), out)
    assert not [n for n in zipfile.ZipFile(out).namelist() if "price_snapshots" in n]


def test_every_committed_regional_snapshot_is_packaged_unchanged(
    pkg: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _fake_install(pkg, monkeypatch)
    out = tmp_path / "lambda.zip"
    pkg.build(_requirements(tmp_path, GOOD), pkg.DEFAULT_SOURCE, out)
    committed = sorted((pkg.DEFAULT_SOURCE / "core" / "price_snapshots").glob("*.json"))
    assert len(committed) > 1
    with zipfile.ZipFile(out) as archive:
        packaged = [n for n in archive.namelist() if n.startswith(pkg.SNAPSHOT_PREFIX)]
        assert packaged == [f"{pkg.SNAPSHOT_PREFIX}{path.name}" for path in committed]
        for name, path in zip(packaged, committed, strict=True):
            assert archive.read(name) == path.read_bytes()
        services = {n for n in archive.namelist() if n.startswith("migrateiq/core/service_prices/")}
        assert {Path(name).stem for name in services} == REGION_NAMES.keys()
        # AWS allows 250 MB unzipped. The dependencies add about 5 MB.
        assert sum(one.file_size for one in archive.infolist()) < 100_000_000
    assert f"price snapshots included: {len(committed)}" in capsys.readouterr().err


def test_zip_is_reproducible_whatever_the_file_times(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(pkg, monkeypatch)
    req = _requirements(tmp_path, GOOD)
    src = _source(tmp_path)
    first = pkg.build(req, src, tmp_path / "a.zip")
    import os

    for path in src.rglob("*"):
        os.utime(path, (1_900_000_000, 1_900_000_000))
    second = pkg.build(req, src, tmp_path / "b.zip")
    assert first == second
    assert (tmp_path / "a.zip").read_bytes() == (tmp_path / "b.zip").read_bytes()
    for info in zipfile.ZipFile(tmp_path / "a.zip").infolist():
        assert info.date_time == (1980, 1, 1, 0, 0, 0)
        assert info.external_attr >> 16 == 0o644


def test_a_symlink_in_the_source_is_refused(
    pkg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(pkg, monkeypatch)
    src = _source(tmp_path)
    (src / "core" / "link.json").symlink_to("/etc/passwd")
    with pytest.raises(pkg.PackagingError):
        pkg.build(_requirements(tmp_path, GOOD), src, tmp_path / "o.zip")


def test_main_prints_only_the_digest_on_stdout(
    pkg: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _fake_install(pkg, monkeypatch)
    out = tmp_path / "lambda.zip"
    code = pkg.main(
        [
            "--output",
            str(out),
            "--requirements",
            str(_requirements(tmp_path, GOOD)),
            "--source",
            str(_source(tmp_path)),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip() == hashlib.sha256(out.read_bytes()).hexdigest()
    assert pkg.main(["--requirements", str(_requirements(tmp_path, "dep==1.0\n"))]) == 1
