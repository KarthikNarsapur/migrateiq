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


def test_deploy_workflow_uploads_to_the_bucket_terraform_built() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    assert 'key="lambda/${GIT_SHA}/lambda.zip"' in text
    assert "terraform output -raw artifact_bucket_name" in text
    assert "get-caller-identity" not in text, "the bucket name is not built from the account ID"
    assert '"-var=lambda_artifact_bucket=${ARTIFACT_BUCKET}"' in text
    assert '"-var=lambda_artifact_version=${ARTIFACT_VERSION}"' in text
    assert '--checksum-sha256 "$checksum"' in text


def test_every_action_is_pinned_to_a_full_commit_sha() -> None:
    for path in WORKFLOWS.glob("*.yml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*-?\s*uses:\s*(\S+)", line)
            if m and not m.group(1).startswith("./"):
                assert re.search(r"@[0-9a-f]{40}$", m.group(1)), f"{path.name}: {line.strip()}"


def _jobs() -> dict[str, str]:
    """Job name -> its text (comments removed)."""
    text = re.sub(r"[ \t]+#[^\n]*", "", _code(DEPLOY))  # Inline comments are not configuration.
    body = text[text.index("\njobs:\n") + 7 :]
    parts = re.split(r"^  ([a-z][a-z-]*):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_deploy_workflow_permissions_are_minimal_and_oidc_only() -> None:
    text = _code(DEPLOY)
    assert re.search(r"^permissions: \{\}$", text, re.MULTILINE)
    assert "pull_request_target" not in text and "\n  pull_request:" not in text
    assert not re.search(r"(contents|packages|actions|pull-requests|issues): write", text)
    assert "concurrency:" in text and "cancel-in-progress: false" in text
    assert "if: ${{ github.ref == 'refs/heads/main' }}" in text
    for secret in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "secrets."):
        assert secret not in text
    assert "vars.AWS_APPLY_ROLE_ARN" in text
    # No `environment:` key: the apply role trusts the branch subject only.
    assert not re.search(r"^\s+environment:", text, re.MULTILINE)


def test_jobs_that_run_third_party_build_code_have_no_id_token() -> None:
    jobs = _jobs()
    assert set(jobs) == {"build", "deploy"}
    for name, job in jobs.items():
        runs_build_code = bool(re.search(r"npm (ci|run)|package_lambda\.py|pip install", job))
        has_token = "id-token: write" in job
        assert not (runs_build_code and has_token), f"{name}: build code with an OIDC token"
    assert "id-token" not in jobs["build"]
    assert "id-token: write" in jobs["deploy"] and "contents: read" in jobs["deploy"]
    assert "needs: build" in jobs["deploy"]
    assert not re.search(r"npm |pip |setup-python|setup-node", jobs["deploy"])


def test_deploy_verifies_the_build_output_before_assuming_the_role() -> None:
    deploy = _jobs()["deploy"]
    assert deploy.index("sha256sum -c") < deploy.index("Assume apply role")
    assert "needs.build.outputs.lambda_sha256" in deploy
    assert "actions/download-artifact@" in deploy
    assert "actions/upload-artifact@" in _jobs()["build"]


def test_account_ids_are_masked_in_logs_and_summaries() -> None:
    for path in (DEPLOY, WORKFLOWS / "terraform-plan.yml"):
        text = path.read_text(encoding="utf-8")
        assert text.count("mask-aws-account-id: true") == text.count("configure-aws-credentials@")
        steps = re.split(r"\n      - ", text)
        for step in steps:
            writes_plan = "GITHUB_STEP_SUMMARY" in step and re.search(
                r"plan\.txt|apply\.txt|terraform show", step
            )
            if writes_plan:
                assert "s/[0-9]{12}/************/g" in step, step[:80]


def test_the_targeted_artifact_apply_is_scope_checked() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    plan = text.index("-target=module.artifacts")
    assert text.index("check_plan_scope.py") > plan
    assert text.index("check_plan_scope.py") < text.index(
        "terraform apply -input=false -no-color artifacts.tfplan"
    )
    assert "--prefix module.artifacts" in text


