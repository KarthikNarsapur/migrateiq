"""Static guards on self sign-up (infra/modules/auth, wired in infra/envs/dev).

No terraform binary is needed: the .tf files are scanned as text. They pin CLAUDE.md rules 1, 2
and 3: self sign-up never exists without the tenant trigger, the client can write only `email`,
and the trigger's role carries the boundary and has no wildcard action.
"""

from __future__ import annotations

import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[2] / "infra"
AUTH = INFRA / "modules" / "auth"
DEV = INFRA / "envs" / "dev"


def _code(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#")) + "\n"


def _auth() -> str:
    return "\n".join(_code(p) for p in sorted(AUTH.glob("*.tf")))


def _block(code: str, header: str) -> str:
    start = code.index(header)
    depth, i = 0, code.index("{", start)
    for j in range(i, len(code)):
        depth += {"{": 1, "}": -1}.get(code[j], 0)
        if depth == 0:
            return code[start : j + 1]
    raise AssertionError(header)


def test_self_signup_is_off_by_default_in_the_module() -> None:
    block = _block(_auth(), 'variable "enable_self_signup"')
    assert re.search(r"default\s*=\s*false", block)


def test_admin_only_follows_the_switch() -> None:
    code = _auth()
    assert "allow_admin_create_user_only = !var.enable_self_signup" in code


def test_the_trigger_is_attached_exactly_when_self_signup_is_enabled() -> None:
    pool = _block(_auth(), 'resource "aws_cognito_user_pool" "this"')
    dynamic = _block(pool, 'dynamic "lambda_config"')
    assert "for_each = var.enable_self_signup ? [1] : []" in dynamic
    assert "pre_token_generation_config" in dynamic
    assert 'lambda_version = "V2_0"' in dynamic
    assert "aws_lambda_function.pre_token[0].arn" in dynamic


def test_self_signup_cannot_plan_without_the_trigger_inputs() -> None:
    pool = _block(_auth(), 'resource "aws_cognito_user_pool" "this"')
    assert "precondition" in pool
    assert "!var.enable_self_signup || local.trigger_configured" in pool
    config = re.search(r"trigger_configured\s*=\s*(.+)", _auth())
    assert config
    for name in ("lambda_artifact_bucket", "lambda_artifact_key", "permissions_boundary_arn"):
        assert f'var.{name} != ""' in config.group(1)
    function = _block(_auth(), 'resource "aws_lambda_function" "pre_token"')
    assert "local.trigger_configured" in function


def test_the_web_client_can_write_only_email() -> None:
    client = _block(_auth(), 'resource "aws_cognito_user_pool_client" "web"')
    writes = re.search(r"write_attributes\s*=\s*\[(.*?)\]", client, re.DOTALL)
    assert writes
    assert re.findall(r'"([^"]+)"', writes.group(1)) == ["email"]


def test_the_tenant_attribute_schema_is_unchanged() -> None:
    schema = _block(_auth(), "schema {")
    assert 'name                     = "tenant_id"' in schema
    assert "mutable                  = false" in schema
    assert 'min_length = "1"' in schema and 'max_length = "64"' in schema
    assert _auth().count("schema {") == 1


def test_mfa_and_user_existence_protection_stay_on() -> None:
    code = _auth()
    assert 'mfa_configuration = "ON"' in code
    assert 'advanced_security_mode = "ENFORCED"' in code
    assert 'prevent_user_existence_errors = "ENABLED"' in code
    assert 'auto_verified_attributes = ["email"]' in code


def test_the_trigger_role_carries_the_boundary() -> None:
    role = _block(_auth(), 'resource "aws_iam_role" "pre_token"')
    assert "permissions_boundary = var.permissions_boundary_arn" in role


def test_the_trigger_policy_has_no_wildcard_action_and_only_logging() -> None:
    policy = _block(_auth(), 'data "aws_iam_policy_document" "pre_token"')
    actions = re.findall(r"actions\s*=\s*\[(.*?)\]", policy, re.DOTALL)
    flat = [a for group in actions for a in re.findall(r'"([^"]+)"', group)]
    assert sorted(flat) == [
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "xray:PutTelemetryRecords",
        "xray:PutTraceSegments",
    ]
    # The only "*" resource is the X-Ray write API, which has no resource-level permissions.
    assert policy.count('resources = ["*"] # AWS X-Ray write APIs have no resource-level') == 1
    assert policy.count('"*"') == 1
    assert policy.count("resources") == 2
    assert 'resources = ["${aws_cloudwatch_log_group.pre_token[0].arn}:*"]' in policy


def test_only_cognito_from_this_pool_and_account_may_invoke_the_function() -> None:
    permission = _block(_auth(), 'resource "aws_lambda_permission" "pre_token"')
    assert 'principal      = "cognito-idp.amazonaws.com"' in permission
    assert "source_arn     = aws_cognito_user_pool.this.arn" in permission
    assert "source_account" in permission


def test_the_function_runs_the_trigger_handler_and_has_no_environment() -> None:
    function = _block(_auth(), 'resource "aws_lambda_function" "pre_token"')
    assert 'handler       = "migrateiq.handlers.pre_token_generation.handler"' in function
    assert "environment" not in function
    assert "timeout       = 5" in function
    assert (INFRA.parent / "backend/src/migrateiq/handlers/pre_token_generation.py").is_file()


def test_the_pool_does_not_depend_on_the_permission() -> None:
    """No cycle: the permission reads the pool ARN, so the pool must not read the permission."""
    pool = _block(_auth(), 'resource "aws_cognito_user_pool" "this"')
    assert "aws_lambda_permission" not in pool
    assert "aws_iam_role" not in pool


def test_dev_wires_self_signup_only_with_a_package_and_the_boundary() -> None:
    dev = _code(DEV / "main.tf")
    auth = _block(dev, 'module "auth"')
    assert "enable_self_signup       = var.enable_self_signup && var.lambda_artifact_bucket" in auth
    for name in (
        "permissions_boundary_arn",
        "lambda_artifact_bucket",
        "lambda_artifact_key",
        "lambda_artifact_version",
    ):
        assert re.search(rf"{name}\s*=\s*", auth), name
    assert re.search(
        r"default\s*=\s*true", _block(_code(DEV / "variables.tf"), 'variable "enable_self_signup"')
    )


def test_passwords_cannot_be_sent_to_the_cognito_api_directly() -> None:
    client = _block(_auth(), 'resource "aws_cognito_user_pool_client" "web"')
    flows = re.search(r"explicit_auth_flows\s*=\s*\[([^\]]*)\]", client)
    # An empty list would mean Cognito's default, which has direct sign-in.
    assert flows and re.findall(r'"([^"]+)"', flows.group(1)) == ["ALLOW_REFRESH_TOKEN_AUTH"]
