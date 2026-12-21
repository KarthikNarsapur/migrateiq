"""Static guards on the web hosting module (infra/modules/web), which need no terraform binary.

They pin CLAUDE.md rules 3, 4, 8 and 10: a private bucket reachable only through CloudFront with
OAC, and the exact security headers. The bucket, its key and the web ACL exist only while
enable_cloudfront is true (they cost money and protect nothing while the app is on Cloudflare
Pages); every security property below is what they are created with when it is switched on.
"""

from __future__ import annotations

import json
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
    """The CSP directives from the file that CloudFront, Pages and the tests share."""
    shared = json.loads((WEB / "security_headers.json").read_text(encoding="utf-8"))
    return dict(d.split(" ", 1) for d in shared["content_security_policy"])


def test_module_exists_and_is_wired_into_dev() -> None:
    assert (WEB / "main.tf").is_file()
    dev = _code(DEV / "main.tf")
    assert 'module "web"' in dev
    assert re.search(r"aws\.us_east_1\s*=\s*aws\.us_east_1", dev)
    assert 'alias  = "us_east_1"' in _code(DEV / "versions.tf")


def test_bucket_blocks_all_public_access() -> None:
    block = _block(_web_code(), 'resource "aws_s3_bucket_public_access_block" "site"')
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
    sse = _block(code, 'resource "aws_s3_bucket_server_side_encryption_configuration" "site"')
    assert '"aws:kms"' in sse
    assert "aws_kms_key.site[0].arn" in sse
    assert "AES256" not in sse
    assert "enable_key_rotation     = true" in code
    assert 'status = "Enabled"' in _block(code, 'resource "aws_s3_bucket_versioning" "site"')
    assert 'resource "aws_s3_bucket_logging" "site"' in code


def test_bucket_policy_denies_non_tls_and_allows_only_cloudfront_by_source_arn() -> None:
    code = _web_code()
    policy = _block(code, 'data "aws_iam_policy_document" "site_bucket"')
    assert re.search(
        r'variable\s*=\s*"aws:SecureTransport"\s*\n\s*values\s*=\s*\["false"\]', policy
    )
    # The whole document, and so both statements, exists only with the distribution.
    assert re.search(r"^  count = local\.cloudfront_count$", policy, re.MULTILINE)
    assert 'dynamic "statement"' not in policy
    statements = re.findall(r"\n  statement \{.*?\n  \}\n", policy, re.DOTALL)
    assert len(statements) == 2  # the TLS deny and the CloudFront read grant
    allow = next(x for x in statements if 'sid    = "AllowCloudFrontReadOnly"' in x)
    assert 'effect = "Allow"' in allow
    assert 'identifiers = ["cloudfront.amazonaws.com"]' in allow
    assert 'variable = "aws:SourceArn"' in allow
    assert "local.distribution_arn" in allow
    assert allow.count("s3:") == 1 and '"s3:GetObject"' in allow
    assert 'resources = ["${aws_s3_bucket.site[0].arn}/*"]' in allow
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
    assert re.search(r'minimum_protocol_version\s*=\s*"TLSv1\.2_2021"', code)
    assert not re.search(r'"TLSv1"|"TLSv1_2016"|"TLSv1\.1_2016"', code)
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
    policy = _block(code, 'data "aws_iam_policy_document" "site_key"')
    assert re.search(r"^  count = local\.cloudfront_count$", policy, re.MULTILINE)
    assert 'dynamic "statement"' not in policy
    statements = re.findall(r"\n  statement \{.*?\n  \}\n", policy, re.DOTALL)
    # Administration, use through S3 in this account, and decrypt for this distribution.
    assert len(statements) == 3
    wildcard = [x for x in statements if re.search(r'identifiers\s*=\s*\["\*"\]', x)]
    assert wildcard
    for stmt in wildcard:
        assert 'variable = "kms:ViaService"' in stmt, stmt
        assert 'variable = "kms:CallerAccount"' in stmt, stmt
    cf = next(x for x in statements if 'sid    = "AllowCloudFrontToDecrypt"' in x)
    assert 'identifiers = ["cloudfront.amazonaws.com"]' in cf
    assert 'actions   = ["kms:Decrypt", "kms:DescribeKey"]' in cf
    assert re.search(
        r'test\s*=\s*"StringEquals"\s*\n\s*variable = "aws:SourceArn"\s*\n'
        r"\s*values\s*=\s*\[local\.distribution_arn\]",
        cf,
    )
    assert not re.search(r'"kms:\*"', policy)
    key = _block(code, 'resource "aws_kms_key" "site"')
    assert re.search(r"enable_key_rotation\s*=\s*true", key)
    assert re.search(r"deletion_window_in_days\s*=\s*30", key)
    assert "policy                  = data.aws_iam_policy_document.site_key[0].json" in key