def test_pull_request_plans_reuse_the_deployed_artifact_values() -> None:
    plan = (WORKFLOWS / "terraform-plan.yml").read_text(encoding="utf-8")
    for name in ("lambda_artifact_bucket", "lambda_artifact_key", "lambda_artifact_version"):
        assert f"terraform output -raw {name}" in plan
        assert f'output "{name}"' in (DEV / "outputs.tf").read_text(encoding="utf-8")
    assert '"${args[@]}"' in plan
    assert "secrets." not in plan


def test_artifact_bucket_cannot_be_destroyed_by_accident() -> None:
    block = _code(ART / "main.tf")
    start = block.index('resource "aws_s3_bucket" "artifacts"')
    assert "prevent_destroy = true" in block[start : block.index("\n}\n", start)]


def test_the_old_apply_workflow_is_gone_because_it_would_destroy_the_api() -> None:
    assert not (WORKFLOWS / "terraform-apply.yml").exists()


def test_runtime_config_is_validated_uploaded_uncached_and_never_summarised() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    publish = text[text.index("- name: Publish frontend") :]
    assert "terraform output -json frontend_build_env" in publish
    assert "validate_frontend_config.py" in publish
    assert '--cache-control "no-store" --content-type "application/json"' in publish
    assert '--exclude "config.json"' in publish, "sync must not delete or re-cache config.json"
    assert publish.index("validate_frontend_config.py") < publish.index("create-invalidation")
    assert "skipping" in publish.lower() or "not writing config.json" in publish
    for line in publish.splitlines():
        if "env_json" in line and "GITHUB_STEP_SUMMARY" in line:
            raise AssertionError("the config must not reach the job summary")
    assert 'echo "$env_json"' not in publish and "cat config.json" not in publish


def test_allowed_origin_is_read_from_state_validated_and_passed_in_both_workflows() -> None:
    for path in (DEPLOY, WORKFLOWS / "terraform-plan.yml"):
        text = path.read_text(encoding="utf-8")
        assert "terraform output -raw web_app_origin" in text, path.name
        assert '[[ "$origin" =~ ^https://[A-Za-z0-9][A-Za-z0-9.-]*$ ]]' in text, path.name
        assert '"-var=allowed_origin=${origin}"' in text, path.name
        # The origin is a public CloudFront domain, not a secret: it is not
        # add-masked (semgrep unsafe-add-mask), only redacted in the summary.
        assert "::add-mask::${origin}" not in text, path.name
        # Only passed when present: an empty origin must not be forwarded.
        assert 'if [ -n "$origin" ]' in text, path.name
        assert "cloudfront\\.net#https://<web-origin>" in text, "summary masks the origin"
    assert 'output "web_app_origin"' in (DEV / "outputs.tf").read_text(encoding="utf-8")
    assert 'variable "allowed_origin"' in (DEV / "variables.tf").read_text(encoding="utf-8")


def test_the_origin_is_read_before_the_deploy_plan_and_never_hardcoded() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    assert text.index("terraform output -raw web_app_origin") < text.index(
        "terraform plan -input=false -no-color -out=tfplan"
    )
    assert not re.search(r"allowed_origin=https?://", text)


def test_the_origin_check_accepts_only_a_bare_https_origin() -> None:
    import subprocess

    # The same test the workflows use. Bash anchors to the whole string, so a value with a
    # second line cannot slip through the way it would with grep.
    script = '[[ "$1" =~ ^https://[A-Za-z0-9][A-Za-z0-9.-]*$ ]]'
    for value, ok in (
        ("https://d123.cloudfront.net", True),
        ("https://app.example.com", True),
        ("http://d123.cloudfront.net", False),
        ("https://d123.cloudfront.net/", False),
        ("https://d123.cloudfront.net/path", False),
        ("https://d123.cloudfront.net:8443", False),
        ("https://x.com\n--x", False),
        ("*", False),
        ("", False),
    ):
        result = subprocess.run(  # noqa: S603
            ["/bin/bash", "-c", script, "bash", value], check=False
        )
        assert (result.returncode == 0) == ok, value
