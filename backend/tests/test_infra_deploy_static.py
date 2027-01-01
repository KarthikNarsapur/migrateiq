"""Static guards for T2-4: the artifact bucket module, its wiring and the deploy workflow.

CLAUDE.md rules 4, 8 and 11: no stored keys or ids, a private encrypted bucket, pinned actions,
minimal permissions, OIDC only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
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
    for secret in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        assert secret not in text
    # Secrets: the Cloudflare Pages token and the alarm recipient. AWS has none: OIDC only.
    assert set(re.findall(r"secrets\.(\w+)", text)) == {"CLOUDFLARE_API_TOKEN", "ALARM_EMAIL"}
    assert "vars.AWS_APPLY_ROLE_ARN" in text
    # No `environment:` key: the apply role trusts the branch subject only.
    assert not re.search(r"^\s+environment:", text, re.MULTILINE)


THIRD_PARTY = re.compile(r"npm |npx |wrangler|pip |setup-python|setup-node|package_lambda\.py")


def test_jobs_that_run_third_party_build_code_have_no_id_token() -> None:
    jobs = _jobs()
    assert set(jobs) == {"gate", "build", "prepare-web", "deploy", "publish-web"}
    for name, job in jobs.items():
        runs_build_code = bool(
            re.search(r"npm (ci|run)|package_lambda\.py|pip install|npx |wrangler", job)
        )
        has_token = "id-token: write" in job
        assert not (runs_build_code and has_token), f"{name}: build code with an OIDC token"
    assert "id-token" not in jobs["build"]
    assert "id-token: write" in jobs["deploy"] and "contents: read" in jobs["deploy"]
    assert "needs: [build, prepare-web]" in jobs["deploy"]
    assert not THIRD_PARTY.search(jobs["deploy"])


def _run_gate(
    tmp_path: Path, runs: list[dict[str, object]], main_run: list[dict[str, object]]
) -> subprocess.CompletedProcess[str]:
    """The script of the gate job, with `gh` replaced. The first `sleep` kills it."""
    script = re.search(r"\n        run: \|\n((?:          .*\n|\n)+)", _jobs()["gate"])
    assert script
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": runs}))
    (tmp_path / "main.json").write_text(json.dumps({"workflow_runs": main_run}))
    gh = f"""#!/bin/bash