def test_bucket_policy_source_arn_uses_string_equals() -> None:
    policy = _block(_web_code(), 'data "aws_iam_policy_document" "site_bucket"')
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
    assert csp["connect-src"] == "{connect_src}"
    assert csp["frame-ancestors"] == "'none'"
    assert csp["base-uri"] == "'self'"
    assert csp["form-action"] == "'self'"
    assert csp["object-src"] == "'none'"
    assert set(csp) == {
        "default-src", "script-src", "style-src", "img-src", "connect-src",
        "frame-ancestors", "base-uri", "form-action", "object-src",
    }  # fmt: skip
    code = _web_code()
    shared = (WEB / "security_headers.json").read_text(encoding="utf-8")
    for text in (code, shared):
        assert "unsafe-inline" not in text
        assert "unsafe-eval" not in text
        assert "https://*" not in text
    assert "'self'" in re.search(r"csp_connect_src\s*=\s*(.*)", code).group(1)  # type: ignore[union-attr]
    # The Terraform side builds the policy from the shared file and nothing else.
    assert 'jsondecode(file("${path.module}/security_headers.json"))' in code
    assert re.search(
        r"content_security_policy\s*=\s*replace\("
        r'join\("; ", local\.security_headers\.content_security_policy\), '
        r'"\{connect_src\}", local\.csp_connect_src\)',
        code,
    )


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
    assert re.search(r'referrer_policy\s*=\s*"no-referrer"', policy)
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
    acl = _block(_code(WEB / "waf.tf"), 'resource "aws_wafv2_web_acl" "site"')
    assert 'scope       = "CLOUDFRONT"' in acl
    assert "provider = aws.us_east_1" in acl
    assert "rate_based_statement" in acl
    assert "AWSManagedRulesCommonRuleSet" in code
    assert "AWSManagedRulesKnownBadInputsRuleSet" in code
    assert "web_acl_id          = aws_wafv2_web_acl.site[0].arn" in _code(WEB / "cloudfront.tf")
    assert re.search(r"\n  count    = local\.cloudfront_count\n", acl)
    managed = r"managed_rule_group_statement \{\s*name\s*=\s*rule\.value\.name"
    assert len(re.findall(managed, acl)) == 1
    assert "AWSManagedRulesAmazonIpReputationList" in code
    assert re.search(r"block \{\}", acl)  # the rate rule blocks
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


# ---------------------------------------------------------------------------
# The CloudFront switch (docs/web-hosting.md). The AWS account is not verified yet, so dev runs on
# Cloudflare Pages. Everything that costs money and only the distribution uses is gated by the same
# switch; the free CloudFront configuration objects are not.
# ---------------------------------------------------------------------------

# Cost-bearing (or only-for-CloudFront) resources: gated by local.cloudfront_count. Each existed in
# the dev state without a count under the name "web"; they are renamed "site" so nothing moves.
GATED_WEB_RESOURCES = (
    ("aws_kms_key", "site"),
    ("aws_kms_alias", "site"),
    ("aws_s3_bucket", "site"),
    ("aws_s3_bucket_public_access_block", "site"),
    ("aws_s3_bucket_ownership_controls", "site"),
    ("aws_s3_bucket_versioning", "site"),
    ("aws_s3_bucket_server_side_encryption_configuration", "site"),
    ("aws_s3_bucket_logging", "site"),
    ("aws_s3_bucket_lifecycle_configuration", "site"),
    ("aws_s3_bucket_policy", "site"),
    ("aws_wafv2_web_acl", "site"),
)

