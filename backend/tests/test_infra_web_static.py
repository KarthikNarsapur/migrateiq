"""Static guards on the web hosting module (infra/modules/web), which need no terraform binary.

They pin CLAUDE.md rules 3, 4, 8 and 10: a private bucket reachable only through CloudFront with
OAC, and the exact security headers.
"""

from __future__ import annotations

import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[2] / "infra"
WEB = INFRA / "modules" / "web"
DEV = INFRA / "envs" / "dev"


def _code(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith(("#", "//"))) + "\n"


def _web_code() -> str:
    return "\n".join(_code(p) for p in sorted(WEB.glob("*.tf")))


def _block(code: str, header: str) -> str:
    """The text of the first top-level block that starts with `header`."""
    start = code.index(header)
    end = code.find("\n}\n", start)
    return code[start : end + 3]


def _csp() -> dict[str, str]:
    code = (WEB / "cloudfront.tf").read_text(encoding="utf-8")
    block = _block(code, "content_security_policy = join(")
    parts = re.findall(r'"([a-z-]+) ([^"]*)"', block)
    return dict(parts)


def test_module_exists_and_is_wired_into_dev() -> None:
    assert (WEB / "main.tf").is_file()
    dev = _code(DEV / "main.tf")
    assert 'module "web"' in dev
    assert re.search(r"aws\.us_east_1\s*=\s*aws\.us_east_1", dev)
    assert 'alias  = "us_east_1"' in _code(DEV / "versions.tf")


def test_bucket_blocks_all_public_access() -> None:
    block = _block(_web_code(), 'resource "aws_s3_bucket_public_access_block" "web"')
    for flag in (
        "block_public_acls",
        "block_public_policy",
        "ignore_public_acls",
        "restrict_public_buckets",
    ):
        assert re.search(rf"{flag}\s*=\s*true", block), flag
    assert "false" not in block


def test_bucket_uses_sse_kms_with_a_customer_managed_key_and_versioning() -> None:
    code = _web_code()
    sse = _block(code, 'resource "aws_s3_bucket_server_side_encryption_configuration" "web"')
    assert '"aws:kms"' in sse
    assert "aws_kms_key.web.arn" in sse
    assert "AES256" not in sse
    assert "enable_key_rotation     = true" in code
    assert 'status = "Enabled"' in _block(code, 'resource "aws_s3_bucket_versioning" "web"')
    assert 'resource "aws_s3_bucket_logging" "web"' in code


def test_bucket_policy_denies_non_tls_and_allows_only_cloudfront_by_source_arn() -> None:
    code = _web_code()
    policy = _block(code, 'data "aws_iam_policy_document" "web_bucket"')
    assert re.search(
        r'variable\s*=\s*"aws:SecureTransport"\s*\n\s*values\s*=\s*\["false"\]', policy
    )
    allow = _block(policy, 'sid    = "AllowCloudFrontReadOnly"')
    assert 'identifiers = ["cloudfront.amazonaws.com"]' in allow
    assert 'variable = "aws:SourceArn"' in allow
    assert "aws_cloudfront_distribution.web.arn" in allow
    assert allow.count("s3:") == 1 and '"s3:GetObject"' in allow
    # The only principal "*" statement is the TLS deny.
    for stmt in re.findall(r"statement \{.*?\n  \}\n", policy, re.DOTALL):
        if re.search(r'identifiers\s*=\s*\["\*"\]', stmt):
            assert 'effect = "Deny"' in stmt, stmt


def test_distribution_uses_oac_not_oai() -> None:
    code = _web_code()
    assert 'resource "aws_cloudfront_origin_access_control" "web"' in code
    assert "origin_access_control_id" in code
    assert "origin_access_identity" not in code
    assert "cloudfront_origin_access_identity" not in code
    assert "s3_origin_config" not in code
    assert re.search(r'signing_behavior\s*=\s*"always"', code)


def test_viewer_policy_tls_and_http_versions() -> None:
    code = _web_code()
    assert 'viewer_protocol_policy     = "redirect-to-https"' in code
    assert "allow-all" not in code
    # TLSv1 is only the default-certificate branch, where CloudFront forces it anyway.
    assert re.search(
        r'minimum_protocol_version\s*=\s*local\.use_custom_domain \? "TLSv1\.2_2021" : "TLSv1"',
        code,
    )
    assert code.count("TLSv1") == 2  # no other, weaker, value anywhere
    assert 'http_version        = "http2and3"' in code
    assert 'default_root_object = "index.html"' in code


