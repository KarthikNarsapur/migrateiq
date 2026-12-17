"""Static guards for T2-4: the artifact bucket module, its wiring and the deploy workflow.

CLAUDE.md rules 4, 8 and 11: no stored keys or ids, a private encrypted bucket, pinned actions,
minimal permissions, OIDC only.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "infra" / "modules" / "artifacts"
DEV = ROOT / "infra" / "envs" / "dev"
WORKFLOWS = ROOT / ".github" / "workflows"
DEPLOY = WORKFLOWS / "deploy-dev.yml"


def _code(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#")) + "\n"


def _art() -> str:
    return "\n".join(_code(p) for p in sorted(ART.glob("*.tf")))


def test_bucket_is_private_encrypted_versioned_logged_and_tls_only() -> None:
    code = _art()
    for flag in (
        "block_public_acls",
        "block_public_policy",
        "ignore_public_acls",
        "restrict_public_buckets",
    ):
        assert re.search(rf"{flag}\s*=\s*true", code), flag
    assert 'sse_algorithm     = "aws:kms"' in code
    assert "kms_master_key_id = aws_kms_key.artifacts.arn" in code
    assert "enable_key_rotation     = true" in code
    assert 'status = "Enabled"' in code and "aws_s3_bucket_versioning" in code
    assert 'target_prefix = "artifacts/"' in code
    assert '"aws:SecureTransport"' in code and 'values   = ["false"]' in code
    assert "noncurrent_version_expiration" in code
    assert "prevent_destroy = true" in code


def test_kms_key_is_used_through_s3_in_this_account_only() -> None:
    code = _art()
    assert 'variable = "kms:ViaService"' in code and "kms:CallerAccount" in code
    assert "kms:*" not in code


def test_dev_wires_the_bucket_with_a_built_name_and_log_delivery() -> None:
    main = _code(DEV / "main.tf")
    assert 'module "artifacts"' in main
    assert re.search(
        r'artifact_bucket_name = "\$\{local\.name_prefix\}-artifacts-'
        r"\$\{data\.aws_caller_identity\.current\.account_id\}-\$\{var\.aws_region\}\"",
        main,
    )
    assert re.search(r"artifacts\s*=\s*\"arn:\$\{data\.aws_partition", main)
    assert not re.search(r"\b\d{12}\b", main), "no account id in the stack"
    assert "artifact_bucket_name" in _code(DEV / "outputs.tf")


def test_deploy_workflow_uploads_to_the_bucket_dev_builds() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    assert 'bucket="migrateiq-dev-artifacts-${account_id}-${AWS_REGION}"' in text
    assert 'key="lambda/${GIT_SHA}/lambda.zip"' in text
    assert '-var="lambda_artifact_bucket=' in text
    assert '-var="lambda_artifact_version=' in text


def test_every_action_is_pinned_to_a_full_commit_sha() -> None:
    for path in WORKFLOWS.glob("*.yml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*-?\s*uses:\s*(\S+)", line)
            if m and not m.group(1).startswith("./"):
                assert re.search(r"@[0-9a-f]{40}$", m.group(1)), f"{path.name}: {line.strip()}"


def test_deploy_workflow_permissions_are_minimal_and_oidc_only() -> None:
    text = _code(DEPLOY)
    assert re.search(r"^permissions: \{\}$", text, re.MULTILINE)
    assert "pull_request_target" not in text and "\n  pull_request:" not in text
    job = text[text.index("    permissions:") :]
    assert "contents: read" in job and "id-token: write" in job
    assert not re.search(r"(contents|packages|actions|pull-requests|issues): write", text)
    assert "concurrency:" in text and "cancel-in-progress: false" in text
    assert "if: ${{ github.ref == 'refs/heads/main' }}" in text
    for secret in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "secrets."):
        assert secret not in text
    assert "vars.AWS_APPLY_ROLE_ARN" in text
    # No `environment:` key: the apply role trusts the branch subject only.
    assert not re.search(r"^\s+environment:", text, re.MULTILINE)


def test_third_party_code_is_built_before_aws_credentials_exist() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    assume = text.index("Assume apply role")
    assert text.index("Build Lambda package") < assume
    assert text.index("npm ci --ignore-scripts") < assume
    assert "npm ci --ignore-scripts" in text
    # Untrusted event data is never interpolated into a shell script.
    for expr in re.findall(r"\$\{\{\s*([^}]+?)\s*\}\}", text):
        assert not expr.startswith(("github.event", "github.head_ref")), expr


def test_the_old_apply_workflow_is_gone_because_it_would_destroy_the_api() -> None:
    assert not (WORKFLOWS / "terraform-apply.yml").exists()
