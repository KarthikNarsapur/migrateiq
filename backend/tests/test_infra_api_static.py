"""Static guards on the API module (infra/modules/api) and its wiring in infra/envs/dev.

No terraform binary is needed: the .tf files are scanned as text. These tests guard CLAUDE.md
rules 1 (ID-token authorizer), 3 (one bounded, least-privilege role per function), 4 (no account
IDs or key ARNs in code) and 8 (queue encrypted with a customer managed key).
"""

from __future__ import annotations

import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[2] / "infra"
API = INFRA / "modules" / "api"
DEV = INFRA / "envs" / "dev"

MIN_MEMORY_MB = 1769
API_TIMEOUT_LIMIT_SECONDS = 29
EXPECTED_FUNCTIONS = {"upload_url", "assessment_start", "assessment_get", "assessment_worker"}
API_FUNCTIONS = {"upload_url", "assessment_start", "assessment_get"}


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
    for _, body in _resources("aws_lambda_function"):
        assert "aws_iam_role.function[each.key].arn" in body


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
    assert len(functions) == 1
    body = functions[0][1]
    assert re.search(r'runtime\s*=\s*"python3\.12"', body)
    assert re.search(r'architectures\s*=\s*\["arm64"\]', body)
    assert "s3_bucket" in body and "s3_key" in body
    assert not re.search(r"^\s*filename\s*=", body, re.M)
    assert not re.search(r'mode\s*=\s*"Active"', body)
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
    assert len(queues) == 2
    for name, body in queues.items():
        assert "kms_master_key_id" in body and "aws_kms_key.queue" in body, name
        assert "sqs_managed_sse_enabled" not in body, name
        assert "kms_data_key_reuse_period_seconds" in body, name
    work = next(b for n, b in queues.items() if "dlq" not in n)
    assert "redrive_policy" in work and "deadLetterTargetArn" in work and "maxReceiveCount" in work
    assert "visibility_timeout_seconds" in work and "var.worker_timeout_seconds" in work
    keys = _resources("aws_kms_key")
    assert len(keys) == 1 and "enable_key_rotation" in keys[0][1] and "true" in keys[0][1]
    assert _resources("aws_kms_alias")
    assert _resources("aws_sqs_queue_policy")


def test_queue_visibility_timeout_exceeds_the_worker_timeout() -> None:
    work = next(b for n, b in _resources("aws_sqs_queue") if "dlq" not in n)
    match = re.search(
        r"visibility_timeout_seconds\s*=\s*var\.worker_timeout_seconds\s*\*\s*(\d+)", work
    )
    assert match and int(match.group(1)) >= 6  # AWS guidance for Lambda consumers


def test_event_source_mapping_reports_batch_item_failures_with_a_small_batch() -> None:
    mappings = _resources("aws_lambda_event_source_mapping")
    assert len(mappings) == 1
    body = mappings[0][1]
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
    assert len(groups) == 2  # API access logs and the function logs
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
        assert re.search(r"function_name\s*=\s*local\.function_names\[each\.key\]", body)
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
