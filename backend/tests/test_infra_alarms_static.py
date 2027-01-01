"""Static guards on infra/modules/alarms, which need no terraform binary."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from migrateiq.common.tenancy import VIOLATION_EVENT
from migrateiq.services.account_reading import REFUSED_EVENT as CONNECTION_REFUSED_EVENT
from migrateiq.services.models import REJECTED_EVENT, VERSION_UNAVAILABLE_EVENT
from migrateiq.services.pricing_source import EXPIRING_EVENT, REFUSED_EVENT

INFRA = Path(__file__).resolve().parents[2] / "infra"
ALARMS = INFRA / "modules" / "alarms"


def _code(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith(("#", "//")))


def _module_code() -> str:
    return "\n".join(_code(p) for p in sorted(ALARMS.glob("*.tf")))


def _block(code: str, header: str) -> str:
    """Text of the top-level block that starts at `header`, up to the next top-level close."""
    start = code.index(header)
    end = code.index("\n}\n", start)
    return code[start:end]


def test_module_exists() -> None:
    assert (ALARMS / "main.tf").is_file()


def test_topic_is_encrypted_with_a_customer_managed_key() -> None:
    topic = _block(_module_code(), 'resource "aws_sns_topic" "alarms"')
    assert re.search(r"kms_master_key_id\s*=\s*aws_kms_key\.alarms\.arn", topic)
    assert not re.search(r"alias/aws/sns", _module_code())


def test_key_rotates_and_has_alias_in_project_pattern() -> None:
    code = _module_code()
    key = _block(code, 'resource "aws_kms_key" "alarms"')
    assert re.search(r"enable_key_rotation\s*=\s*true", key)
    assert re.search(r'name\s*=\s*"alias/\$\{var\.name_prefix\}-alarms"', code)


def test_key_policy_has_no_wildcard_principal_and_no_kms_star() -> None:
    policy = _block(_module_code(), 'data "aws_iam_policy_document" "key"')
    assert not re.search(r'identifiers\s*=\s*\[[^\]]*"\*"', policy)
    assert not re.search(r'type\s*=\s*"AWS"\s*\n\s*identifiers\s*=\s*\["\*"\]', policy)
    assert not re.search(r'"kms:\*"', policy)
    assert "cloudwatch.amazonaws.com" in policy
    assert "aws:SourceAccount" in policy


def test_topic_policy_has_tls_deny_and_source_conditions() -> None:
    policy = _block(_module_code(), 'data "aws_iam_policy_document" "topic"')
    assert "aws:SecureTransport" in policy
    assert re.search(r'effect\s*=\s*"Deny"', policy)
    assert policy.count("aws:SourceAccount") >= 1
    assert "aws:SourceArn" in policy
    assert not re.search(r'identifiers\s*=\s*\["\*"\]', policy.split('effect = "Deny"')[0])
    assert re.search(r"resource\s+\"aws_sns_topic_policy\"", _module_code())


def test_subscription_exists_only_for_a_non_empty_email() -> None:
    code = _module_code()
    sub = _block(code, 'resource "aws_sns_topic_subscription" "email"')
    assert re.search(r"count\s*=.*alarm_email", sub)
    assert re.search(r'protocol\s*=\s*"email"', sub)
    var = _block(code, 'variable "alarm_email"')
    assert re.search(r'default\s*=\s*""', var)


def test_no_email_literal_anywhere_in_infra() -> None:
    email = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}")
    for path in INFRA.rglob("*"):
        if (
            path.is_file()
            and ".terraform" not in path.parts
            and path.suffix in {".tf", ".md", ".json", ".tfvars", ".sh"}
        ):
            assert not email.search(path.read_text(encoding="utf-8")), path


def test_metric_filter_matches_the_backend_event_exactly() -> None:
    code = _module_code()
    block = _block(code, 'resource "aws_cloudwatch_log_metric_filter" "tenant_isolation"')
    pattern = re.search(r"^\s*pattern\s*=.*$", block, re.MULTILINE)
    assert pattern is not None
    assert re.search(rf'\$\.message\s*=\s*\\"{VIOLATION_EVENT}\\"', pattern.group(0))


def test_filters_take_log_group_names_from_api_module_outputs() -> None:
    code = _module_code()
    assert re.search(
        r"log_group_name\s*=\s*var\.api_access_log_group_name",
        _block(code, 'resource "aws_cloudwatch_log_metric_filter" "api_throttled"'),
    )
    assert re.search(
        r"log_group_name\s*=\s*var\.function_log_group_names\[each\.key\]",
        _block(code, 'resource "aws_cloudwatch_log_metric_filter" "tenant_isolation"'),
    )
    out = _code(INFRA / "modules" / "api" / "outputs.tf")
    assert "aws_cloudwatch_log_group.api_access.name" in out
    assert "aws_cloudwatch_log_group.function" in out
    main = _code(INFRA / "envs" / "dev" / "main.tf")
    assert "module.api[0].access_log_group_name" in main
    assert "module.api[0].function_log_group_names" in main
    assert "depends_on = [module.api" not in main


def test_waf_rate_limit_alarm_uses_the_rule_metric_name() -> None:
    waf = _code(INFRA / "modules" / "api" / "waf.tf")
    assert 'metric_name                = "${var.name_prefix}-api-rate-limit"' in waf
    block = _block(_module_code(), 'resource "aws_cloudwatch_metric_alarm" "waf_rate_limit"')
    assert "AWS/WAFV2" in block and "BlockedRequests" in block
    assert '"${var.name_prefix}-api-rate-limit"' in block
    assert re.search(r"for_each\s*=\s*local\.api_on", block)
    assert "WAF rate limit" not in _block(
        _module_code(), 'resource "aws_cloudwatch_metric_alarm" "api_throttled"'
    )


def test_no_eventbridge_grants() -> None:
    assert "events.amazonaws.com" not in _module_code()


# SNS topic policies accept only these actions. SetTopicAttributes rejects a
# policy that names any other action, including the wildcard "sns:*", with
# "Policy statement action out of service scope", which failed the first dev
# deploy. The TLS deny lists all of them so it still covers every request.
TOPIC_POLICY_ACTIONS = {
    "sns:AddPermission",
    "sns:DeleteTopic",
    "sns:GetTopicAttributes",
    "sns:ListSubscriptionsByTopic",
    "sns:Publish",
    "sns:RemovePermission",
    "sns:SetTopicAttributes",
    "sns:Subscribe",
}


def _statement_actions(policy: str) -> list[set[str]]:
    blocks = re.findall(r"actions\s*=\s*\[([^\]]*)\]", policy)
    return [set(re.findall(r'"([^"]+)"', b)) for b in blocks]


def test_tls_deny_covers_every_topic_policy_action() -> None:
    policy = _block(_module_code(), 'data "aws_iam_policy_document" "topic"')
    deny = policy[policy.index("DenyInsecureTransport") :]
    assert _statement_actions(deny)[0] == TOPIC_POLICY_ACTIONS


def test_topic_policy_uses_no_wildcard_or_out_of_scope_action() -> None:
    policy = _block(_module_code(), 'data "aws_iam_policy_document" "topic"')
    statements = _statement_actions(policy)
    assert statements
    for actions in statements:
        assert actions
        assert not any("*" in action for action in actions)
        assert actions <= TOPIC_POLICY_ACTIONS


def test_every_alarm_notifies_the_topic_and_missing_data_is_not_breaching() -> None:
    code = _module_code()
    alarms = re.findall(r'resource "aws_cloudwatch_metric_alarm" "(\w+)"', code)
    assert len(alarms) >= 6
    for name in alarms:
        block = _block(code, f'resource "aws_cloudwatch_metric_alarm" "{name}"')
        assert re.search(r"alarm_actions\s*=\s*local\.alarm_actions", block), name
        assert re.search(r'treat_missing_data\s*=\s*"notBreaching"', block), name
        assert re.search(r'alarm_name\s*=\s*"\$\{var\.name_prefix\}-', block), name


def test_alarm_coverage() -> None:
    code = _module_code()
    for needle in ("5XXError", "Throttles", "Errors", "ApproximateNumberOfMessagesVisible"):
        assert needle in code, needle


@pytest.mark.parametrize(
    ("key", "metric", "threshold", "dimensions"),
    [
        ("api_requests", "Count", 20000, {"ApiName", "Stage"}),
        ("sign_ups", "SignUpSuccesses", 10, {"UserPool", "UserPoolClient"}),
        ("sign_in_failures", "SignInSuccesses", 30, {"UserPool", "UserPoolClient"}),
        ("sign_in_risk", "Risk", 5, {"Operation", "UserPoolId"}),
    ],
)
def test_alarms_on_abuse(key: str, metric: str, threshold: int, dimensions: set[str]) -> None:
    block = _block(_module_code(), f'resource "aws_cloudwatch_metric_alarm" "{key}"')
    assert _setting(block, "metric_name") == f'"{metric}"'
    assert _setting(block, "threshold") == str(threshold)
    assert _setting(block, "period") == "3600"
    inside = re.search(r"dimensions = \{([^}]*)\}", block)
    assert inside and set(re.findall(r"^\s*(\w+)\s*=", inside.group(1), re.M)) == dimensions
    assert f"aws_cloudwatch_metric_alarm.{key}" in _code(ALARMS / "outputs.tf")
    suffix = key.replace("_", "-")
    assert _setting(block, "alarm_name") == f'"${{var.name_prefix}}-{suffix}"'
    assert f"`-{suffix}`" in (INFRA.parent / "docs" / "alarms.md").read_text("utf-8")


def test_failed_sign_ins_are_the_tries_less_the_good_ones() -> None:
    block = _block(_module_code(), 'resource "aws_cloudwatch_metric_alarm" "sign_in_failures"')
    assert '"tries - good"' in block
    assert '{ tries = "SampleCount", good = "Sum" }' in block


def test_no_hardcoded_account_ids_or_key_arns() -> None:
    code = _module_code()
    assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", code)
    assert not re.search(r"arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]*:key/", code)


def test_scan_alarm_topic_is_wired_in_dev() -> None:
    main = _code(INFRA / "envs" / "dev" / "main.tf")
    assert re.search(r"alarm_topic_arn\s*=\s*module\.alarms\.topic_arn", main)
    assert re.search(r'module "alarms"', main)


# --- Log event alarms (FTR gaps G-LOG-6 and G-PRC-3) ---------------------------
#
# resource key, backend event, metric name, alarm name suffix, period, threshold
LOG_EVENT_ALARMS = [
    ("tenant_isolation", VIOLATION_EVENT, "TenantIsolationViolation",
     "tenant-isolation-violation", 60, 1),
    ("object_version_unavailable", VERSION_UNAVAILABLE_EVENT, "ObjectVersionUnavailable",
     "object-version-unavailable", 300, 1),
    ("assessment_rejected", REJECTED_EVENT, "AssessmentRejected",
     "assessment-rejected", 3600, 5),
    ("connection_refused", CONNECTION_REFUSED_EVENT, "ConnectionRefused",
     "connection-refused", 3600, 5),
    ("price_snapshot_expiring", EXPIRING_EVENT, "PriceSnapshotExpiring",
     "price-snapshot-expiring", 86400, 1),
    ("price_snapshot_refused", REFUSED_EVENT, "PriceSnapshotRefused",
     "price-snapshot-refused", 300, 1),
]  # fmt: skip


def _setting(block: str, name: str) -> str:
    match = re.search(rf"^\s*{name}\s*=\s*(.+)$", block, re.MULTILINE)
    assert match is not None, name
    return match.group(1).strip()


@pytest.mark.parametrize(
    ("key", "event", "metric", "suffix", "period", "threshold"), LOG_EVENT_ALARMS
)
def test_log_event_filter_matches_the_backend_event_on_every_function_log_group(
    key: str, event: str, metric: str, suffix: str, period: int, threshold: int
) -> None:
    block = _block(_module_code(), f'resource "aws_cloudwatch_log_metric_filter" "{key}"')
    assert _setting(block, "pattern") == f'"{{ $.message = \\"{event}\\" }}"'
    assert _setting(block, "for_each") == "local.filtered_functions"
    assert _setting(block, "log_group_name") == "var.function_log_group_names[each.key]"
    assert _setting(block, "name").startswith('"${var.name_prefix}-${replace(each.key, "_", "-")}-')
    assert _setting(block, "namespace") == "local.metric_namespace"
    assert re.search(rf'^\s*name\s*=\s*"{metric}"$', block, re.MULTILINE), metric
    assert _setting(block, "value") == '"1"'
    assert _setting(block, "default_value") == '"0"'


@pytest.mark.parametrize(
    ("key", "event", "metric", "suffix", "period", "threshold"), LOG_EVENT_ALARMS
)
def test_log_event_alarm_follows_the_tenant_isolation_pattern(
    key: str, event: str, metric: str, suffix: str, period: int, threshold: int
) -> None:
    block = _block(_module_code(), f'resource "aws_cloudwatch_metric_alarm" "{key}"')
    assert _setting(block, "alarm_name") == f'"${{var.name_prefix}}-{suffix}"'
    assert _setting(block, "for_each") == "local.filters"
    assert _setting(block, "namespace") == "local.metric_namespace"
    assert _setting(block, "metric_name") == f'"{metric}"'
    assert _setting(block, "statistic") == '"Sum"'
    assert _setting(block, "period") == str(period)
    assert _setting(block, "evaluation_periods") == "1"
    assert _setting(block, "threshold") == str(threshold)
    assert _setting(block, "comparison_operator") == '"GreaterThanOrEqualToThreshold"'
    assert _setting(block, "treat_missing_data") == '"notBreaching"'
    assert _setting(block, "alarm_actions") == "local.alarm_actions"
    if key == "price_snapshot_expiring":
        # Daily period: an OK email at every midnight would be noise.
        assert not re.search(r"^\s*ok_actions\s*=", block, re.MULTILINE)
    else:
        assert _setting(block, "ok_actions") == "local.alarm_actions"
    assert _setting(block, "depends_on") == f"[aws_cloudwatch_log_metric_filter.{key}]"
    assert "Silence does not prove health" in _setting(block, "alarm_description")
    # evaluation_periods is 1, so the alarm looks at one period of at most a day.
    assert period <= 86400


@pytest.mark.parametrize(
    ("key", "event", "metric", "suffix", "period", "threshold"), LOG_EVENT_ALARMS
)
def test_log_event_alarm_is_an_output_and_documented(
    key: str, event: str, metric: str, suffix: str, period: int, threshold: int
) -> None:
    out = _code(ALARMS / "outputs.tf")
    assert f"aws_cloudwatch_metric_alarm.{key} : a.alarm_name" in out
    doc = (INFRA.parent / "docs" / "alarms.md").read_text(encoding="utf-8")
    assert f"`-{suffix}`" in doc
    assert f"`{event}`" in doc


def test_alarm_names_fit_the_apply_role_and_topic_policy_pattern() -> None:
    # The apply role may manage alarms named migrateiq-dev-* only (dev_alarm_arn in
    # infra/bootstrap/apply_modules.tf) and the topic accepts publishes only from those.
    bootstrap = _code(INFRA / "bootstrap" / "apply_modules.tf")
    assert re.search(r"dev_alarm_arn\s*=.*:alarm:\$\{local\.dev_prefix\}-\*\"", bootstrap)
    assert "log-group:/aws/lambda/${local.dev_prefix}-*" in bootstrap
    assert '"logs:PutMetricFilter"' in bootstrap
    assert '"cloudwatch:PutMetricAlarm"' in bootstrap
    names = re.findall(r'alarm_name\s*=\s*"([^"]+)"', _module_code())
    assert names and all(n.startswith("${var.name_prefix}-") for n in names)


def test_no_new_kms_key_beyond_the_topic_key() -> None:
    # Owner constraint: alarms reuse the topic key; no additional customer managed key.
    assert re.findall(r'resource "aws_kms_key" "(\w+)"', _module_code()) == ["alarms"]


def test_a_limit_of_our_own_is_not_an_api_gateway_throttle() -> None:
    """The backend answers 429 limit_reached to a tenant who used up the tests of an hour."""
    main = (INFRA / "modules" / "alarms" / "main.tf").read_text(encoding="utf-8")
    assert '($.status = \\"429\\") && ($.errorType != \\"-\\")' in main
    api = (INFRA / "modules" / "api" / "api.tf").read_text(encoding="utf-8")
    assert re.search(r'errorType\s*= "\$context\.error\.responseType"', api)
