"""Static guards on the API module (infra/modules/api) and its wiring in infra/envs/dev.

No terraform binary is needed: the .tf files are scanned as text. These tests guard CLAUDE.md
rules 1 (ID-token authorizer), 3 (one bounded, least-privilege role per function), 4 (no account
IDs or key ARNs in code) and 8 (queue encrypted with a customer managed key).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.aws_move import MAX_BOTH_SIDES_DAYS
from migrateiq.core.regions import REGION_NAMES
from migrateiq.services import account_access, account_reading
from migrateiq.services.models import ESTATE_SOURCES, EXTENSIONS, JSON_TYPE, SOURCE_ATTRIBUTE
from migrateiq.services.validation import (
    _MOVE_FIELDS,
    _START_FIELDS,
    _UPLOAD_FIELDS,
    size_limit,
    validate_start_request,
)

INFRA = Path(__file__).resolve().parents[2] / "infra"
API = INFRA / "modules" / "api"
DEV = INFRA / "envs" / "dev"

MIN_MEMORY_MB = 1769
API_TIMEOUT_LIMIT_SECONDS = 29
EXPECTED_FUNCTIONS = {
    "upload_url",
    "assessment_start",
    "assessment_get",
    "assessment_list",
    "assessment_worker",
    "report_url",
    "assessment_delete",
    "connections",
}
API_FUNCTIONS = {
    "upload_url",
    "assessment_start",
    "assessment_get",
    "assessment_list",
    "report_url",
    "assessment_delete",
    "connections",
}


def _files() -> list[Path]:
    return sorted(API.glob("*.tf"))


def _raw() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in _files())


def _strip_comments(text: str) -> str:
    """Remove comments, keeping `#` and `//` that sit inside strings."""
    out_lines = []
    for line in text.splitlines():
        out, in_str = [], False
        for ch in line:
            if ch == '"':
                in_str = not in_str
            if ch == "#" and not in_str:
                break
            out.append(ch)
        out_lines.append("".join(out).rstrip())
    return "\n".join(out_lines)


def _code() -> str:
    return _strip_comments(_raw())


def _block_end(text: str, open_index: int) -> int:
    depth, i, n, in_str = 0, open_index, len(text), False
    while i < n:
        ch = text[i]
        if ch == "\\" and in_str:
            i += 2
            continue
        if ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i + 1
        i += 1
    raise AssertionError("unbalanced braces")


def _blocks(kind: str, rtype: str | None = None) -> list[tuple[str, str, str]]:
    """(type, name, body) for every `resource` or `data` block of the module."""
    code = _code()
    pattern = re.compile(rf'^{kind}\s+"([a-z0-9_]+)"\s+"([A-Za-z0-9_\-]+)"\s*\{{', re.MULTILINE)
    found = []
    for match in pattern.finditer(code):
        open_index = match.end() - 1
        body = code[open_index : _block_end(code, open_index)]
        if rtype is None or match.group(1) == rtype:
            found.append((match.group(1), match.group(2), body))
    return found


def _resources(rtype: str) -> list[tuple[str, str]]:
    return [(name, body) for _, name, body in _blocks("resource", rtype)]


def _nested(body: str, name: str) -> list[str]:
    out = []
    for match in re.finditer(rf"^\s*{name}\s*\{{", body, re.MULTILINE):
        open_index = match.end() - 1
        out.append(body[open_index : _block_end(body, open_index)])
    return out


def _functions_local() -> dict[str, str]:
    """The body of each entry of `local.functions`, keyed by function key."""
    code = _code()
    match = re.search(r"^\s*functions\s*=\s*\{", code, re.MULTILINE)
    assert match, "locals.functions map not found"
    open_index = match.end() - 1
    body = code[open_index : _block_end(code, open_index)]
    entries = {}
    for entry in re.finditer(r"^\s{4}([a-z_]+)\s*=\s*\{", body, re.MULTILINE):
        start = entry.end() - 1
        entries[entry.group(1)] = body[start : _block_end(body, start)]
    return entries


def _statements(document: str) -> list[str]:
    return [b for b in _nested(document, "statement")]


# ---------------------------------------------------------------------------


def test_module_files_exist() -> None:
    assert (API / "main.tf").is_file()
    assert (API / "variables.tf").is_file()
    assert (API / "outputs.tf").is_file()
    assert (API / "versions.tf").is_file()


def test_every_iam_role_sets_the_permissions_boundary() -> None:
    roles = _resources("aws_iam_role")
    assert roles
    for name, body in roles:
        assert re.search(
            r"^\s*permissions_boundary\s*=\s*var\.permissions_boundary_arn\s*$", body, re.M
        ), name


def test_one_role_per_function_and_no_shared_role() -> None:
    assert set(_functions_local()) == EXPECTED_FUNCTIONS
    roles = _resources("aws_iam_role")
    assert len(roles) == 1 and "for_each = local.functions" in roles[0][1]
    policies = _resources("aws_iam_role_policy")
    # One inline policy per function, each attached to its own role.
    assert len(policies) == 1
    assert "aws_iam_role.function[each.key]" in policies[0][1]
    functions = dict(_resources("aws_lambda_function"))
    assert "aws_iam_role.function[each.key].arn" in functions.pop("function")
    # The two that sign in to customers' accounts share the role of infra/bootstrap.
    assert set(functions) == {"account"}


def test_no_managed_policy_attachments() -> None:
    # The pipeline may only attach customer managed migrateiq-dev-* policies.
    assert not _resources("aws_iam_role_policy_attachment")
    assert not re.search(r"arn:aws[a-z-]*:iam::aws:policy", _code())


def test_no_allow_action_contains_a_wildcard() -> None:
    documents = _blocks("data", "aws_iam_policy_document")
    assert len(documents) >= 5
    checked = 0
    for _, name, body in documents:
        for statement in _statements(body):
            if re.search(r'effect\s*=\s*"Deny"', statement):
                continue
            for actions in re.finditer(r"actions\s*=\s*\[(.*?)\]", statement, re.DOTALL):
                checked += 1
                assert "*" not in actions.group(1), (name, actions.group(1))
    assert checked >= 10


def test_every_wildcard_resource_has_a_comment() -> None:
    lines = _raw().splitlines()
    found = 0
    for index, line in enumerate(lines):
        if re.search(r"resources\s*=\s*\[\s*\"\*\"\s*\]", line):
            found += 1
            same_line = "#" in line.split('"*"', 1)[1]
            previous = index > 0 and lines[index - 1].lstrip().startswith("#")
            assert same_line or previous, f"line {index + 1}: '*' resource without a comment"
    assert found >= 1  # the key policies


def test_key_policies_name_no_wildcard_actions() -> None:
    for _, name, body in _blocks("data", "aws_iam_policy_document"):
        if "queue_key" not in name:
            continue
        for actions in re.finditer(r"actions\s*=\s*\[(.*?)\]", body, re.DOTALL):
            assert "*" not in actions.group(1), name


def test_functions_meet_memory_and_timeout_rules() -> None:
    entries = _functions_local()
    for key, body in entries.items():
        memory = re.search(r"memory_size\s*=\s*(\d+)", body)
        assert memory and int(memory.group(1)) >= MIN_MEMORY_MB, key
        timeout = re.search(r"timeout\s*=\s*([^\n]+)", body)
        assert timeout, key
        if key in API_FUNCTIONS:
            assert int(timeout.group(1).strip()) < API_TIMEOUT_LIMIT_SECONDS, key
    assert "var.worker_timeout_seconds" in entries["assessment_worker"]


def test_functions_use_python312_arm64_s3_code_and_no_tracing() -> None:
    functions = _resources("aws_lambda_function")
    assert len(functions) == 2
    for _, body in functions:
        assert re.search(r'runtime\s*=\s*"python3\.12"', body)
        assert re.search(r'architectures\s*=\s*\["arm64"\]', body)
        assert "s3_bucket" in body and "s3_key" in body
        assert not re.search(r"^\s*filename\s*=", body, re.M)
        assert re.search(r'mode\s*=\s*"Active"', body)  # Lambda active tracing (semgrep rule)
        assert "permissions_boundary" not in body
        assert "log_group" in body  # logs go to the module's own log group


def test_function_environment_has_configuration_only() -> None:
    code = _code()
    for name in (
        "TABLE_NAME",
        "UPLOAD_BUCKET",
        "REPORTS_BUCKET",
        "DATA_KMS_KEY_ARN",
        "ALLOWED_ORIGIN",
    ):
        assert name in code, name
    assert "QUEUE_URL" in code
    forbidden = re.compile(r"SECRET|PASSWORD|TOKEN|ACCESS_KEY|API_KEY", re.IGNORECASE)
    for match in re.finditer(r"^\s*([A-Z][A-Z0-9_]+)\s*=", code, re.MULTILINE):
        assert not forbidden.search(match.group(1)), match.group(1)


def test_authorizer_is_cognito_user_pools_with_id_tokens() -> None:
    authorizers = _resources("aws_api_gateway_authorizer")
    assert len(authorizers) == 1
    body = authorizers[0][1]
    assert re.search(r'type\s*=\s*"COGNITO_USER_POOLS"', body)
    assert "provider_arns" in body and "var.user_pool_arn" in body
    assert re.search(r'identity_source\s*=\s*"method\.request\.header\.Authorization"', body)
    # Scopes would make API Gateway require an ACCESS token, which carries no tenant claim.
    assert "authorization_scopes" not in _code()


def test_every_method_requires_authorization_and_validation() -> None:
    methods = _resources("aws_api_gateway_method")
    assert len(methods) >= 2
    for name, body in methods:
        if name == "options":
            continue
        assert re.search(r'authorization\s*=\s*"COGNITO_USER_POOLS"', body), name
        assert "authorizer_id" in body, name
        assert "request_validator_id" in body, name
        assert not re.search(r'authorization\s*=\s*"NONE"', body), name
        assert "api_key_required" not in body or "api_key_required = false" in body, name


def test_only_options_methods_skip_authorization_and_only_with_mock_integration() -> None:
    for name, body in _resources("aws_api_gateway_method"):
        if re.search(r'authorization\s*=\s*"NONE"', body):
            assert name == "options"
            assert re.search(r'http_method\s*=\s*"OPTIONS"', body)
    options = [b for n, b in _resources("aws_api_gateway_method") if n == "options"]
    assert len(options) == 1
    # CORS is off when no app origin is configured.
    assert "var.allowed_origin" in options[0]
    integrations = {n: b for n, b in _resources("aws_api_gateway_integration")}
    assert re.search(r'type\s*=\s*"MOCK"', integrations["options"])
    for name, body in integrations.items():
        if name != "options":
            assert re.search(r'type\s*=\s*"AWS_PROXY"', body), name


def test_request_validation_models_reject_unknown_fields() -> None:
    validators = _resources("aws_api_gateway_request_validator")
    assert validators
    assert any("validate_request_body" in b and "true" in b for _, b in validators)
    assert any("validate_request_parameters" in b and "true" in b for _, b in validators)
    models = _resources("aws_api_gateway_model")
    assert len(models) >= 2
    for name, body in models:
        assert "additionalProperties" in body and "false" in body, name
        assert "required" in body, name


def _model_schema(name: str) -> dict[str, Any]:
    """The schema of one gateway model. Its HCL is literal, so it turns into JSON line by line."""
    body = dict(_resources("aws_api_gateway_model"))[name]
    literal = body.split("jsonencode(", 1)[1].rsplit("})", 1)[0] + "}"
    literal = re.sub(r'^(\s*)"?([$\w]+)"?\s*=\s*', r'\1"\2": ', literal, flags=re.M)
    literal = re.sub(r"(?<=[^\s{\[,])\n", ",\n", literal)
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", literal))


def test_request_models_accept_exactly_what_the_backend_requires() -> None:
    """The gateway refuses a body before the Lambda sees it, so a difference breaks every call."""
    upload = _model_schema("upload_request")
    assert upload["type"] == "object" and upload["additionalProperties"] is False
    assert set(upload["required"]) == _UPLOAD_FIELDS
    assert set(upload["properties"]) == _UPLOAD_FIELDS | {SOURCE_ATTRIBUTE}
    sources = list(ESTATE_SOURCES.values())
    assert upload["properties"][SOURCE_ATTRIBUTE] == {"type": "string", "enum": sources}
    assert upload["properties"]["content_type"] == {"type": "string", "enum": list(EXTENSIONS)}
    assert upload["properties"]["size"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": max(
            *map(size_limit, EXTENSIONS), *(size_limit(JSON_TYPE, one) for one in sources)
        ),
    }

    start = _model_schema("start_request")
    assert set(start) == {"$schema", "title", "oneOf"}
    servers, aws_account, azure = start["oneOf"]
    assert servers["type"] == "object" and servers["additionalProperties"] is False
    assert set(servers["required"]) == set(servers["properties"]) == _START_FIELDS
    # {} or {"move": {...}}. It lacks the fields the first requires, so only one can match.
    assert set(aws_account) == {"type", "additionalProperties", "properties"}
    assert aws_account["type"] == "object" and aws_account["additionalProperties"] is False
    assert set(aws_account["properties"]) == {"move"}
    move = aws_account["properties"]["move"]
    assert move["type"] == "object" and move["additionalProperties"] is False
    assert set(move["required"]) == _MOVE_FIELDS
    assert set(move["properties"]) == _MOVE_FIELDS | {"source_regions"}
    assert move["properties"]["account"] == {"type": "string", "enum": ["same", "other"]}
    days = {"type": "integer", "minimum": 0, "maximum": MAX_BOTH_SIDES_DAYS}
    assert move["properties"]["both_sides_days"] == days
    regions = move["properties"]["source_regions"]
    assert (regions["type"], regions["uniqueItems"]) == ("array", True)
    assert (regions["minItems"], regions["maxItems"]) == (1, len(REGION_NAMES))
    assert azure["type"] == "object" and azure["additionalProperties"] is False
    assert azure["required"] == list(azure["properties"]) == ["target_region"]
    region_fields = (move["properties"], azure["properties"])
    for region in (regions["items"], *(one["target_region"] for one in region_fields)):
        assert region["type"] == "string"
        assert region["minLength"] <= min(map(len, REGION_NAMES))
        assert region["maxLength"] >= max(map(len, REGION_NAMES))
    assert validate_start_request({}) is None


@pytest.mark.parametrize(
    ("body", "forms"),
    [
        ({}, 1),
        ({"move": {}}, 1),
        ({"target_region": "ap-south-1"}, 1),
        ({"current_monthly_cost": "1", "region": "ap-south-1"}, 1),
        ({"target_region": "ap-south-1", "move": {}}, 0),
        ({"target_region": "ap-south-1", "region": "ap-south-1"}, 0),
        ({"region": "ap-south-1"}, 0),
    ],
)
def test_a_start_body_matches_exactly_one_form_or_none(body: dict[str, Any], forms: int) -> None:
    """`oneOf` refuses a body that matches two. Every form is closed, so the names decide."""
    matching = [
        form
        for form in _model_schema("start_request")["oneOf"]
        if set(form.get("required", [])) <= set(body) <= set(form["properties"])
    ]
    assert len(matching) == forms


def test_waf_acl_is_regional_with_managed_rules_rate_limit_and_association() -> None:
    acls = _resources("aws_wafv2_web_acl")
    assert len(acls) == 1
    body = acls[0][1]
    assert re.search(r'scope\s*=\s*"REGIONAL"', body)
    assert "managed_rule_group_statement" in body
    assert "AWSManagedRulesCommonRuleSet" in body
    assert "rate_based_statement" in body
    assert "aggregate_key_type" in body
    assert _resources("aws_wafv2_web_acl_association")
    association = _resources("aws_wafv2_web_acl_association")[0][1]
    assert "aws_api_gateway_stage" in association and "aws_wafv2_web_acl" in association


def test_stage_logs_access_but_not_bodies_and_has_throttling() -> None:
    stages = _resources("aws_api_gateway_stage")
    assert len(stages) == 1
    assert "access_log_settings" in stages[0][1]
    assert not re.search(r"xray_tracing_enabled\s*=\s*true", stages[0][1])
    settings = _resources("aws_api_gateway_method_settings")
    assert len(settings) == 1
    body = settings[0][1]
    assert re.search(r'logging_level\s*=\s*"OFF"', body)
    assert re.search(r"data_trace_enabled\s*=\s*false", body)
    assert "throttling_rate_limit" in body and "throttling_burst_limit" in body
    format_text = _raw()
    for field in ("$context.requestBody", "$context.authorizer", "$context.identity.user"):
        assert field not in format_text, field
    assert not re.search(r"aws_api_gateway_account", _code())  # owned by infra/bootstrap


def test_a_few_addresses_cannot_use_up_a_method_for_everybody() -> None:
    def default(name: str) -> int:
        body = re.search(rf'variable "{name}" \{{(.*?)\n\}}', _raw(), re.DOTALL)
        value = body and re.search(r"^  default\s*=\s*(\d+)$", body.group(1), re.MULTILINE)
        assert value, name
        return int(value.group(1))

    per_address = default("waf_rate_limit") / 300  # the WAF counts over 5 minutes
    assert default("api_throttle_rate_limit") >= 15 * per_address
    # 15 customers behind one address who all wait for a result, 60 requests each.
    assert default("waf_rate_limit") >= 15 * 60


def test_usage_plan_has_limits_and_is_gated() -> None:
    plans = _resources("aws_api_gateway_usage_plan")
    assert len(plans) == 1
    body = plans[0][1]
    assert "quota_settings" in body and "throttle_settings" in body
    assert "var.create_usage_plan" in body  # needs apigateway:* on /usageplans, not yet granted


def test_each_api_lambda_has_an_invoke_permission_for_this_api_only() -> None:
    permissions = _resources("aws_lambda_permission")
    assert permissions
    for name, body in permissions:
        assert re.search(r'principal\s*=\s*"apigateway\.amazonaws\.com"', body), name
        assert "source_arn" in body and "execution_arn" in body, name


def test_queue_is_encrypted_with_a_customer_managed_key_and_has_a_dlq() -> None:
    queues = dict(_resources("aws_sqs_queue"))
    assert set(queues) == {"work", "dlq", "account"}
    for name, body in queues.items():
        assert "kms_master_key_id" in body and "aws_kms_key.queue" in body, name
        assert "sqs_managed_sse_enabled" not in body, name
        assert "kms_data_key_reuse_period_seconds" in body, name
    work = queues["work"]
    for body in (work, queues["account"]):
        assert "redrive_policy" in body and "aws_sqs_queue.dlq.arn" in body
        assert "var.queue_max_receive_count" in body
    assert "visibility_timeout_seconds" in work and "var.worker_timeout_seconds" in work
    keys = _resources("aws_kms_key")
    assert len(keys) == 1 and "enable_key_rotation" in keys[0][1] and "true" in keys[0][1]
    assert _resources("aws_kms_alias")
    assert _resources("aws_sqs_queue_policy")


def test_queue_visibility_timeout_exceeds_the_worker_timeout() -> None:
    work = dict(_resources("aws_sqs_queue"))["work"]
    match = re.search(
        r"visibility_timeout_seconds\s*=\s*var\.worker_timeout_seconds\s*\*\s*(\d+)", work
    )
    assert match and int(match.group(1)) >= 6  # AWS guidance for Lambda consumers


def test_event_source_mapping_reports_batch_item_failures_with_a_small_batch() -> None:
    mappings = _resources("aws_lambda_event_source_mapping")
    assert {name for name, _ in mappings} == {"worker", "account"}
    body = dict(mappings)["worker"]
    assert "ReportBatchItemFailures" in body
    assert "batch_size" in body and "var.worker_batch_size" in body
    assert "maximum_concurrency" in body
    assert "var.enable_worker_event_source_mapping" in body
    variables = (API / "variables.tf").read_text(encoding="utf-8")
    block = re.search(r'variable "worker_batch_size"\s*\{(.*?)\n\}', variables, re.DOTALL)
    assert block
    default = re.search(r"default\s*=\s*(\d+)", block.group(1))
    assert default and int(default.group(1)) <= 5
    assert re.search(r"<=\s*10", block.group(1))


def test_log_groups_have_retention() -> None:
    groups = _resources("aws_cloudwatch_log_group")
    assert len(groups) == 3  # API access logs and the logs of both kinds of function
    for name, body in groups:
        assert "retention_in_days" in body, name
        assert "kms_key_id" in body, name


def test_no_hardcoded_account_ids_or_key_arns() -> None:
    code = _code()
    assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", code)
    assert not re.search(r"arn:aws[a-z-]*:kms:[a-z0-9-]*:[0-9]*:key/", code)
    assert not re.search(r"arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:[0-9]{12}:", code)
    dev = (DEV / "main.tf").read_text(encoding="utf-8")
    assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", dev)


def test_no_s3_bucket_notification_and_no_bucket_resources() -> None:
    assert "aws_s3_bucket_notification" not in _code()
    assert not [t for t, _, _ in _blocks("resource") if t.startswith("aws_s3_")]


def test_resource_names_use_the_dev_prefix() -> None:
    code = _code()
    assert re.search(r'"\$\{var\.name_prefix\}-\$\{replace\(key, "_", "-"\)\}"', code)
    for _, body in _resources("aws_lambda_function"):
        assert re.search(r"function_name\s*=\s*local\.(account_)?function_names\[each\.key\]", body)
    for name, body in _resources("aws_iam_role"):
        assert re.search(r'name\s*=\s*"\$\{local\.function_names\[each\.key\]\}-', body), name
    for name, body in _resources("aws_sqs_queue"):
        assert re.search(r'name\s*=\s*"\$\{var\.name_prefix\}-', body), name
    for name, body in _resources("aws_cloudwatch_log_group"):
        assert re.search(r'name\s*=\s*"(/aws/lambda/)?\$\{', body), name
    for name, body in _resources("aws_wafv2_web_acl"):
        assert re.search(r'name\s*=\s*"\$\{var\.name_prefix\}-', body), name


def test_no_function_urls_api_keys_or_vpc_config() -> None:
    types = {t for t, _, _ in _blocks("resource")}
    assert "aws_lambda_function_url" not in types
    assert "aws_api_gateway_api_key" not in types


def test_dev_environment_wires_the_module_without_literals() -> None:
    main = (DEV / "main.tf").read_text(encoding="utf-8")
    assert re.search(r'module\s+"api"\s*\{', main)
    assert "../../modules/api" in main
    for wiring in (
        "module.auth.user_pool_arn",
        "module.data.table_name",
        "module.data.table_arn",
        "module.data.kms_key_arn",
        "module.storage.upload_bucket_name",
        "module.storage.reports_bucket_name",
        "module.storage.kms_key_arn",
        "permissions_boundary_arn",
    ):
        assert wiring in main, wiring
    assert "-permissions-boundary" in main  # built from the prefix and the caller's account
    outputs = (DEV / "outputs.tf").read_text(encoding="utf-8")
    assert "api_invoke_url" in outputs and "queue_url" in outputs


# ---------------------------------------------------------------------------
# Review round: environment contract, per-function least privilege, conditions,
# deployment triggers and the queue key policy.
# ---------------------------------------------------------------------------

SETTINGS = Path(__file__).resolve().parents[1] / "src" / "migrateiq" / "common" / "settings.py"
QUEUE_FUNCTIONS = {"upload_url", "assessment_start", "assessment_worker", "connections"}
QUEUE_ENV_NAMES = {"QUEUE_URL", "RETENTION_DAYS", "PENDING_MAX_AGE_MINUTES", "QUEUE_MAX_RECEIVES"}
BASE_ENV_NAMES = {
    "TABLE_NAME",
    "UPLOAD_BUCKET",
    "REPORTS_BUCKET",
    "DATA_KMS_KEY_ARN",
    "ALLOWED_ORIGIN",
}


def _module_env_names() -> set[str]:
    lambda_code = _strip_comments((API / "lambda.tf").read_text(encoding="utf-8"))
    return set(re.findall(r"^\s{4}([A-Z][A-Z0-9_]+)\s*=", lambda_code, re.MULTILINE))


def _settings_env_names() -> set[str]:
    source = SETTINGS.read_text(encoding="utf-8")
    return set(re.findall(r'_read(?:_int|_optional)?\(\s*source,\s*"([A-Z][A-Z0-9_]+)"', source))


def test_environment_names_match_what_settings_reads() -> None:
    module_names = _module_env_names()
    settings_names = _settings_env_names()
    assert settings_names >= BASE_ENV_NAMES
    # Optional, and not set until the module has the functions for connected Azure.
    pending = {"AZURE_READS_QUEUE_URL", "AZURE_TESTS_QUEUE_URL", "AZURE_AUDIENCE_PREFIX"}
    assert settings_names >= pending
    settings_names -= pending - module_names
    # Everything the backend reads is set by the module (queue names only on queue functions).
    assert settings_names <= module_names
    if "QUEUE_URL" in settings_names:  # T1-3 merged: the two sets must be identical
        assert module_names == settings_names
    account_queues = {"READS_QUEUE_URL", "TESTS_QUEUE_URL"}
    assert module_names - pending == BASE_ENV_NAMES | QUEUE_ENV_NAMES | account_queues


def test_queue_environment_goes_to_the_queue_functions() -> None:
    entries = _functions_local()
    for key, body in entries.items():
        flag = re.search(r"queue\s*=\s*(true|false)", body)
        assert flag, key
        assert (flag.group(1) == "true") == (key in QUEUE_FUNCTIONS), key
    code = _code()
    assert "QUEUE_MAX_RECEIVES = tostring(var.queue_max_receive_count)" in re.sub(r"\s+", " ", code)


def test_receive_count_variable_matches_the_settings_range() -> None:
    variables = (API / "variables.tf").read_text(encoding="utf-8")
    block = re.search(r'variable "queue_max_receive_count"\s*\{(.*?)\n\}', variables, re.DOTALL)
    assert block and re.search(r"default\s*=\s*3\b", block.group(1))
    assert ">= 1" in block.group(1) and "<= 10" in block.group(1)
    block = re.search(r'variable "retention_days"\s*\{(.*?)\n\}', variables, re.DOTALL)
    assert block and ">= 1" in block.group(1) and "<= 3650" in block.group(1)
    block = re.search(r'variable "pending_max_age_minutes"\s*\{(.*?)\n\}', variables, re.DOTALL)
    assert block and re.search(r"default\s*=\s*60\b", block.group(1))
    assert ">= 30" in block.group(1) and "<= 10080" in block.group(1)
    assert "expiry_schedule_expression" not in variables


def _document(name: str) -> str:
    return next(body for _, n, body in _blocks("data", "aws_iam_policy_document") if n == name)


def _allowed_actions(name: str) -> set[str]:
    actions: set[str] = set()
    for statement in _statements(_document(name)):
        if re.search(r'effect\s*=\s*"Deny"', statement):
            continue
        for match in re.finditer(r"actions\s*=\s*\[(.*?)\]", statement, re.DOTALL):
            actions |= set(re.findall(r'"([^"]+)"', match.group(1)))
    return actions


def _statement_actions(name: str, sid: str) -> set[str]:
    for statement in _statements(_document(name)):
        if re.search(rf'sid\s*=\s*"{sid}"', statement):
            match = re.search(r"actions\s*=\s*\[(.*?)\]", statement, re.DOTALL)
            assert match
            return set(re.findall(r'"([^"]+)"', match.group(1)))
    raise AssertionError(f"{name}: no statement {sid}")


def test_assessment_start_has_only_what_validating_and_queueing_needs() -> None:
    actions = _allowed_actions("assessment_start")
    assert actions >= {"dynamodb:GetItem", "dynamodb:UpdateItem", "s3:GetObjectTagging"}
    assert actions >= {"sqs:SendMessage", "kms:GenerateDataKey", "kms:Decrypt"}
    for denied in (
        "dynamodb:PutItem",
        "dynamodb:Query",
        "s3:GetObject",
        "s3:GetObjectVersion",
        "s3:PutObject",
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
    ):
        assert denied not in actions, denied
    code = _document("assessment_start")
    assert "UseDataKeyThroughS3" not in code
    assert "var.data_kms_key_arn" not in code


def test_upload_url_reads_single_items_but_cannot_list_change_or_delete_them() -> None:
    actions = _allowed_actions("upload_url")
    assert {action for action in actions if action.startswith("dynamodb:")} == {
        "dynamodb:GetItem",  # the last slot of the daily limit (services/limits.py)
        "dynamodb:PutItem",
    }
    assert actions >= {"s3:PutObject", "sqs:SendMessage", "kms:GenerateDataKey", "kms:Decrypt"}
    for denied in ("s3:GetObject", "sqs:ReceiveMessage"):
        assert denied not in actions, denied


def test_assessment_get_reads_one_item_and_results_only() -> None:
    actions = _allowed_actions("assessment_get")
    assert actions >= {"dynamodb:GetItem", "s3:GetObject"}
    for denied in ("dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem", "s3:PutObject"):
        assert denied not in actions, denied
    assert not [a for a in actions if a.startswith("sqs:")]


def test_report_url_reads_one_item_and_signs_result_downloads_only() -> None:
    actions = _allowed_actions("report_url")
    assert actions == {
        "xray:PutTelemetryRecords",
        "xray:PutTraceSegments",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "dynamodb:GetItem",
        "kms:Decrypt",
        "kms:DescribeKey",
        "s3:GetObject",
    }
    assert _statement_actions("report_url", "UseDataKeyThroughS3") == {"kms:Decrypt"}
    document = _document("report_url")
    signing = next(s for s in _statements(document) if '"SignReportDownloads"' in s)
    assert "local.reports_results_objects_arn" in signing
    assert "upload" not in signing
    assert "aws_sqs_queue" not in document


def test_read_only_functions_cannot_generate_data_keys() -> None:
    # Reads only need the table key to decrypt; GenerateDataKey is for writers.
    for name in ("assessment_get", "assessment_list", "report_url"):
        assert _statement_actions(name, "UseTableKeyThroughDynamoDb") == {
            "kms:Decrypt",
            "kms:DescribeKey",
        }, name
        assert "kms:GenerateDataKey" not in _allowed_actions(name), name


def test_report_route_is_a_get_with_both_path_parameters() -> None:
    code = re.sub(r"\s+", " ", _code())
    assert 'path_part = "report"' in code
    assert 'path_part = "{report_format}"' in code
    route = re.search(r"report_url = \{(.*?)\}", code)
    assert route
    assert 'method = "GET"' in route.group(1)
    assert 'path_parameters = ["assessment_id", "report_format"]' in route.group(1)
    assert 'function = "report_url"' in route.group(1)
    assert "aws_api_gateway_resource.report_format" in code
    deployment = _resources("aws_api_gateway_deployment")[0][1]
    assert "aws_api_gateway_resource.report," in deployment
    assert "aws_api_gateway_resource.report_format," in deployment


def test_worker_reads_incoming_writes_results_and_resends() -> None:
    actions = _allowed_actions("assessment_worker")
    assert actions >= {"dynamodb:GetItem", "dynamodb:UpdateItem", "s3:GetObjectTagging"}
    assert actions >= {"sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:SendMessage"}
    assert "dynamodb:PutItem" not in actions and "dynamodb:Query" not in actions
    assert _statement_actions("assessment_worker", "WriteResults") == {"s3:PutObject"}
    assert _statement_actions("assessment_worker", "ReadScannedUploads") == {
        "s3:GetObject",
        "s3:GetObjectTagging",
        "s3:GetObjectVersion",
    }
    assert "kms:GenerateDataKey" in _statement_actions("assessment_worker", "UseQueueKeyThroughSqs")
    # The uploaded file only, never a result, and never a version (the boundary allows none).
    deleting = [s for s in _statements(_document("assessment_worker")) if "s3:Delete" in s]
    assert len(deleting) == 1
    assert re.search(r'actions\s*=\s*\["s3:DeleteObject"\]', deleting[0])
    assert re.search(r"resources\s*=\s*\[local\.upload_incoming_objects_arn\]", deleting[0])


def test_queue_senders_can_use_the_queue_key() -> None:
    for name in ("upload_url", "assessment_start", "assessment_worker"):
        assert {"kms:GenerateDataKey", "kms:Decrypt"} <= _statement_actions(
            name, "UseQueueKeyThroughSqs"
        ), name
        assert "sqs:SendMessage" in _allowed_actions(name), name


def test_every_dynamodb_statement_has_leading_keys_and_every_kms_statement_has_via_service() -> (
    None
):
    for name in sorted(EXPECTED_FUNCTIONS):
        dynamo = kms = 0
        for statement in _statements(_document(name)):
            if '"dynamodb:' in statement:
                dynamo += 1
                assert "dynamodb:LeadingKeys" in statement, (name, statement)
                assert "ForAllValues:StringLike" in statement, (name, statement)
            if '"kms:' in statement:
                kms += 1
                assert "kms:ViaService" in statement, (name, statement)
        assert dynamo == 1 and kms >= 1, name


def test_leading_keys_comment_states_what_it_does_not_do() -> None:
    text = (API / "iam.tf").read_text(encoding="utf-8")
    assert "does not isolate tenants" in text
    assert "vacuous" in text


_TRIGGER_COVERED_TYPES = (
    "aws_api_gateway_resource",
    "aws_api_gateway_method",
    "aws_api_gateway_integration",
    "aws_api_gateway_authorizer",
    "aws_api_gateway_request_validator",
    "aws_api_gateway_model",
    "aws_api_gateway_gateway_response",
    "aws_api_gateway_method_response",
    "aws_api_gateway_integration_response",
)
_TRIGGER_EXEMPT_TYPES = {
    "aws_api_gateway_rest_api",
    "aws_api_gateway_deployment",
    "aws_api_gateway_stage",
    "aws_api_gateway_method_settings",
    "aws_api_gateway_usage_plan",
}


def test_deployment_triggers_cover_every_definition_resource() -> None:
    deployment = _resources("aws_api_gateway_deployment")
    assert len(deployment) == 1
    body = deployment[0][1]
    assert "triggers" in body and "sha1(jsonencode(" in body
    api_types = {t for t, _, _ in _blocks("resource") if t.startswith("aws_api_gateway_")}
    assert api_types - _TRIGGER_EXEMPT_TYPES <= set(_TRIGGER_COVERED_TYPES)
    for rtype in api_types - _TRIGGER_EXEMPT_TYPES:
        assert rtype in body, f"deployment triggers do not cover {rtype}"
    # Settable fields, not whole objects with computed attributes.
    for field in ("authorization", "request_validator_id", "request_models", "response_templates"):
        assert field in body, field
    assert "for_each" not in body or "[for" in body


def test_queue_key_policy_has_no_wildcard_principal_or_action() -> None:
    document = _document("queue_key")
    statements = _statements(document)
    assert statements
    for statement in statements:
        assert not re.search(r"kms:\*", statement)
        if re.search(r'identifiers\s*=\s*\[\s*"\*"\s*\]', statement):
            assert "kms:ViaService" in statement and "kms:CallerAccount" in statement
        if "kms:Decrypt" in statement or "kms:GenerateDataKey" in statement:
            assert "kms:ViaService" in statement and "kms:CallerAccount" in statement
            assert not re.search(r'identifiers\s*=\s*\[\s*"\*"\s*\]', statement)


def test_dlq_only_accepts_redrive_from_the_queues_of_this_module() -> None:
    policies = _resources("aws_sqs_queue_redrive_allow_policy")
    assert len(policies) == 1
    body = policies[0][1]
    assert "byQueue" in body
    assert "aws_sqs_queue.work.arn" in body and "for queue in local.account_queues" in body
    # SQS refuses to create a queue that this list does not name yet, so the list comes first.
    assert "aws_sqs_queue.account" not in body
    account = dict(_resources("aws_sqs_queue"))["account"]
    assert re.search(r"depends_on = \[.*aws_sqs_queue_redrive_allow_policy\.dlq\]", account)
    assert "aws_sqs_queue.dlq.url" in body


def test_aws_provider_is_6x_and_access_log_ip_is_documented() -> None:
    versions = (API / "versions.tf").read_text(encoding="utf-8")
    assert re.search(r'version\s*=\s*"~> 6\.0"', versions)
    dev = (DEV / "versions.tf").read_text(encoding="utf-8")
    assert re.search(r'version\s*=\s*"~> 6\.0"', dev)
    api = (API / "api.tf").read_text(encoding="utf-8")
    assert "personal data" in api  # sourceIp is logged, so say so


def test_every_role_can_write_xray_traces_and_nothing_more_of_xray() -> None:
    for name in sorted(EXPECTED_FUNCTIONS):
        assert _statement_actions(name, "WriteXRayTraces") == {
            "xray:PutTraceSegments",
            "xray:PutTelemetryRecords",
        }
        assert not [a for a in _allowed_actions(name) if a.startswith("xray:Get")]


def test_function_environment_holds_configuration_only() -> None:
    lambda_code = _strip_comments((API / "lambda.tf").read_text(encoding="utf-8"))
    entries = re.findall(r"^\s{4}([A-Z][A-Z0-9_]+)\s*=\s*(.+)$", lambda_code, re.MULTILINE)
    assert len(entries) >= 9
    secret_like = re.compile(r"SECRET|PASSWORD|PASSWD|TOKEN|ACCESS_KEY|PRIVATE|CREDENTIAL", re.I)
    for name, value in entries:
        assert not secret_like.search(name), name
        # Every value is a reference (variable, resource attribute, local), never a literal,
        # so no key ARN or account ID can be written in here.
        assert not value.lstrip().startswith('"'), (name, value)
        assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", value), (name, value)
        assert not re.search(r"arn:aws", value), (name, value)
    assert "nosemgrep: terraform.aws.security.aws-lambda-environment-unencrypted" in (
        API / "lambda.tf"
    ).read_text(encoding="utf-8")
    assert "xray" not in lambda_code.lower() or "Active" in lambda_code


def test_gateway_errors_expose_the_correlation_id_and_retry_after_to_the_app() -> None:
    code = (API / "api.tf").read_text(encoding="utf-8")
    for name in ("client_error", "server_error"):
        start = code.index(f'resource "aws_api_gateway_gateway_response" "{name}"')
        block = code[start : code.index("\n}\n", start)]
        assert "response_parameters = local.gateway_error_headers" in block, name
    headers = code[code.index("gateway_error_headers = merge(") :]
    headers = headers[: headers.index("\n  )\n")]
    correlation = r'"gatewayresponse\.header\.X-Correlation-Id"\s+= "context\.requestId"'
    assert re.search(correlation, headers)
    assert "'X-Correlation-Id, Retry-After'" in headers
    allow_origin = (
        '"gatewayresponse.header.Access-Control-Allow-Origin"   = "\'${var.allowed_origin}\'"'
    )
    assert allow_origin in headers


def test_gateway_errors_send_hsts_and_nosniff_even_without_an_app_origin() -> None:
    code = (API / "api.tf").read_text(encoding="utf-8")
    headers = code[code.index("gateway_error_headers = merge(") :]
    always = headers[: headers.index("local.cors_enabled")]
    hsts = "\"'max-age=63072000; includeSubDomains'\""
    assert f'"gatewayresponse.header.Strict-Transport-Security" = {hsts}' in always
    assert '"gatewayresponse.header.X-Content-Type-Options"    = "\'nosniff\'"' in always


def test_the_api_requires_tls_1_2_and_redeploys_when_the_policy_changes() -> None:
    # AWS does not move an existing API from TLS_1_0 to the legacy TLS_1_2 policy.
    apis = _resources("aws_api_gateway_rest_api")
    assert len(apis) == 1
    api = apis[0][1]
    policy = r'^\s+security_policy\s+=\s+"SecurityPolicy_TLS13_1_2_PFS_PQ_2025_09"$'
    assert re.search(policy, api, re.MULTILINE)
    assert re.search(r'^\s+endpoint_access_mode\s+=\s+"BASIC"$', api, re.MULTILINE)
    # A policy change takes about 15 minutes; the provider's default wait is 3.
    assert re.search(r'timeouts\s*{\s*update\s*=\s*"30m"', api)
    deployment = _resources("aws_api_gateway_deployment")[0][1]
    assert "aws_api_gateway_rest_api.this.security_policy" in deployment
    assert "aws_api_gateway_rest_api.this.endpoint_access_mode" in deployment


def test_the_cors_preflight_sends_hsts_and_nosniff() -> None:
    for rtype in ("aws_api_gateway_method_response", "aws_api_gateway_integration_response"):
        (block,) = [b for n, b in _resources(rtype) if n == "options"]
        assert "method.response.header.Strict-Transport-Security" in block
        assert "method.response.header.X-Content-Type-Options" in block


# ---------------------------------------------------------------------------
# DELETE /assessments/{assessment_id} (G-DATA-6)


def test_assessment_delete_reads_and_deletes_one_item_and_deletes_objects_only() -> None:
    assert _allowed_actions("assessment_delete") == {
        "xray:PutTelemetryRecords",
        "xray:PutTraceSegments",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "dynamodb:GetItem",
        "dynamodb:DeleteItem",
        "kms:Decrypt",
        "kms:DescribeKey",
        "s3:DeleteObject",
    }
    assert _statement_actions("assessment_delete", "UseTableKeyThroughDynamoDb") == {
        "kms:Decrypt",
        "kms:DescribeKey",
    }
    document = _document("assessment_delete")
    deleting = next(s for s in _statements(document) if '"DeleteAssessmentObjects"' in s)
    resources = re.search(r"resources\s*=\s*\[(.*?)\]", deleting, re.DOTALL)
    assert resources
    assert {r.strip() for r in resources.group(1).split(",") if r.strip()} == {
        "local.upload_incoming_objects_arn",
        "local.reports_results_objects_arn",
    }
    # No data key, no queue, no listing, no version-specific delete.
    assert "var.data_kms_key_arn" not in document
    assert "aws_sqs_queue" not in document
    assert "s3:ListBucket" not in document
    assert "s3:DeleteObjectVersion" not in document


def test_delete_route_is_a_delete_on_the_assessment_resource_with_cors_for_it() -> None:
    code = re.sub(r"\s+", " ", _code())
    route = re.search(r"assessment_delete = \{ (function.*?)\}", code)
    assert route
    assert 'method = "DELETE"' in route.group(1)
    assert "resource_id = aws_api_gateway_resource.assessment.id" in route.group(1)
    assert 'path_parameters = ["assessment_id"]' in route.group(1)
    assert 'function = "assessment_delete"' in route.group(1)
    cors = re.search(
        r"assessment = \{ resource_id = aws_api_gateway_resource.assessment.id(.*?)\}", code
    )
    assert cors
    assert 'methods = "GET,DELETE,OPTIONS"' in cors.group(1)
    # DELETE is allowed on one assessment and on one connection only.
    assert code.count("DELETE,") == 2


# ---------------------------------------------------------------------------
# GET /assessments (the history list)


def _route(key: str) -> dict[str, str]:
    """The settings of one entry of `local.api_routes`."""
    code = _code()
    start = re.search(r"^\s*api_routes\s*=\s*\{", code, re.MULTILINE)
    assert start
    routes = code[start.end() - 1 : _block_end(code, start.end() - 1)]
    match = re.search(rf"^\s*{key}\s*=\s*\{{", routes, re.MULTILINE)
    assert match, key
    entry = routes[match.end() - 1 : _block_end(routes, match.end() - 1)]
    return dict(re.findall(r"^\s*(\w+)\s*=\s*(.+?)\s*$", entry, re.MULTILINE))


def test_assessment_list_can_only_query_the_table() -> None:
    assert _allowed_actions("assessment_list") == {
        "xray:PutTelemetryRecords",
        "xray:PutTraceSegments",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "dynamodb:Query",
        "kms:Decrypt",
        "kms:DescribeKey",
    }
    resources = {}
    for statement in _statements(_document("assessment_list")):
        sid = re.search(r'sid\s*=\s*"(\w+)"', statement)
        found = re.search(r"resources\s*=\s*\[(.*)\]", statement)
        assert sid and found
        resources[sid.group(1)] = found.group(1)
    # The table itself, not an index; no bucket, no data key, no queue.
    assert resources == {
        "WriteXRayTraces": '"*"',
        "WriteOwnLogs": '"${aws_cloudwatch_log_group.function["assessment_list"].arn}:*"',
        "QueryAssessmentItems": "var.table_arn",
        "UseTableKeyThroughDynamoDb": "var.table_kms_key_arn",
    }
    assert "assessment_list   = data.aws_iam_policy_document.assessment_list.json" in _code()


def test_the_list_route_is_an_authorised_get_without_parameters() -> None:
    assert _route("assessment_list") == {
        "function": '"assessment_list"',
        "method": '"GET"',
        "path": '"/assessments"',
        "resource_id": "aws_api_gateway_resource.assessments.id",
        "model": "null",
        "path_parameters": "[]",
    }
    # Every route goes through the one method resource, which carries the authorizer and the
    # validator (test_every_method_requires_authorization_and_validation).
    methods = dict(_resources("aws_api_gateway_method"))
    assert set(methods) == {"api", "options"}
    assert re.search(r"for_each\s*=\s*local\.api_routes", methods["api"])
    assert re.search(r"authorizer_id\s*=\s*aws_api_gateway_authorizer\.cognito\.id", methods["api"])
    # Stage throttling covers every method.
    settings = _resources("aws_api_gateway_method_settings")[0][1]
    assert re.search(r'method_path\s*=\s*"\*/\*"', settings)


def test_the_list_resource_answers_a_cors_preflight_for_get_only() -> None:
    assert (
        "assessments = { resource_id = aws_api_gateway_resource.assessments.id "
        'methods = "GET,OPTIONS" }'
    ) in re.sub(r"\s+", " ", _code())


def test_the_deployment_trigger_covers_the_list_route() -> None:
    body = _resources("aws_api_gateway_deployment")[0][1]
    triggers = body[body.index("triggers") :]
    assert "aws_api_gateway_resource.assessments," in triggers
    # Loops over the whole for_each resources, so a new route or preflight cannot be missed.
    for collection in (
        "aws_api_gateway_method.api",
        "aws_api_gateway_integration.api",
        "aws_api_gateway_method.options",
        "aws_api_gateway_integration.options",
        "aws_api_gateway_method_response.options",
        "aws_api_gateway_integration_response.options",
    ):
        assert re.search(rf"for \w in {re.escape(collection)} :", triggers), collection


BOUNDARY = INFRA / "bootstrap" / "boundary.tf"
# Actions a function policy grants that the permissions boundary does not allow yet. Each entry
# needs a bootstrap change (a human apply); until then the action is denied at runtime.
KNOWN_BOUNDARY_GAPS: dict[str, set[str]] = {}


def _boundary_allowed_actions() -> set[str]:
    text = _strip_comments(BOUNDARY.read_text(encoding="utf-8"))
    match = re.search(r'data "aws_iam_policy_document" "boundary" \{', text)
    assert match
    open_index = match.end() - 1
    document = text[open_index : _block_end(text, open_index)]
    actions: set[str] = set()
    for statement in _nested(document, "statement"):
        if re.search(r'effect\s*=\s*"Deny"', statement):
            continue
        for found in re.finditer(r"actions\s*=\s*\[(.*?)\]", statement, re.DOTALL):
            actions |= set(re.findall(r'"([^"]+)"', found.group(1)))
    return actions


def test_function_actions_are_within_the_boundary_except_known_gaps() -> None:
    boundary = _boundary_allowed_actions()
    for name in sorted(EXPECTED_FUNCTIONS):
        outside = _allowed_actions(name) - boundary
        assert outside == KNOWN_BOUNDARY_GAPS.get(name, set()), name


def test_known_boundary_gaps_are_still_gaps() -> None:
    """Fails once bootstrap allows the action: then remove the entry and the iam.tf note."""
    boundary = _boundary_allowed_actions()
    for name, actions in KNOWN_BOUNDARY_GAPS.items():
        assert not actions & boundary, name


def test_the_connections_function_manages_items_and_queues_work_only() -> None:
    assert _allowed_actions("connections") == {
        "xray:PutTelemetryRecords",
        "xray:PutTraceSegments",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "dynamodb:DeleteItem",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:Query",
        "dynamodb:UpdateItem",
        "kms:Decrypt",
        "kms:DescribeKey",
        "kms:GenerateDataKey",
        "sqs:SendMessage",
    }
    document = _document("connections")
    assert '"TENANT#*"' in document
    for other in ("sts:", "s3", "aws_sqs_queue.dlq", "data_kms_key"):
        assert other not in document, other


def test_the_connection_routes() -> None:
    expected = {
        "connection_create": ("POST", "connections", "[]"),
        "connection_list": ("GET", "connections", "[]"),
        "connection_delete": ("DELETE", "connection", '["connection_id"]'),
        "connection_test": ("POST", "connection_test", '["connection_id"]'),
        "connection_read": ("POST", "connection_assessments", '["connection_id"]'),
    }
    for name, (method, resource, parameters) in expected.items():
        route = _route(name)
        assert route["function"] == '"connections"'
        assert route["method"] == f'"{method}"'
        assert route["resource_id"] == f"aws_api_gateway_resource.{resource}.id"
        assert route["path_parameters"] == parameters
    triggers = _resources("aws_api_gateway_deployment")[0][1]
    for resource in ("connections", "connection", "connection_test", "connection_assessments"):
        assert re.search(rf"aws_api_gateway_resource\.{resource}[,\]]", triggers), resource
    assert "aws_api_gateway_model.connection_request.schema]" in triggers
    code = re.sub(r"\s+", " ", _code())
    assert 'methods = "GET,POST,OPTIONS"' in code
    assert 'methods = "DELETE,OPTIONS"' in code


# The functions that sign in to customers' accounts (reader.tf).


def test_the_account_functions_run_as_the_bootstrap_role() -> None:
    body = dict(_resources("aws_lambda_function"))["account"]
    assert re.search(r"role\s*=\s*var\.account_reader_role_arn\n", body)
    dev = (DEV / "main.tf").read_text(encoding="utf-8")
    assert ':role/${var.project_prefix}-account-reader-dev"' in dev
    # The pipeline has no iam:GetRole on it, so a data source would fail every plan.
    assert 'data "aws_iam_role"' not in dev + _code()
    # What it may do is changed only in infra/bootstrap.
    assert "account_reader_role" not in "".join(b for _, b in _resources("aws_iam_role_policy"))


def test_the_names_are_the_ones_in_the_role_policy() -> None:
    code = _code()
    policy = (INFRA / "bootstrap" / "account_reader_role.tf").read_text(encoding="utf-8")
    for key in ("account_reader", "connection_test"):
        assert re.search(rf"^    {key} = \{{", code, re.MULTILINE)
        assert f"/aws/lambda/${{local.dev_prefix}}-{key.replace('_', '-')}:*" in policy
    for queue in ("account-reads", "connection-tests"):
        assert f'name = "{queue}"' in code
        assert f'${{local.dev_prefix}}-{queue}"' in policy


def test_the_times_of_a_reading_fit_into_each_other() -> None:
    code = _strip_comments((API / "reader.tf").read_text(encoding="utf-8"))
    timeouts = [int(n) for n in re.findall(r"^      timeout     = (\d+)$", code, re.MULTILINE)]
    hidden = dict(re.findall(r'name = "([a-z-]+)", visibility_timeout_seconds = (\d+)', code))
    reading, test = timeouts
    session = account_access.SESSION_SECONDS
    assert account_reading.COLLECT_SECONDS + account_reading.FINISH_SECONDS < reading < session
    # A second delivery comes only when the first one must be over, and finds that it is.
    assert reading < account_reading.STARTED_LONG_AGO_SECONDS < int(hidden["account-reads"])
    assert test < int(hidden["connection-tests"])


def test_two_readings_at_once_and_one_message_each() -> None:
    body = dict(_resources("aws_lambda_event_source_mapping"))["account"]
    assert re.search(r"maximum_concurrency\s*=\s*2\n", body)
    assert re.search(r"batch_size\s*=\s*1\n", body)
    assert "ReportBatchItemFailures" in body


def test_only_the_connections_function_sends_to_the_account_queues() -> None:
    senders = [
        name
        for _, name, body in _blocks("data", "aws_iam_policy_document")
        if "aws_sqs_queue.account" in body and "sqs:SendMessage" in body
    ]
    assert senders == ["connections"]
    assert 'if each.key == "connections"' in _code()
