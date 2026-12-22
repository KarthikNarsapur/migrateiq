"""Static checks on the end-to-end runbook (docs/runbooks/e2e-dev.md, T2-8).

- Every repository path the runbook names exists, except an explicit allowlist of paths that land
  with pending branches or that a person generates.
- The runbook holds no 12-digit number (an AWS account ID, alone or inside an ARN).
- The EICAR anti-malware test string is committed nowhere in the repository. Scanners flag it, and
  the runbook tells the operator to create it locally instead. The needles are assembled from
  fragments so that this file does not contain the string either.

Imports only the pure core modules, to compute the sample's figures.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from migrateiq.core.inventory import parse_csv
from migrateiq.core.price_snapshot import parse_snapshot
from migrateiq.core.sizing import size_servers
from migrateiq.core.tco import compute_tco

REPO = Path(__file__).resolve().parents[2]
RUNBOOK = REPO / "docs" / "runbooks" / "e2e-dev.md"

# Paths the runbook names that are not in the repository: none are pending now. Add a path here only
# while a branch that creates it is unmerged, and drop it again once it lands.
PENDING_PATHS: frozenset[str] = frozenset()

_TOP_LEVEL = ("backend", "infra", "docs", "frontend", "scripts", ".github", ".claude")
_PATH_IN_BACKTICKS = re.compile(
    r"`((?:" + "|".join(re.escape(t) for t in _TOP_LEVEL) + r")/[^`\s]*)`"
)
_TWELVE_DIGITS = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")

# Fragments of the EICAR test string, joined at run time.
_EICAR_NEEDLES = (
    ("EICAR-STANDARD-" + "ANTIVIRUS-TEST-FILE").encode(),
    ("X5O!P%@AP" + "[4\\PZX54(P^)7CC)7}").encode(),
)
_SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        ".terraform",
        "__pycache__",
        ".ruff_cache",
        ".pytest_cache",
        ".mypy_cache",
        "worktrees",  # .claude/worktrees: other checkouts of this repository
    }
)
_MAX_SCAN_BYTES = 20 * 1024 * 1024


def referenced_paths(text: str) -> set[str]:
    """Repository paths written in backticks. Placeholders and globs are not paths."""
    found = set()
    for match in _PATH_IN_BACKTICKS.finditer(text):
        path = match.group(1).rstrip(".,;:)")
        if any(char in path for char in "<>*{}"):
            continue
        found.add(path.rstrip("/"))
    return found


def contains_eicar(data: bytes) -> bool:
    return any(needle in data for needle in _EICAR_NEEDLES)


def repository_files(root: Path) -> list[Path]:
    files = []
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        files.extend(Path(directory) / name for name in filenames)
    return files


def test_runbook_exists() -> None:
    assert RUNBOOK.is_file()


def test_runbook_paths_exist() -> None:
    paths = referenced_paths(RUNBOOK.read_text(encoding="utf-8"))
    assert len(paths) > 10, "the path extraction found almost nothing; is the pattern broken?"
    missing = sorted(p for p in paths - PENDING_PATHS if not (REPO / p).exists())
    assert missing == [], f"runbook names paths that do not exist: {missing}"


def test_pending_allowlist_is_not_stale() -> None:
    """Once a pending path lands, drop it from the allowlist so the check covers it again."""
    paths = referenced_paths(RUNBOOK.read_text(encoding="utf-8"))
    unused = sorted(PENDING_PATHS - paths)
    landed = sorted(p for p in PENDING_PATHS if (REPO / p).exists())
    assert unused == [], f"allowlisted paths the runbook no longer names: {unused}"
    assert landed == [], f"allowlisted paths that now exist; remove them: {landed}"


def test_runbook_describes_the_live_system() -> None:
    """The facts the runbook states about hosting, sign-up and reports must not drift back."""
    text = RUNBOOK.read_text(encoding="utf-8")
    required = (
        "migrateiq-dev.pages.dev",
        "t-<sub>",
        "custom:tenant_id",
        "Sign up",
        "883.36",
        "82.33",
        "Not available",
        "same tab",
        "TF_VAR_alarm_email",
        "30 days",
        "tenant_isolation_violation",
        "result_expired",
        "formula-injection.csv",
        "migrateiq-dev-scan-threats",
    )
    missing = [item for item in required if item not in text]
    assert missing == [], f"runbook lost required facts: {missing}"
    # Admin-created users and the old hosting story are gone.
    for stale in ("Create user", "AdminCreateUser", "FORCE_CHANGE_PASSWORD", "temporary password"):
        assert stale not in text, f"stale admin-created-user text: {stale}"
    assert "CloudFront domain is fine" not in text


def test_samples_match_the_runbook_figures() -> None:
    samples = REPO / "docs" / "runbooks" / "samples"
    clean = (samples / "clean-inventory.csv").read_text("utf-8")
    assert len(clean.strip().splitlines()) == 9, "header plus eight servers"
    injection = (samples / "formula-injection.csv").read_text("utf-8")
    assert "=1+1" in injection


def test_runbook_has_no_twelve_digit_number() -> None:
    found = _TWELVE_DIGITS.findall(RUNBOOK.read_text(encoding="utf-8"))
    assert found == [], "the runbook contains a 12-digit number (account ID?)"


def test_no_eicar_string_in_repository() -> None:
    offenders = []
    for path in repository_files(REPO):
        try:
            if path.is_symlink() or path.stat().st_size > _MAX_SCAN_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if contains_eicar(data):
            offenders.append(str(path.relative_to(REPO)))
    assert offenders == [], f"EICAR test string committed in: {offenders}"


def test_checkers_detect_what_they_should() -> None:
    sample = "see `docs/a.md`, `infra/envs/<env>/x.tf`, `backend/src/*.py` and `scripts/b.py`."
    assert referenced_paths(sample) == {"docs/a.md", "scripts/b.py"}
    assert _TWELVE_DIGITS.findall("arn:aws:iam::" + "1" * 12 + ":role/x") == ["1" * 12]
    assert _TWELVE_DIGITS.findall("epoch 1" + "0" * 12) == []
    assert contains_eicar(b"prefix " + _EICAR_NEEDLES[0] + b" suffix")
    assert not contains_eicar(b"EICAR is mentioned by name only")


def test_runbook_figures_are_what_the_code_computes() -> None:
    """A sizing change or a new price snapshot moves them; the runbook must move in the same PR."""
    path = REPO / "backend" / "src" / "migrateiq" / "core" / "price_snapshots" / "ap-south-1.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    generated = datetime.fromisoformat(document["generated_at"])
    provider = parse_snapshot(document, now=generated + timedelta(days=1))
    sample = REPO / "docs" / "runbooks" / "samples" / "clean-inventory.csv"
    parsed = parse_csv(sample.read_bytes())
    tco = compute_tco("5000.00", size_servers(parsed.servers, provider))
    text = RUNBOOK.read_text(encoding="utf-8")
    assert f"| AWS monthly cost, On-Demand | `{tco.aws_on_demand_monthly}` USD |" in text
    assert f"| Saving, On-Demand | `{tco.saving_on_demand_pct}` % against" in text
