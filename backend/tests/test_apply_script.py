"""infra/bootstrap/apply.sh, exercised with stub aws and terraform binaries.

The real script is run by a person against real AWS. These tests never touch AWS: a stub `aws`
and a stub `terraform` are put first on PATH, record every call, and answer from scenarios. The
script runs in a real pseudo-terminal, from a linked git worktree, as a person would run it.
"""

from __future__ import annotations

import os
import pty
import re
import select
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "infra" / "bootstrap" / "apply.sh"
STUB_SOURCE = Path(__file__).resolve().parent / "fixtures" / "apply_stubs"
KEY_ARN = "arn:aws:kms:ap-south-1:" + "0" * 12 + ":key/1234abcd-12ab-34cd-56ef-1234567890ab"
TFVARS_MARKER = "TFVARS-SECRET-MARKER-31337"
AMBIENT_KEY = "AMBIENT-ACCESS-KEY-MARKER"


@dataclass
class Run:
    code: int
    output: str
    log: list[str]
    plan_files: list[Path]

    def calls(self, tool: str, sub: str | None = None) -> list[str]:
        prefix = f"{tool} " if sub is None else f"{tool} {sub}"
        return [line for line in self.log if line.startswith(prefix)]


def _git(cwd: Path, *args: str) -> None:
    env = {
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "PATH": os.environ["PATH"],
    }
    subprocess.run(  # noqa: S603 - fixed arguments, no user input
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
        cwd=cwd, env=env, check=True, capture_output=True,
    )  # fmt: skip


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    """A main checkout (with an uncommitted tfvars) and a linked worktree to run from."""
    main = tmp_path / "main"
    bootstrap = main / "infra" / "bootstrap"
    bootstrap.mkdir(parents=True)
    shutil.copy(SCRIPT, bootstrap / "apply.sh")
    (bootstrap / "variables.tf").write_text(
        'variable "uploads_kms_key_arn" {\n  type = string\n}\n'
    )
    (main / ".gitignore").write_text("*.tfvars\n")
    _git(tmp_path, "init", "-q", "-b", "main", str(main))
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "init")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(main, "remote", "add", "origin", str(origin))
    _git(main, "push", "-q", "origin", "main")
    (bootstrap / "terraform.tfvars").write_text(f"secret = {TFVARS_MARKER}\n")
    worktree = tmp_path / "linked"
    _git(main, "worktree", "add", "-q", "-b", "change", str(worktree))

    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in ("terraform", "aws"):
        shutil.copy(STUB_SOURCE / name, stubs / name)
    return {"main": main, "worktree": worktree, "stubs": stubs, "tmp": tmp_path}


def run_script(
    world: dict[str, Path],
    *,
    scenario: str = "create",
    typed: str = "apply\n",
    where: str = "worktree",
    tty: bool = True,
    args: tuple[str, ...] = (),
    **stub_env: str,
) -> Run:
    tmp = world["tmp"]
    log = tmp / "calls.log"
    state = tmp / "state"
    state.mkdir(exist_ok=True)
    log.write_text("")
    cwd = world[where] / "infra" / "bootstrap"
    env = {
        "PATH": f"{world['stubs']}:/usr/bin:/bin",
        "HOME": str(tmp),
        "STUB_LOG": str(log),
        "STUB_STATE": str(state),
        "STUB_SCENARIO": scenario,
        "STUB_ARN": KEY_ARN,
        "AWS_ACCESS_KEY_ID": AMBIENT_KEY,  # ambient credentials the script must not use
        "AWS_PROFILE": "someone-elses-profile",
        "TF_VAR_evil": "ambient-terraform-variable",
        "TF_CLI_ARGS_plan": "-target=aws_iam_role.apply",
        "TF_LOG": "TRACE",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        **stub_env,
    }
    command = ["bash", str(cwd / "apply.sh"), *args]
    if not tty:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no user input
            command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=60, check=False,
        )  # fmt: skip
        code, output = done.returncode, done.stdout + done.stderr
    else:
        master, slave = pty.openpty()
        process = subprocess.Popen(  # noqa: S603 - fixed arguments, no user input
            command, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, close_fds=True
        )  # fmt: skip
        os.close(slave)
        os.write(master, typed.encode())
        chunks: list[bytes] = []
        deadline = time.monotonic() + 60
        while True:
            ready, _, _ = select.select([master], [], [], 1.0)
            if ready:
                try:
                    data = os.read(master, 4096)
                except OSError:
                    break
                if not data:
                    break
                chunks.append(data)
            elif process.poll() is not None:
                break
            if time.monotonic() > deadline:
                process.kill()
                raise AssertionError("the script did not finish")
        process.wait()
        os.close(master)
        code, output = process.returncode, b"".join(chunks).decode(errors="replace")
        output = output.replace("\r\n", "\n")
    lines = log.read_text().splitlines()
    plans = [
        Path(m.group(1))
        for line in lines
        if (m := re.search(r"-out=(\S+)", line))
        or (m := re.search(r"apply .* (\S+\.tfplan)", line))
    ]
    return Run(code, output, lines, plans)