def test_upload_origin_is_in_connect_src_and_wired_from_storage() -> None:
    code = _web_code()
    assert re.search(r"csp_connect_src\s*=.*var\.upload_origin", code)
    block = _block((WEB / "variables.tf").read_text(encoding="utf-8"), 'variable "upload_origin"')
    assert re.search(r'default\s*=\s*""', block)
    assert "amazonaws" in block
    dev = _code(DEV / "main.tf")
    assert re.search(
        r"upload_origin\s*=\s*\"https://\$\{module\.storage\.upload_bucket_name\}", dev
    )
    assert "depends_on = [module.storage]" in _block(dev, 'module "web"')


def test_web_key_policy() -> None:
    code = _web_code()
    policy = _block(code, 'data "aws_iam_policy_document" "web_key"')
    statements = re.findall(r"\n  statement \{.*?\n  \}\n", policy, re.DOTALL)
    assert len(statements) == 3
    wildcard = [x for x in statements if re.search(r'identifiers\s*=\s*\["\*"\]', x)]
    assert wildcard
    for stmt in wildcard:
        assert 'variable = "kms:ViaService"' in stmt, stmt
        assert 'variable = "kms:CallerAccount"' in stmt, stmt
    cf = next(x for x in statements if 'sid    = "AllowCloudFrontToDecrypt"' in x)
    assert re.search(
        r'test\s*=\s*"StringEquals"\s*\n\s*variable = "aws:SourceArn"\s*\n'
        r"\s*values\s*=\s*\[aws_cloudfront_distribution\.web\.arn\]",
        cf,
    )
    assert not re.search(r'"kms:\*"', policy)
    key = _block(code, 'resource "aws_kms_key" "web"')
    assert re.search(r"enable_key_rotation\s*=\s*true", key)


def test_bucket_policy_source_arn_uses_string_equals() -> None:
    policy = _block(_web_code(), 'data "aws_iam_policy_document" "web_bucket"')
    allow = _block(policy, 'sid    = "AllowCloudFrontReadOnly"')
    assert re.search(r'test\s*=\s*"StringEquals"\s*\n\s*variable = "aws:SourceArn"', allow)


def test_spa_error_responses_return_index_with_200_and_short_ttl() -> None:
    code = (WEB / "cloudfront.tf").read_text(encoding="utf-8")
    for status in ("403", "404"):
        match = re.search(
            rf"custom_error_response \{{\s*error_code\s*=\s*{status}(.*?)\n  \}}", code, re.DOTALL
        )
        assert match, status
        assert re.search(r"response_code\s*=\s*200", match.group(1))
        assert '"/index.html"' in match.group(1)
        ttl = re.search(r"error_caching_min_ttl\s*=\s*(\d+)", match.group(1))
        assert ttl and int(ttl.group(1)) <= 60


def test_csp_has_exact_directives_and_no_unsafe_keywords() -> None:
    csp = _csp()
    assert csp["default-src"] == "'self'"
    assert csp["script-src"] == "'self'"
    assert csp["style-src"] == "'self'"
    assert csp["img-src"] == "'self' data:"
    assert csp["connect-src"] == "${local.csp_connect_src}"
    assert csp["frame-ancestors"] == "'none'"
    assert csp["base-uri"] == "'self'"
    assert csp["form-action"] == "${local.csp_form_action}"
    assert csp["object-src"] == "'none'"
    assert set(csp) == {
        "default-src", "script-src", "style-src", "img-src", "connect-src",
        "frame-ancestors", "base-uri", "form-action", "object-src",
    }  # fmt: skip
    code = _web_code()
    assert "unsafe-inline" not in code
    assert "unsafe-eval" not in code
    assert "'self'" in re.search(r"csp_connect_src\s*=\s*(.*)", code).group(1)  # type: ignore[union-attr]
    assert "https://*" not in code


def test_csp_origins_come_only_from_variables_that_default_empty() -> None:
    variables = (WEB / "variables.tf").read_text(encoding="utf-8")
    for name in ("api_origin", "cognito_origin"):
        block = _block(variables, f'variable "{name}"')
        assert re.search(r'default\s*=\s*""', block), name