case "$2" in
  */git/commits/*) echo {TREE} ;;
  *head_sha=*) cat {tmp_path}/main.json ;;
  *status=success*) cat {tmp_path}/runs.json ;;
  *) exit 1 ;;
esac
"""
    for name, text in {"gh": gh, "sleep": "#!/bin/bash\nkill -9 $PPID\n"}.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "c" * 40,
        "REPO_ID": "1",
    }
    command = ["/bin/bash", "-c", textwrap.dedent(script.group(1))]
    return subprocess.run(command, env=env, capture_output=True, text=True)  # noqa: S603


TREE = "a" * 40


def _ci_run(tree: str = TREE, repo: int = 1, conclusion: str = "success") -> dict[str, object]:
    return {
        "id": 7,
        "status": "completed",
        "conclusion": conclusion,
        "head_commit": {"tree_id": tree},
        "head_repository": {"id": repo},
        "repository": {"id": 1},
    }


def test_the_gate_passes_only_for_a_successful_run_of_the_same_files_from_this_repository(
    tmp_path: Path,
) -> None:
    assert _run_gate(tmp_path, [_ci_run()], []).returncode == 0
    waits = -9
    fork_deleted = {**_ci_run(), "head_repository": None}
    for run in (_ci_run(tree="b" * 40), _ci_run(repo=2), _ci_run(conclusion="x"), fork_deleted):
        assert _run_gate(tmp_path, [run], []).returncode == waits, run
    assert _run_gate(tmp_path, [], [{**_ci_run(), "status": "in_progress"}]).returncode == waits
    for bad in ("failure", "cancelled", "timed_out"):
        assert _run_gate(tmp_path, [], [_ci_run(conclusion=bad)]).returncode == 1, bad
    assert _run_gate(tmp_path, [], [_ci_run()]).returncode == 0  # Older than the listed runs.
    unreadable = {**_ci_run(), "head_commit": 5}
    assert _run_gate(tmp_path, [unreadable], []).returncode == waits  # Asks again, never passes.


def test_nothing_with_a_secret_or_aws_access_starts_before_the_gate() -> None:
    jobs = _jobs()
    gate = jobs["gate"]
    assert "secrets." not in gate and "id-token" not in gate and "uses:" not in gate
    assert "needs: [gate, build]" in jobs["prepare-web"]
    assert "needs: [build, prepare-web]" in jobs["deploy"]
    assert "needs: [build, prepare-web, deploy]" in jobs["publish-web"]
    for name in ("build", "gate"):
        assert "secrets." not in jobs[name] and "id-token" not in jobs[name], name
    # A status function in `if:` would let a job start although a job before it failed.
    for name, job in jobs.items():
        condition = re.search(r"\n    if: (.*)\n", "\n" + job)
        assert condition, name
        assert not re.search(r"always\(|failure\(|cancelled\(", condition.group(1)), name


def test_only_the_deploy_job_uses_the_server_that_gets_aws_access() -> None:
    """On our own servers, third-party code must not share a machine with an OIDC token."""
    build = "runs-on: ${{ vars.RUNNER_BUILD || 'ubuntu-24.04' }}"
    deploy = "runs-on: ${{ vars.RUNNER_DEPLOY || 'ubuntu-24.04' }}"
    for name, job in _jobs().items():
        assert (deploy if name == "deploy" else build) in job, name
        assert job.count("runs-on:") == 1, name
    ci = _code(WORKFLOWS / "ci.yml")
    assert ci.count("runs-on:") == ci.count(build) == 6
    plan = _code(WORKFLOWS / "terraform-plan.yml")
    assert plan.count("runs-on:") == plan.count("runs-on: ubuntu-24.04") == 1


def test_only_id_token_free_jobs_hold_the_cloudflare_token_and_only_publish_runs_wrangler() -> None:
    jobs = _jobs()
    for name, job in jobs.items():
        holds_cloudflare = "secrets.CLOUDFLARE_API_TOKEN" in job or "CLOUDFLARE_API_TOKEN" in job
        if "id-token" in job:
            assert not holds_cloudflare, f"{name}: OIDC token job sees the Cloudflare token"
            assert "CLOUDFLARE" not in job.replace("vars.CLOUDFLARE_ACCOUNT_ID", ""), name
            assert "pages deploy" not in job and "wrangler" not in job, name
        if holds_cloudflare:
            assert "id-token" not in job, name
            assert "contents: read" in job, name
    assert set(n for n, j in jobs.items() if "secrets.CLOUDFLARE_API_TOKEN" in j) == {
        "prepare-web",
        "publish-web",
    }
    assert [n for n, j in jobs.items() if "wrangler@" in j] == ["publish-web"]
    for name in ("prepare-web", "publish-web"):
        assert "actions/checkout@" not in jobs[name], f"{name}: no repository code needed"
        assert re.search(r"permissions:\n\s+contents: read", jobs[name]), name
    # Only the steps that call Cloudflare get the token, never the job as a whole.
    for name in ("prepare-web", "publish-web"):
        job_env = re.search(r"\n    env:\n((?:      .*\n)+)", jobs[name])
        assert "CLOUDFLARE_API_TOKEN" not in (job_env.group(1) if job_env else ""), name


def test_cloudflare_token_is_never_printed_or_put_on_a_command_line() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    code = re.sub(r"[ \t]+#[^\n]*", "", _code(DEPLOY))
    assert "set -x" not in text and "::add-mask::" not in text
    expansions = [ln for ln in code.splitlines() if re.search(r"\$\{?CLOUDFLARE_API_TOKEN", ln)]
    assert expansions, "the token is used"
    for line in expansions:
        allowed = (
            r'\[ -z "\$\{CLOUDFLARE_API_TOKEN:-\}" \]'  # presence check
            r'|=~|printf .header = "Authorization: Bearer %s"'  # shape check; curl stdin
        )
        assert re.search(allowed, line), line
        assert not re.search(r"\b(echo|cat|tee)\b|GITHUB_(STEP_SUMMARY|OUTPUT|ENV)", line), line
    # curl reads the header from stdin; wrangler reads the environment.
    assert "--config -" in code
    assert not re.search(r"curl[^\n]*(Authorization|CLOUDFLARE_API_TOKEN)", code)
    assert not re.search(r"--(api-)?token", code)
    # No expression is interpolated into a shell script.
    for step in re.findall(r"\n        run: \|\n((?:          .*\n|\n)+)", code):
        assert "${{" not in step, step[:80]


def test_pages_publish_verifies_both_hashes_and_the_site_layout_before_wrangler_runs() -> None:
    job = _jobs()["publish-web"]
    assert job.index("sha256sum -c") < job.index("wrangler@")
    assert (
        "needs.build.outputs.frontend_sha256" in job
        and "needs.deploy.outputs.web_config_sha256" in job
    )
    assert "web-config.tar" in job and "frontend-dist.tar" in job
    # Nothing that changes what Pages runs or sends may ride in the build output.
    assert "! -name index.html ! -name assets" in job
    assert "! -type f ! -type d" in job
    assert '"_headers _redirects config.json "' in job
    assert "--branch main" in job and "--project-name" in job
    assert "WRANGLER_SEND_METRICS" in job
    assert re.search(r'WRANGLER_VERSION: "\d+\.\d+\.\d+"', DEPLOY.read_text(encoding="utf-8"))
    assert "wrangler@${WRANGLER_VERSION}" in job


def test_deploy_hands_publish_only_validated_non_secret_files() -> None:
    deploy = _jobs()["deploy"]
    render = deploy[deploy.index("name: Render Pages config and headers") :]
    assert render.index("validate_frontend_config.py") < render.index("render_pages_headers.py")
    assert "tar -C" in render and "_headers _redirects config.json" in render
    assert "sha256=$(sha256sum" in render
    assert "web_config_sha256: ${{ steps.web_config.outputs.sha256 }}" in deploy
    assert "retention-days: 1" in deploy[deploy.index("Upload Pages config") :]
    for line in render.splitlines():
        assert "GITHUB_STEP_SUMMARY" not in line, "the config must not reach the job summary"
    assert "TOKEN" not in render and "secrets." not in render


def test_missing_cloudflare_settings_skip_publishing_without_failing_the_aws_apply() -> None:
    jobs = _jobs()
    prep = jobs["prepare-web"]
    assert "Cloudflare Pages publishing skipped" in prep and "::notice::" in prep
    assert 'if [ -z "${CLOUDFLARE_API_TOKEN:-}" ] || [ -z "${CLOUDFLARE_ACCOUNT_ID:-}" ]' in prep
    skip = prep[prep.index('if [ -z "${CLOUDFLARE_API_TOKEN:-}"') :]
    skip = skip[: skip.index("fi\n") + 3]
    assert "exit 0" in skip and "exit 1" not in skip
    assert 'emit "$explicit" false' in skip
    # deploy waits for prepare-web (which succeeds when skipping) and never for publish-web.
    assert "publish-web" not in jobs["deploy"]
    assert "needs.prepare-web.outputs.publish == 'true'" in jobs["publish-web"]
    assert "needs.deploy.outputs.web_config_sha256 != ''" in jobs["publish-web"]


def test_pages_origin_is_read_from_the_api_validated_and_passed_as_terraform_input() -> None:
    prep = _jobs()["prepare-web"]
    assert "/pages/projects" in prep and "production_branch" in prep
    assert "jq -r '.result.subdomain // empty'" in prep
    assert r"\.pages\.dev$" in prep
    assert "--proto '=https' --tlsv1.2" in prep
    assert "CLOUDFLARE_ACCOUNT_ID" in prep and r"^[0-9a-f]{32}$" in prep
    assert re.search(r"\^\[A-Za-z0-9_-\]\{20,128\}\$", prep), (
        "the token shape is checked before use"
    )
    assert 'origin="${explicit:-https://${subdomain}}"' in prep
    assert "WEB_APP_ORIGIN_VAR" in prep  # explicit override, for a custom domain later
    deploy = DEPLOY.read_text(encoding="utf-8")
    assert '"-var=web_app_origin=${origin}"' in deploy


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


ORIGIN_RE = r"^https://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"


def test_web_origin_input_is_validated_and_passed_in_both_workflows() -> None:
    for path in (DEPLOY, WORKFLOWS / "terraform-plan.yml"):
        text = path.read_text(encoding="utf-8")
        assert f'[[ "$origin" =~ {ORIGIN_RE} ]]' in text, path.name
        assert '"-var=web_app_origin=${origin}"' in text, path.name
        # The origin is a public domain, not a secret: it is not add-masked (semgrep
        # unsafe-add-mask), only redacted in the summary.
        assert "::add-mask::" not in text, path.name
        # Only passed when present: an empty origin must not be forwarded.
        assert 'if [ -n "$origin" ]' in text, path.name
        assert "cloudfront\\.net|pages\\.dev)#https://<web-origin>" in text, (
            "summary masks the origin"
        )
        # The state read is a fallback for CloudFront and for a missing explicit origin.
        assert "terraform output -raw web_app_origin" in text, path.name
        assert '"-var=enable_cloudfront=true"' in text, path.name
        assert "WEB_HOSTING" in text and "cloudflare-pages | cloudfront" in text, path.name
        # The CloudFront-only path keeps its old input; nothing else uses allowed_origin.
        assert text.count('"-var=allowed_origin=${origin}"') == 1, path.name
    assert 'output "web_app_origin"' in (DEV / "outputs.tf").read_text(encoding="utf-8")
    assert 'variable "allowed_origin"' in (DEV / "variables.tf").read_text(encoding="utf-8")
    assert 'variable "web_app_origin"' in (DEV / "variables.tf").read_text(encoding="utf-8")
    # The plan workflow holds an OIDC token, so it reads the origin from a variable or state.
    assert "CLOUDFLARE" not in (WORKFLOWS / "terraform-plan.yml").read_text(encoding="utf-8")


def test_cloudfront_is_planned_only_when_hosting_says_so() -> None:
    for path in (DEPLOY, WORKFLOWS / "terraform-plan.yml"):
        text = path.read_text(encoding="utf-8")
        gate = text.index('"-var=enable_cloudfront=true"')
        assert 'if [ "$WEB_HOSTING" = "cloudfront" ]; then' in text[gate - 120 : gate] or (
            'if [ "$hosting" = "cloudfront" ]; then' in text[gate - 120 : gate]
        ), path.name
        assert "enable_cloudfront=false" not in text


def test_the_s3_publish_runs_only_for_cloudfront_hosting() -> None:
    deploy = _jobs()["deploy"]
    step = deploy[deploy.index("name: Publish frontend to S3") :]
    cond = step[: step.index("run:")]
    assert "needs.prepare-web.outputs.hosting == 'cloudfront'" in cond
    render = deploy[deploy.index("name: Render Pages config and headers") :]
    assert (
        "needs.prepare-web.outputs.hosting == 'cloudflare-pages'" in render[: render.index("run:")]
    )


def test_the_origin_is_read_before_the_deploy_plan_and_never_hardcoded() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    assert text.index("terraform output -raw web_app_origin") < text.index(
        "terraform plan -input=false -no-color -out=tfplan"
    )
    assert not re.search(r"(allowed_origin|web_app_origin)=https?://", text)
    assert not re.search(r"\b[a-z0-9-]+\.pages\.dev\b(?!\$|\\)", text.replace("pages\\.dev", ""))


def test_the_origin_check_accepts_only_a_bare_https_origin() -> None:
    import subprocess

    # The same test the workflows use. Bash anchors to the whole string, so a value with a
    # second line cannot slip through the way it would with grep.
    script = f'[[ "$1" =~ {ORIGIN_RE} ]]'
    for value, ok in (
        ("https://d123.cloudfront.net", True),
        ("https://app.example.com", True),
        ("https://migrateiq-dev.pages.dev", True),
        ("https://A.example.com", False),
        ("https://-a.example.com", False),
        ("https://a.example.com.", False),
        ("https://localhost", False),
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


def test_alarm_email_reaches_terraform_only_as_a_sensitive_variable() -> None:
    """The recipient is personal data: a secret, only in the plan steps, never printed."""
    root = Path(__file__).resolve().parents[2]
    workflows = root / ".github" / "workflows"
    text = (workflows / "deploy-dev.yml").read_text()
    uses = [ln.strip() for ln in text.splitlines() if "ALARM_EMAIL" in ln]
    assert uses == ["TF_VAR_alarm_email: ${{ secrets.ALARM_EMAIL }}"]
    assert "alarm_email" not in text.replace("TF_VAR_alarm_email", "")
    # Only the "Terraform plan" step's env holds it, never a job-level env.
    start = text.index("      - name: Terraform plan\n")
    step = text[start : text.index("\n      - name:", start + 1)]
    assert "TF_VAR_alarm_email: ${{ secrets.ALARM_EMAIL }}" in step
    assert "run: |" in step[step.index("TF_VAR_alarm_email") :]
    # Pull request plans hold an OIDC token and stay secret-free.
    plan_workflow = (workflows / "terraform-plan.yml").read_text()
    assert "ALARM_EMAIL" not in plan_workflow and "TF_VAR_alarm_email" not in plan_workflow
    for tf in ("infra/modules/alarms/variables.tf", "infra/envs/dev/variables.tf"):
        code = (root / tf).read_text()
        block = code[code.index('variable "alarm_email"') :]
        block = block[: block.index("\n}\n")]
        assert "sensitive   = true" in block, tf
