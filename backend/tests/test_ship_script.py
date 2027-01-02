"""scripts/ship.sh never merges a change of a protected path by itself.

Runs the real script in a scratch repository. The remote is a local folder and `gh` is replaced.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SHIP = Path(__file__).resolve().parents[2] / "scripts" / "ship.sh"
WORKFLOW = "name: ci\n" + "".join(f"# line {n}\n" for n in range(20))
# Answers like a pull request whose only check passed, and writes down every call.
GH = """#!/bin/bash
echo "$*" >> "$GH_LOG"
case "$*" in
  *"--json url"*) echo https://example.invalid/pull/1 ;;
  *"--jq length"*) echo 1 ;;
esac
"""


def _ship(tmp_path: Path, old: str | None, new: str) -> tuple[int, str]:
    """Exit code and gh calls after a branch that adds `new`, or moves `old` to it."""
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GH_LOG": str(tmp_path / "gh.log"),
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        **{f"GIT_{who}_NAME": "test" for who in ("AUTHOR", "COMMITTER")},
        **{f"GIT_{who}_EMAIL": "test@example.invalid" for who in ("AUTHOR", "COMMITTER")},
    }
    (tmp_path / "gh").write_text(GH)
    (tmp_path / "gh").chmod(0o755)
    work = tmp_path / "work"

    def run(*command: str) -> None:
        subprocess.run(command, cwd=work, env=env, check=True, capture_output=True)  # noqa: S603

    def write(name: str) -> None:
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(WORKFLOW)

    work.mkdir()
    run("git", "init", "-q", "--bare", str(tmp_path / "origin.git"))
    run("git", "init", "-q", "-b", "main")
    run("git", "remote", "add", "origin", str(tmp_path / "origin.git"))
    write(old or "README.md")
    run("git", "add", "-A")
    run("git", "commit", "-qm", "first")
    run("git", "push", "-q", "origin", "main")
    run("git", "switch", "-qc", "change")
    if old:
        (work / new).parent.mkdir(parents=True, exist_ok=True)
        run("git", "mv", old, new)
    else:
        write(new)
    run("git", "add", "-A")
    run("git", "commit", "-qm", "change")
    result = subprocess.run(  # noqa: S603 - fixed arguments, no user input
        ["/bin/bash", str(SHIP)], cwd=work, env=env, capture_output=True, text=True
    )
    return result.returncode, (tmp_path / "gh.log").read_text()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (None, ".github/workflows/ci.yml"),
        (".github/workflows/ci.yml", "docs/ci.yml"),
        ("docs/ci.yml", ".github/workflows/ci.yml"),
        ("CLAUDE.md", "docs/guide.md"),
        (None, ".github/workflows/prüfung.yml"),
        (None, '.github/workflows/a"b.yml'),
        (None, ".github/workflows/a\nb.yml"),
        (None, "infra/bootstrap/größe.tf"),
    ],
)
def test_a_protected_path_is_never_merged(tmp_path: Path, old: str | None, new: str) -> None:
    code, calls = _ship(tmp_path, old, new)
    assert code == 3
    assert "pr merge" not in calls


def test_another_path_is_merged_when_the_checks_pass(tmp_path: Path) -> None:
    code, calls = _ship(tmp_path, None, "docs/größe.md")
    assert code == 0
    assert calls.count("pr merge") == 1