# Free resources that stay ungated, so turning CloudFront on or off never touches them.
UNGATED_WEB_RESOURCES = (
    ("aws_cloudfront_origin_access_control", "web"),
    ("aws_cloudfront_response_headers_policy", "web"),
)

GATED_WEB_DATA = ("site_key", "site_bucket")


def test_the_cloudfront_count_local_follows_the_switch() -> None:
    code = _web_code()
    assert "cloudfront_count = var.enable_cloudfront ? 1 : 0" in code
    dist = _block(code, 'resource "aws_cloudfront_distribution" "web"')
    assert re.search(r"count\s*=\s*var\.enable_cloudfront \? 1 : 0", dist)


def test_every_cost_bearing_web_resource_is_gated_and_nothing_else() -> None:
    code = _web_code()
    header = r'resource "(\w+)" "(\w+)" \{\s*(?:#[^\n]*\n\s*)*(?:provider[^\n]*\n\s*)?count\b'
    gated = set(re.findall(header, code))
    assert gated == {*GATED_WEB_RESOURCES, ("aws_cloudfront_distribution", "web")}
    for kind, name in GATED_WEB_RESOURCES:
        block = _block(code, f'resource "{kind}" "{name}"')
        assert re.search(r"^  count\s*=\s*local\.cloudfront_count$", block, re.MULTILINE), kind
    for name in GATED_WEB_DATA:
        block = _block(code, f'data "aws_iam_policy_document" "{name}"')
        assert re.search(r"^  count = local\.cloudfront_count$", block, re.MULTILINE), name
    for kind, name in UNGATED_WEB_RESOURCES:
        block = _block(code, f'resource "{kind}" "{name}"')
        assert not re.search(r"^  (count|for_each)\s*=", block, re.MULTILINE), kind
    assert "for_each" not in code.replace("for_each = local.managed_rule_groups", "").replace(
        "for_each = local.use_custom_domain ? [1] : []", ""
    )


def test_every_reference_to_a_gated_resource_is_indexed_or_splatted() -> None:
    code = _web_code()
    kinds = [*GATED_WEB_RESOURCES, ("aws_cloudfront_distribution", "web")]
    for kind, name in kinds:
        refs = re.findall(rf"(?<![\w\"]){kind}\.{name}(?!\[0\]|\[\*\])(?=[.\]\s,)])", code)
        # The only bare mentions allowed are depends_on lists.
        depends = len(re.findall(rf"depends_on = \[{kind}\.{name}\]", code))
        assert len(refs) == depends, (kind, refs)
    for name in GATED_WEB_DATA:
        assert not re.search(rf"data\.aws_iam_policy_document\.{name}\.", code), name
    outputs = _code(WEB / "outputs.tf")
    for kind, attr in (
        ("aws_s3_bucket.site", "id"),
        ("aws_s3_bucket.site", "arn"),
        ("aws_kms_key.site", "arn"),
        ("aws_wafv2_web_acl.site", "arn"),
    ):
        assert f"one({kind}[*].{attr})" in outputs, (kind, attr)


def test_gated_resources_have_new_names_so_nothing_is_moved() -> None:
    """Adding count to an existing resource makes Terraform move it to [0], even
    without a moved block, and a moved instance must be included in every
    targeted plan. The deploy's -target=module.artifacts plan then fails. The
    gated resources therefore have new names: the old addresses are plain
    destroys, and the targeted plan never sees them."""
    code = _web_code()
    for kind, name in GATED_WEB_RESOURCES:
        assert name != "web", kind
        assert f'resource "{kind}" "web"' not in code, kind
    # Data sources live in state too: gaining count under an old name is a move as well.
    for name in GATED_WEB_DATA:
        assert not name.startswith("web"), name
        assert f'data "aws_iam_policy_document" "{name}"' in code, name
    assert "moved {" not in code
    assert not (WEB / "moved.tf").exists()
    assert "moved {" not in _code(DEV / "main.tf")


def test_nothing_is_force_destroyed_or_removed() -> None:
    for path in sorted(WEB.glob("*.tf")):
        text = _code(path)
        assert "force_destroy" not in text, path
        assert "removed {" not in text, path
        assert "create_before_destroy" not in text, path


