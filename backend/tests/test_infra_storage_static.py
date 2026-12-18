"""Static guards on the storage module's lifecycle rules (T2-7), which need no terraform binary.

S3 lifecycle is the backstop that removes abandoned uploads and results whose assessment is gone.
Results must never expire before the application's retention, or a customer would see a 410 for
an assessment that should still be readable.
"""

from __future__ import annotations

import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[2] / "infra"
STORAGE = INFRA / "modules" / "storage"
API = INFRA / "modules" / "api"
DEV = INFRA / "envs" / "dev" / "main.tf"


def _code(path: Path) -> str:
    """The file without comment lines, so comments may name what is forbidden."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith(("#", "//")))


def _span(code: str, header: str, pos: int = 0) -> tuple[int, int] | None:
    """Start and end of the body of the first block at or after pos whose header matches."""
    match = re.compile(header + r"\s*\{", re.MULTILINE).search(code, pos)
    if match is None:
        return None
    depth = 1
    for index in range(match.end(), len(code)):
        if code[index] == "{":
            depth += 1
        elif code[index] == "}":
            depth -= 1
            if depth == 0:
                return match.end(), index
    raise AssertionError(f"unbalanced block: {header}")


def _block(code: str, header: str) -> str:
    span = _span(code, header)
    assert span, header
    return code[span[0] : span[1]]


def _blocks(code: str, header: str) -> list[str]:
    bodies, pos = [], 0
    while (span := _span(code, header, pos)) is not None:
        bodies.append(code[span[0] : span[1]])
        pos = span[1] + 1
    return bodies


def _default(module: Path, name: str) -> int:
    body = _block(_code(module / "variables.tf"), rf'variable\s+"{name}"')
    match = re.search(r"^\s*default\s*=\s*(\d+)\s*$", body, re.MULTILINE)
    assert match, name
    return int(match.group(1))


def _local_bucket(name: str) -> str:
    locals_body = _block(_code(STORAGE / "main.tf"), r"^locals")
    return _block(locals_body, rf"\b{name}\s*=")


def _data_lifecycle() -> str:
    return _block(
        _code(STORAGE / "main.tf"),
        r'resource\s+"aws_s3_bucket_lifecycle_configuration"\s+"data"',
    )


def _rules(lifecycle: str) -> list[str]:
    return _blocks(lifecycle, r"^\s*rule")


def test_every_data_bucket_lifecycle_is_enabled_and_aborts_multipart_uploads() -> None:
    rules = _rules(_data_lifecycle())
    assert len(rules) == 3
    assert all(re.search(r'status\s*=\s*"Enabled"', rule) for rule in rules)
    bucket_wide = [rule for rule in rules if re.search(r"filter\s*\{\s*\}", rule)]
    assert any(
        re.search(r"abort_incomplete_multipart_upload\s*\{\s*days_after_initiation\s*=\s*1\s*\}", r)
        for r in bucket_wide
    )
    assert any(re.search(r"expired_object_delete_marker\s*=\s*true", r) for r in bucket_wide)
    assert any("noncurrent_version_expiration" in r for r in bucket_wide)


def test_prefix_rule_uses_the_per_bucket_prefix_and_days() -> None:
    rules = _rules(_data_lifecycle())
    prefixed = [rule for rule in rules if "each.value.prefix_rule_id" in rule]
    assert len(prefixed) == 1
    assert re.search(r"prefix\s*=\s*each\.value\.prefix\s*$", prefixed[0], re.MULTILINE)
    assert re.search(r"days\s*=\s*each\.value\.prefix_expiration_days", prefixed[0])


def test_uploads_expire_under_incoming() -> None:
    uploads = _local_bucket("uploads")
    assert re.search(r'prefix\s*=\s*"incoming/"', uploads)
    assert re.search(r"prefix_expiration_days\s*=\s*var\.uploads_incoming_expiration_days", uploads)
    assert re.search(
        r"noncurrent_expiration_days\s*=\s*var\.uploads_noncurrent_expiration_days", uploads
    )


def _dev_local(name: str) -> int:
    body = _block(_code(DEV), r"^locals")
    match = re.search(rf"^\s*{name}\s*=\s*(\d+)\s*$", body, re.MULTILINE)
    assert match, name
    return int(match.group(1))


def test_upload_expiry_covers_twice_the_pending_window_and_the_queue_retention() -> None:
    """An upload can be needed for two pending windows: UPLOAD_PENDING, then again QUEUED."""
    incoming_days = _default(STORAGE, "uploads_incoming_expiration_days")
    queue_days = _default(API, "queue_message_retention_seconds") / 86400
    for pending_minutes in (
        _default(API, "pending_max_age_minutes"),
        _dev_local("pending_max_age_minutes"),
    ):
        assert incoming_days * 1440 >= 2 * pending_minutes
    assert incoming_days > queue_days
    assert incoming_days <= _default(STORAGE, "uploads_expiration_days")


def test_upload_noncurrent_versions_expire_within_days() -> None:
    assert 1 <= _default(STORAGE, "uploads_noncurrent_expiration_days") <= 7


def test_results_expire_under_results_after_retention_plus_margin() -> None:
    reports = _local_bucket("reports")
    assert re.search(r'prefix\s*=\s*"results/"', reports)
    assert re.search(
        r"prefix_expiration_days\s*=\s*var\.results_retention_days\s*\+\s*"
        r"var\.results_expiry_margin_days",
        reports,
    )


def test_results_expiry_is_at_least_the_application_retention() -> None:
    retention = _default(STORAGE, "results_retention_days")
    margin = _default(STORAGE, "results_expiry_margin_days")
    assert margin >= 1
    for app_retention in (_default(API, "retention_days"), _dev_local("retention_days")):
        assert retention == app_retention
        assert retention + margin > app_retention
    assert retention + margin <= _default(STORAGE, "reports_expiration_days")


def test_noncurrent_versions_expire_after_one_day_on_both_data_buckets() -> None:
    assert _default(STORAGE, "uploads_noncurrent_expiration_days") == 1
    assert _default(STORAGE, "reports_noncurrent_expiration_days") == 1


def test_dev_passes_one_retention_value_to_storage_and_api() -> None:
    code = _code(DEV)
    assert _dev_local("retention_days") >= 1
    storage = _block(code, r'module\s+"storage"')
    api = _block(code, r'module\s+"api"')
    assert re.search(
        r"^\s*results_retention_days\s*=\s*local\.retention_days\s*$", storage, re.MULTILINE
    )
    assert re.search(r"^\s*retention_days\s*=\s*local\.retention_days\s*$", api, re.MULTILINE)
    assert re.search(
        r"^\s*pending_max_age_minutes\s*=\s*local\.pending_max_age_minutes\s*$",
        api,
        re.MULTILINE,
    )


def test_data_bucket_policy_denies_non_tls_and_tls_below_1_2() -> None:
    policy = _block(_code(STORAGE / "main.tf"), r'data\s+"aws_iam_policy_document"\s+"data_bucket"')
    insecure = _block(policy, r'statement(?=\s*\{\s*sid\s*=\s*"DenyInsecureTransport")')
    assert 'effect = "Deny"' in insecure.replace("    ", " ")
    assert re.search(
        r'variable\s*=\s*"aws:SecureTransport"\s*\n\s*values\s*=\s*\["false"\]', insecure
    )
    old = _block(policy, r'statement(?=\s*\{\s*sid\s*=\s*"DenyOldTlsVersions")')
    assert re.search(r'test\s*=\s*"NumericLessThan"', old)
    assert re.search(r'variable\s*=\s*"s3:TlsVersion"\s*\n\s*values\s*=\s*\["1\.2"\]', old)