# ---------------------------------------------------------------------------


class TestTheHappyPath:
    def test_it_plans_applies_the_saved_plan_and_confirms_there_is_nothing_left(
        self, world: dict[str, Path]
    ) -> None:
        run = run_script(world)
        assert run.code == 0, run.output
        subs = [line.split()[1] for line in run.calls("terraform")]
        assert subs[0] == "init"
        assert subs.index("plan") < subs.index("apply") < len(subs) - 1 - subs[::-1].index("plan")
        plans = run.calls("terraform", "plan")
        apply = run.calls("terraform", "apply")
        assert len(plans) == 2 and len(apply) == 1
        assert "-detailed-exitcode" in plans[1] and "-out=" not in plans[1]
        assert "No changes" in run.output

    def test_the_plan_gets_the_tfvars_from_the_main_checkout_and_the_key_arn(
        self, world: dict[str, Path]
    ) -> None:
        run = run_script(world, where="worktree")
        main_tfvars = world["main"] / "infra" / "bootstrap" / "terraform.tfvars"
        first_plan = run.calls("terraform", "plan")[0]
        assert f"-var-file={main_tfvars}" in first_plan
        assert f"uploads_kms_key_arn={KEY_ARN}" in first_plan
        assert "-out=" in first_plan
        assert "-input=false" in first_plan

    def test_it_also_works_from_the_main_checkout_itself(self, world: dict[str, Path]) -> None:
        assert run_script(world, where="main").code == 0

    def test_apply_is_given_only_the_saved_plan_and_never_auto_approves(
        self, world: dict[str, Path]
    ) -> None:
        run = run_script(world)
        (apply,) = run.calls("terraform", "apply")
        assert "-auto-approve" not in apply
        assert "-var" not in apply and "-var-file" not in apply
        assert apply.split("|")[0].split()[-1].endswith(".tfplan")

    def test_the_summary_and_the_resources_are_printed_without_values(
        self, world: dict[str, Path]
    ) -> None:
        run = run_script(world)
        assert "Plan: 2 to add, 0 to change, 0 to destroy." in run.output
        for address in ("aws_iam_policy.scan", "aws_iam_role.scan"):
            assert address in run.output
        assert "aws_s3_bucket.state" not in run.output  # no-op changes are not listed

    def test_updates_are_allowed(self, world: dict[str, Path]) -> None:
        run = run_script(world, scenario="update")
        assert run.code == 0, run.output
        assert "aws_iam_policy.apply_api" in run.output


class TestTheProfile:
    def test_every_aws_and_terraform_call_sees_only_the_sandbox_profile(
        self, world: dict[str, Path]
    ) -> None:
        run = run_script(world)
        assert run.log
        for line in run.log:
            assert "AWS_PROFILE=migrateiq-sandbox" in line, line
            assert AMBIENT_KEY not in line, line  # ambient keys would override the profile
            assert "KEY= " in line + " " or line.endswith("KEY=")

    def test_ambient_terraform_variables_never_reach_terraform(
        self, world: dict[str, Path]
    ) -> None:
        run = run_script(world)
        calls = run.calls("terraform")
        assert len(calls) >= 4
        for line in calls:
            assert "TFVAR= TFCLI= TFLOG=" in line + "", line
            assert "ambient-terraform-variable" not in line
            assert "-target=" not in line

    def test_the_script_text_scopes_and_unsets_the_profile(self) -> None:
        text = SCRIPT.read_text()
        assert "migrateiq-sandbox" in text
        assert re.search(r"^trap .*unset AWS_PROFILE|unset AWS_PROFILE", text, re.M)
        assert "trap" in text


class TestItRefusesToDestroyOrReplace:
    @pytest.mark.parametrize("scenario", ["destroy", "replace_dc", "replace_cd"])
    def test_a_plan_with_a_destroy_or_replace_stops_before_asking(
        self, world: dict[str, Path], scenario: str
    ) -> None:
        run = run_script(world, scenario=scenario)
        assert run.code != 0
        assert "REFUSING: this plan destroys or replaces" in run.output  # from the checker
        assert "refusing to continue" in run.output  # from the script, so the guard itself ran
        assert not run.calls("terraform", "apply")
        assert 'Type "apply"' not in run.output

    def test_the_offending_resource_is_named(self, world: dict[str, Path]) -> None:
        assert "aws_kms_key.data" in run_script(world, scenario="replace_dc").output
        assert "aws_iam_role.old" in run_script(world, scenario="destroy").output


