"""scripts/check_plan_scope.py: a targeted plan may not touch anything outside its scope."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_plan_scope.py"
spec = importlib.util.spec_from_file_location("check_plan_scope", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

ALLOW = ["module.storage.aws_s3_bucket_policy.logs"]


def _plan(*changes: tuple[str, list[str]]) -> dict:
    return {"resource_changes": [{"address": a, "change": {"actions": x}} for a, x in changes]}


def _check(*changes: tuple[str, list[str]]) -> list[str]:
    return mod.violations(_plan(*changes), ["module.artifacts"], ALLOW)


def test_creates_inside_the_scope_pass() -> None:
    assert not _check(
        ("module.artifacts.aws_s3_bucket.artifacts", ["create"]),
        ("module.artifacts.aws_s3_bucket_policy.x[0]", ["update"]),
    )


def test_noop_and_reads_anywhere_pass() -> None:
    assert not _check(("module.auth.aws_x.y", ["no-op"]), ("module.data.data.aws_z.q", ["read"]))


def test_a_change_outside_the_scope_fails() -> None:
    assert _check(('module.storage.aws_s3_bucket.data["uploads"]', ["update"]))
    assert _check(("module.artifactsx.aws_s3_bucket.a", ["create"]))


def test_only_the_named_update_is_allowed_outside() -> None:
    assert not _check(("module.storage.aws_s3_bucket_policy.logs", ["update"]))
    assert _check(("module.storage.aws_s3_bucket_policy.logs", ["create"]))


def test_delete_or_replace_fails_everywhere() -> None:
    assert _check(("module.artifacts.aws_s3_bucket.artifacts", ["delete"]))
    assert _check(("module.artifacts.aws_kms_key.artifacts", ["delete", "create"]))
    assert _check(("module.storage.aws_s3_bucket_policy.logs", ["create", "delete"]))


def test_main_exit_codes(monkeypatch, capsys) -> None:  # noqa: ANN001
    import io
    import json

    monkeypatch.setattr(
        mod.sys, "stdin", io.StringIO(json.dumps(_plan(("module.api.aws_x.y", ["delete"]))))
    )
    assert mod.main(["--prefix", "module.artifacts"]) == 1
    monkeypatch.setattr(mod.sys, "stdin", io.StringIO("not json"))
    assert mod.main(["--prefix", "module.artifacts"]) == 2
    assert "module.api.aws_x.y" in capsys.readouterr().err