def test_the_switch_defaults_off_in_the_module_and_the_stack() -> None:
    for path in (WEB / "variables.tf", DEV / "variables.tf"):
        block = _block(path.read_text(encoding="utf-8"), 'variable "enable_cloudfront"')
        assert "type        = bool" in block
        assert re.search(r"default\s*=\s*false", block)
    assert "enable_cloudfront = var.enable_cloudfront" in _block(
        _code(DEV / "main.tf"), 'module "web"'
    )


def test_everything_that_reads_the_distribution_goes_through_one_or_a_gated_block() -> None:
    code = _web_code()
    # No bare reference to the now-counted resource: an index into an empty tuple is an error.
    refs = re.findall(r"aws_cloudfront_distribution\.web(?!\[\*\])", code)
    assert refs == [], refs
    assert "distribution_arn         = one(aws_cloudfront_distribution.web[*].arn)" in code
    outputs = _code(WEB / "outputs.tf")
    for name in ("distribution_id", "distribution_arn", "distribution_domain_name"):
        assert re.search(
            rf'output "{name}" \{{.*?value\s*=\s*(one\(|local\.distribution_)', outputs, re.DOTALL
        )
    assert re.search(r"app_origin\s*=\s*var\.enable_cloudfront \? ", code)


def test_the_web_origin_input_is_validated_and_replaces_the_module_origin() -> None:
    dev_vars = (DEV / "variables.tf").read_text(encoding="utf-8")
    block = _block(dev_vars, 'variable "web_app_origin"')
    assert re.search(r'default\s*=\s*""', block)
    pattern = re.search(r'regex\("(.+?)", var\.web_app_origin\)', block)
    assert pattern
    rx = re.compile(pattern.group(1).replace("\\\\.", "\\."))
    for ok in ("https://migrateiq-dev.pages.dev", "https://app.example.com"):
        assert rx.fullmatch(ok), ok
    for bad in (
        "http://a.pages.dev",
        "https://a.pages.dev/",
        "https://a.pages.dev/x",
        "https://a.pages.dev:8443",
        "https://*.pages.dev",
        "https://A.pages.dev",
        "https://localhost",
        "https://a.pages.dev\nx",
        "a.pages.dev",
    ):
        assert not rx.fullmatch(bad), bad
    dev = _code(DEV / "main.tf")
    assert (
        'web_app_origin   = var.web_app_origin != "" ? var.web_app_origin : module.web.app_origin'
        in dev
    )
    assert (
        'api_allowed_origin = var.web_app_origin != "" ? var.web_app_origin : var.allowed_origin'
        in dev
    )
    assert "allowed_origin          = local.api_allowed_origin" in dev
    assert '"${local.web_app_origin}/auth/callback"' in dev
    assert '"${local.web_app_origin}/"' in dev
    assert "allowed_origins = [local.web_app_origin]" in dev
    assert "module.web.app_origin" not in dev.replace(": module.web.app_origin\n", "\n").replace(
        " : module.web.app_origin", ""
    )
    outputs = _code(DEV / "outputs.tf")
    assert "module.web.app_origin" not in outputs
    assert "${local.web_app_origin}/auth/callback" in outputs


def test_gated_consumers_depend_only_on_plan_time_values() -> None:
    dev = _code(DEV / "main.tf")
    assert 'web_origin_known = var.web_app_origin != "" || var.enable_cloudfront' in dev
    cors = _block(dev, 'resource "aws_s3_bucket_cors_configuration" "uploads"')
    assert "count = var.enable_upload_cors && local.web_origin_known ? 1 : 0" in cors
    assert (
        "local.web_origin_known ? [" in dev
    )  # callback and logout URLs stay empty without an origin


def test_no_cloudfront_distribution_is_created_by_default() -> None:
    # With the defaults the plan can add no aws_cloudfront_distribution, so AWS's account
    # verification block cannot fail the apply.
    assert re.search(
        r"default\s*=\s*false",
        _block((DEV / "variables.tf").read_text(encoding="utf-8"), 'variable "enable_cloudfront"'),
    )