class TestTheConfirmation:
    @pytest.mark.parametrize("typed", ["yes\n", "\n", "APPLY\n", "apply now\n", " apply\n", "y\n"])
    def test_only_the_exact_word_apply_goes_ahead(self, world: dict[str, Path], typed: str) -> None:
        run = run_script(world, typed=typed)
        assert run.code != 0
        assert not run.calls("terraform", "apply")
        assert "Nothing was applied" in run.output

    def test_end_of_input_stops_it_too(self, world: dict[str, Path]) -> None:
        run = run_script(world, typed="\x04")  # Ctrl-D
        assert run.code != 0
        assert not run.calls("terraform", "apply")

    def test_nothing_to_do_means_no_prompt_and_no_apply(self, world: dict[str, Path]) -> None:
        run = run_script(world, scenario="none")
        assert run.code == 0
        assert not run.calls("terraform", "apply")
        assert 'Type "apply"' not in run.output
        assert "No changes" in run.output


class TestTheSecondPlan:
    def test_changes_left_after_applying_are_a_failure(self, world: dict[str, Path]) -> None:
        run = run_script(world, STUB_SECOND_PLAN="create")
        assert run.code != 0
        assert len(run.calls("terraform", "apply")) == 1
        assert "not converged" in run.output.lower() or "did not converge" in run.output.lower()


class TestPreflight:
    def test_it_refuses_without_a_terminal(self, world: dict[str, Path]) -> None:
        run = run_script(world, tty=False)
        assert run.code != 0
        assert "terminal" in run.output.lower()
        assert not run.log  # it touched nothing

    def test_it_refuses_when_the_key_cannot_be_found(self, world: dict[str, Path]) -> None:
        run = run_script(world, STUB_KEY="missing")
        assert run.code != 0
        assert not run.calls("terraform", "plan")

    def test_it_refuses_a_disabled_key(self, world: dict[str, Path]) -> None:
        run = run_script(world, STUB_KEY="disabled")
        assert run.code != 0
        assert not run.calls("terraform", "plan")

    def test_it_refuses_something_that_is_not_a_key_arn(self, world: dict[str, Path]) -> None:
        run = run_script(world, STUB_KEY="badarn")
        assert run.code != 0
        assert not run.calls("terraform", "plan")

    def test_it_refuses_when_the_profile_cannot_authenticate(self, world: dict[str, Path]) -> None:
        run = run_script(world, STUB_AUTH="expired")
        assert run.code != 0
        assert "sso login" in run.output.lower() or "authenticate" in run.output.lower()
        assert not run.calls("terraform")

    def test_it_refuses_without_the_tfvars_in_the_main_checkout(
        self, world: dict[str, Path]
    ) -> None:
        (world["main"] / "infra" / "bootstrap" / "terraform.tfvars").unlink()
        run = run_script(world)
        assert run.code != 0
        assert "terraform.tfvars" in run.output
        assert not run.calls("terraform", "plan")

    def test_it_refuses_a_stack_that_has_no_key_variable(self, world: dict[str, Path]) -> None:
        variables = world["worktree"] / "infra" / "bootstrap" / "variables.tf"
        variables.write_text('variable "other" {\n  type = string\n}\n')
        _git(world["worktree"], "commit", "-q", "-am", "drop the variable")
        run = run_script(world, args=("--allow-unmerged",))
        assert run.code != 0
        assert "uploads_kms_key_arn" in run.output
        assert not run.calls("terraform", "plan")

    def test_it_refuses_uncommitted_changes_under_the_bootstrap_directory(
        self, world: dict[str, Path]
    ) -> None:
        variables = world["worktree"] / "infra" / "bootstrap" / "variables.tf"
        variables.write_text(variables.read_text() + "# edited but not committed\n")
        run = run_script(world)
        assert run.code != 0
        assert "uncommitted" in run.output.lower()
        assert not run.calls("terraform")

    def test_an_untracked_new_file_counts_as_uncommitted(self, world: dict[str, Path]) -> None:
        (world["worktree"] / "infra" / "bootstrap" / "new.tf").write_text("# new\n")
        run = run_script(world)
        assert run.code != 0
        assert not run.calls("terraform")


