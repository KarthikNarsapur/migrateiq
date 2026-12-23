"""scripts/validate_frontend_config.py: the runtime config has exactly the agreed keys and https."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "validate_frontend_config.py"
spec = importlib.util.spec_from_file_location("validate_frontend_config", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

GOOD = {
    "apiBaseUrl": "https://abc.execute-api.ap-south-1.amazonaws.com/dev",
    "cognitoDomain": "https://migrateiq-dev.auth.ap-south-1.amazoncognito.com",
    "clientId": "1abc2defGHI3jkl4mno5pqr6st",
    "userPoolId": "ap-south-1_AbC123xyz",
    "region": "ap-south-1",
    "redirectUri": "https://d123.cloudfront.net/callback",
    "logoutUri": "https://d123.cloudfront.net/",
    "uploadOrigin": "https://migrateiq-dev-uploads-x-ap-south-1.s3.ap-south-1.amazonaws.com",
    "reportsOrigin": "",
}


def test_a_complete_https_config_passes_and_empty_values_are_allowed() -> None:
    assert mod.errors(GOOD) == []
    assert mod.errors({**GOOD, "cognitoDomain": "login.example.com"}) == []
    assert mod.errors({k: "" for k in GOOD}) == []


@pytest.mark.parametrize("key", sorted(GOOD))
def test_a_gated_off_empty_value_passes_and_null_is_refused(key: str) -> None:
    assert mod.errors({**GOOD, key: ""}) == []
    assert mod.errors({**GOOD, key: None}) == [f"{key}: not a string"]


def test_the_reader_role_may_be_absent_but_never_empty_or_odd() -> None:
    good = "arn:aws:iam::111122223333:role/migrateiq-account-reader-dev"
    assert mod.errors({**GOOD, "accountReaderRoleArn": good}) == []
    odd = ["", good + "\n", good + "/x", good.replace("111122223333", "*"), good.upper()]
    odd += ["arn:aws:iam::111122223333:role/Admin", "arn:aws:iam::111122223333:root"]
    for value in odd:
        assert mod.errors({**GOOD, "accountReaderRoleArn": value}) == [
            "accountReaderRoleArn: not the ARN of an account reader role"
        ]


def test_the_dev_output_never_emits_null() -> None:
    outputs = (SCRIPT.parents[1] / "infra" / "envs" / "dev" / "outputs.tf").read_text("utf-8")
    start = outputs.index('output "frontend_build_env"')
    block = outputs[start : outputs.index("\n}\n", start)]
    value = block[block.index("value = merge({") :]
    assert "null" not in value
    assert "one(" not in value
    always, optional = value.split("length(module.api) == 0 ? {} : {")
    keys = [
        {line.split("=")[0].strip() for line in part.splitlines()[1:] if " = " in line}
        for part in (always, optional)
    ]
    assert keys == [mod.KEYS, mod.OPTIONAL_KEYS]


@pytest.mark.parametrize(
    "change",
    [
        {"apiBaseUrl": "http://x.example.com"},
        {"redirectUri": "javascript:alert(1)"},
        {"logoutUri": 'https://evil.com/" onload="'},
        {"uploadOrigin": "//x.example.com"},
        {"region": "ap_south_1"},
        {"clientId": "id with space"},
        {"userPoolId": "ap-south-1AbC"},
        {"userPoolId": "ap-south-1_ab-c"},
        {"userPoolId": "AP-SOUTH-1_abc"},
        {"userPoolId": "ap-south-1_abc/../x"},
        {"cognitoDomain": "http://x.example.com"},
        {"apiBaseUrl": 5},
        {"extra": "x"},
    ],
)
def test_bad_values_and_unknown_keys_are_refused(change: dict) -> None:
    assert mod.errors({**GOOD, **change})


def test_missing_keys_and_non_objects_are_refused() -> None:
    assert mod.errors({k: v for k, v in GOOD.items() if k != "region"})
    assert mod.errors({k: v for k, v in GOOD.items() if k != "userPoolId"})
    assert sorted(mod.KEYS) == sorted([*GOOD])
    assert mod.errors([])
    assert mod.errors("x")


def test_errors_never_contain_the_values(monkeypatch, capsys) -> None:  # noqa: ANN001
    bad = {**GOOD, "apiBaseUrl": "http://secret-value.example.com"}
    monkeypatch.setattr(mod.sys, "stdin", io.StringIO(json.dumps(bad)))
    assert mod.main() == 1
    assert "secret-value" not in capsys.readouterr().err


def test_main_prints_canonical_json(monkeypatch, capsys) -> None:  # noqa: ANN001
    monkeypatch.setattr(mod.sys, "stdin", io.StringIO(json.dumps(GOOD)))
    assert mod.main() == 0
    assert json.loads(capsys.readouterr().out) == GOOD