def test_response_headers_policy_has_every_rule_10_header() -> None:
    code = _web_code()
    policy = _block(code, 'resource "aws_cloudfront_response_headers_policy" "web"')
    assert "content_security_policy = local.content_security_policy" in policy
    assert re.search(r'frame_option\s*=\s*"DENY"', policy)
    assert re.search(r"content_type_options \{\s*override = true", policy)
    assert re.search(
        r'referrer_policy\s*=\s*"(strict-origin-when-cross-origin|no-referrer)"', policy
    )
    hsts = _block(policy, "strict_transport_security {")
    age = re.search(r"access_control_max_age_sec\s*=\s*(\d+)", hsts)
    assert age and int(age.group(1)) >= 31536000
    assert re.search(r"include_subdomains\s*=\s*true", hsts)
    assert "preload                    = var.hsts_preload" in hsts
    assert re.search(r'header\s*=\s*"Permissions-Policy"', policy)
    assert "override = true" in policy
    assert "response_headers_policy_id = aws_cloudfront_response_headers_policy.web.id" in code


def test_hsts_preload_defaults_to_false() -> None:
    block = _block((WEB / "variables.tf").read_text(encoding="utf-8"), 'variable "hsts_preload"')
    assert re.search(r"default\s*=\s*false", block)


def test_cors_allows_only_the_app_domain() -> None:
    code = _web_code()
    cors = _block(code, 'dynamic "cors_config"')
    assert 'items = ["https://${var.custom_domain}"]' in cors
    assert '"*"]' not in re.search(r"access_control_allow_origins \{.*?\}", cors, re.DOTALL).group(
        0
    )  # type: ignore[union-attr]
    outputs = _code(WEB / "outputs.tf")
    assert 'output "app_origin"' in outputs
    assert 'output "distribution_id"' in outputs
    assert 'output "web_bucket_name"' in outputs
    assert 'output "web_app_origin"' in _code(DEV / "outputs.tf")


def test_waf_is_cloudfront_scope_in_us_east_1_with_managed_and_rate_rules() -> None:
    code = (WEB / "waf.tf").read_text(encoding="utf-8")
    acl = _block(_code(WEB / "waf.tf"), 'resource "aws_wafv2_web_acl" "web"')
    assert 'scope       = "CLOUDFRONT"' in acl
    assert "provider = aws.us_east_1" in acl
    assert "rate_based_statement" in acl
    assert "AWSManagedRulesCommonRuleSet" in code
    assert "AWSManagedRulesKnownBadInputsRuleSet" in code
    assert "aws_wafv2_web_acl.web.arn" in _code(WEB / "cloudfront.tf")
    assert "configuration_aliases = [aws.us_east_1]" in (WEB / "versions.tf").read_text()


def test_acm_is_optional_and_in_us_east_1() -> None:
    code = _web_code()
    assert "aws_acm_certificate" not in code or "provider = aws.us_east_1" in code
    for name in ("custom_domain", "acm_certificate_arn"):
        block = _block((WEB / "variables.tf").read_text(encoding="utf-8"), f'variable "{name}"')
        assert re.search(r'default\s*=\s*""', block), name


def test_names_use_the_prefix() -> None:
    code = _web_code()
    for needle in ('"${var.name_prefix}-web"', '"alias/${var.name_prefix}-web"'):
        assert needle in code, needle
    assert "bucket_name" in _code(DEV / "main.tf")


def test_no_hardcoded_account_ids_or_key_arns_and_no_notification() -> None:
    files = [*sorted(WEB.glob("*.tf")), DEV / "main.tf"]
    for path in files:
        code = _code(path)
        assert not re.search(r"(?<![0-9a-zA-Z])\d{12}(?![0-9a-zA-Z])", code), path
        assert not re.search(r"arn:aws[a-z-]*:kms:[a-z0-9-]*:\d*:key/", code), path
        assert "aws_s3_bucket_notification" not in code, path


def test_logs_bucket_policy_admits_the_web_bucket() -> None:
    storage = _code(INFRA / "modules" / "storage" / "main.tf")
    assert "extra_log_source_bucket_arns" in storage
    assert "extra_log_source_bucket_arns" in _code(DEV / "main.tf")