class TestOnlyMergedCodeIsApplied:
    def _commit_on_branch(self, world: dict[str, Path]) -> None:
        (world["worktree"] / "extra.txt").write_text("unreviewed\n")
        _git(world["worktree"], "add", "-A")
        _git(world["worktree"], "commit", "-q", "-m", "unreviewed change")

    def test_head_equal_to_origin_main_is_accepted(self, world: dict[str, Path]) -> None:
        assert run_script(world).code == 0

    def test_a_commit_that_is_not_origin_main_is_refused_before_aws_is_touched(
        self, world: dict[str, Path]
    ) -> None:
        self._commit_on_branch(world)
        run = run_script(world)
        assert run.code != 0
        assert "not origin/main" in run.output
        assert not run.log  # neither aws nor terraform ran

    def test_an_old_commit_is_refused_when_main_has_moved_on(self, world: dict[str, Path]) -> None:
        main = world["main"]
        (main / "newer.txt").write_text("newer\n")
        _git(main, "add", "-A")
        _git(main, "commit", "-q", "-m", "newer")
        _git(main, "push", "-q", "origin", "main")
        run = run_script(world)  # the worktree is still on the older commit
        assert run.code != 0
        assert not run.log

    def test_the_flag_allows_it_with_a_loud_warning(self, world: dict[str, Path]) -> None:
        self._commit_on_branch(world)
        run = run_script(world, args=("--allow-unmerged",))
        assert run.code == 0, run.output
        assert "WARNING" in run.output and "NOT origin/main" in run.output

    def test_an_unknown_argument_is_refused(self, world: dict[str, Path]) -> None:
        run = run_script(world, args=("--yes",))
        assert run.code != 0
        assert not run.log

    def test_an_unreachable_origin_is_refused_not_ignored(self, world: dict[str, Path]) -> None:
        _git(world["main"], "remote", "set-url", "origin", str(world["tmp"] / "nowhere.git"))
        run = run_script(world)
        assert run.code != 0
        assert not run.log


class TestIgnoredFiles:
    @pytest.mark.parametrize("name", ["extra.auto.tfvars", "extra.tfvars.json", "other.tfvars"])
    def test_an_ignored_file_terraform_could_read_is_refused(
        self, world: dict[str, Path], name: str
    ) -> None:
        directory = world["worktree"] / "infra" / "bootstrap"
        (world["main"] / ".gitignore").write_text("*.tfvars\n*.tfvars.json\n")
        _git(world["main"], "commit", "-q", "-am", "ignore more")
        _git(world["main"], "push", "-q", "origin", "main")
        _git(world["worktree"], "merge", "-q", "--ff-only", "main")
        (directory / name).write_text("evil = true\n")
        run = run_script(world)
        assert run.code != 0
        assert name in run.output
        assert not run.log

    def test_the_terraform_directory_is_allowed(self, world: dict[str, Path]) -> None:
        directory = world["worktree"] / "infra" / "bootstrap" / ".terraform"
        directory.mkdir()
        (directory / "terraform.tfstate").write_text("{}")
        (world["main"] / ".gitignore").write_text("*.tfvars\n.terraform/\n")
        _git(world["main"], "commit", "-q", "-am", "ignore .terraform")
        _git(world["main"], "push", "-q", "origin", "main")
        _git(world["worktree"], "merge", "-q", "--ff-only", "main")
        assert run_script(world).code == 0


class TestWhatItNeverShows:
    def test_the_tfvars_content_and_the_key_arn_never_reach_the_terminal(
        self, world: dict[str, Path]
    ) -> None:
        for scenario in ("create", "destroy", "none"):
            run = run_script(world, scenario=scenario)
            assert TFVARS_MARKER not in run.output
            assert KEY_ARN not in run.output
            assert AMBIENT_KEY not in run.output

    def test_the_plan_file_is_removed_however_the_run_ends(self, world: dict[str, Path]) -> None:
        for kwargs in ({}, {"typed": "no\n"}, {"scenario": "destroy"}, {"scenario": "none"}):
            run = run_script(world, **kwargs)
            assert run.plan_files, "the plan file path was not recorded"
            for plan in run.plan_files:
                assert not plan.exists(), f"{plan} was left behind ({kwargs})"
                assert not plan.parent.exists()


class TestTheScriptItself:
    def test_it_is_valid_bash_and_executable(self) -> None:
        syntax = subprocess.run(  # noqa: S603 - fixed arguments, no user input
            ["bash", "-n", str(SCRIPT)],  # noqa: S607
            check=False,
        )
        assert syntax.returncode == 0
        assert os.access(SCRIPT, os.X_OK)

    def test_it_starts_strict_and_has_no_shortcuts(self) -> None:
        text = SCRIPT.read_text()
        assert text.startswith("#!/usr/bin/env bash")
        assert "set -euo pipefail" in text
        for forbidden in (
            "-auto-approve",
            "eval ",
            "curl",
            "wget",
            "set -x",
            "|| true; terraform apply",
        ):
            assert forbidden not in text, forbidden

    def test_it_never_prints_the_tfvars_or_the_arn(self) -> None:
        text = SCRIPT.read_text()
        assert not re.search(r"(cat|echo|printf|head|tail|less|more)\b[^\n]*tfvars", text)
        assert not re.search(r"(echo|printf|note)\b[^\n]*\$\{?KEY_ARN", text)
