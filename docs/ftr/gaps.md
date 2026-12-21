# Gaps and accepted risks

Part of the FTR evidence pack (`docs/ftr/README.md`). This is every known gap, unverified
assumption and accepted risk found in the repository at the commit named in the README: in
`docs/*.md`, the module READMEs, and comments in `infra/` that say "gap", "unverified" or
"accepted". Nothing here is counted as met in `docs/ftr/controls.md`. Gaps that closed since the
first draft are listed at the end (section "Closed since the first draft") so the history is visible.

Severity: **High** blocks real customer data or the FTR; **Medium** must close before production;
**Low** is a hardening item or accepted for dev. "Closes by" is one or more of: **Code** (a change in
this repository; bootstrap changes are then applied by a person), **Human** (an action or evidence
outside the repository), **CloudThat** (a business decision).

`backend/tests/test_ftr_evidence.py` fails if any path or test named in a backtick reference below
does not exist.

## Account and governance

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-ACC-1 | No separate production account and no production environment, approval gate or environment-scoped role. Everything runs in one standalone dev account, and several apply-role permissions are accepted only because of that (G-IAM-3 to G-IAM-11, G-IAM-15). | `docs/product-plan.md` (sections 1, 2, 7), `infra/bootstrap/README.md`, `docs/decisions.md` | High | CloudThat (company account; ask the account owner and IT), then Code (prod stack with its own boundary and environment-scoped role) |
| G-ACC-2 | Root user: MFA, no root access keys, use only by exception. Not evidenced by anything in the repository. | `docs/product-plan.md` (section 6) | High | Human: IAM credential report and account summary screenshot |
| G-ACC-3 | Account alternate contacts (security, operations, billing) not evidenced; the security mailbox in SECURITY.md is still a TODO. | `SECURITY.md` | Medium | Human: set alternate contacts to monitored distribution lists; CloudThat: the mailbox |
| G-ACC-4 | No CloudTrail trail is defined in this repository. Whether an account or organisation trail exists (multi-region, log file validation, encrypted, retained) is unknown. | `infra/envs/dev/main.tf` (no trail) | High | Human evidence of an existing trail, or Code (a trail module plus bootstrap permissions) |
| G-ACC-5 | The GuardDuty detector is enabled by hand and never managed by Terraform; a protection plan cannot be created without it. | `docs/e2e-runbook-notes.md`, `backend/tests/test_infra_scan_static.py::test_no_guardduty_detector_resource_or_data_source_anywhere` | Medium | Human: detector status evidence |
| G-ACC-6 | Human access to the account (administrators, the `migrateiq-sandbox` profile used by `apply.sh`) is not evidenced: SSO or IAM users, MFA, no long-lived keys. | `infra/bootstrap/apply.sh`, `infra/bootstrap/README.md` | High | Human: IAM credential report, Identity Center configuration |
| G-ACC-7 | The dev AWS account ID is written in `docs/product-plan.md`. CLAUDE.md rule 4 lists code, tests, fixtures, logs and commit messages, not docs, so this is not a rule breach, but the FTR reviewer may ask. | `docs/product-plan.md` | Low | CloudThat: keep or remove |
| G-ACC-8 | No formal Well-Architected Tool review of the workload has been recorded; decisions are logged per pillar only. | `docs/decisions.md` | Medium | Human (run the review in the WA Tool, export the report) |

## Identity and access

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-IAM-1 | `dynamodb:LeadingKeys` is `TENANT#*` on every function role. It keeps calls inside the `TENANT#` key space but does not separate one tenant from another; `ForAllValues` is also vacuous for a request with no leading key. Tenant isolation rests on `TenantRepository`, not IAM. | `infra/modules/api/iam.tf`, `backend/tests/test_infra_api_static.py::test_leading_keys_comment_states_what_it_does_not_do` | Medium | Code (per-tenant credentials, for example session tags on an assumed role, if CloudThat wants IAM-level isolation) |
| G-IAM-2 | The apply role trusts the branch subject `ref:refs/heads/main` only, with no GitHub environment. CLAUDE.md rule 11 asks for repo + branch + environment. Accepted for dev (`docs/decisions.md`, 2026-12-17): a job that declares `environment:` gets a different subject and could not assume the role, so the deploy job declares none. Prod must trust `:environment:prod`. | `infra/bootstrap/github_oidc.tf::data.aws_iam_policy_document.apply_trust`, `.github/workflows/deploy-dev.yml`, `infra/bootstrap/README.md` | Medium | Code (prod role in a separate account, protected path, person applies) + Human (create the GitHub environment and required reviewers) |
| G-IAM-3 | Accepted for dev (`docs/decisions.md`, 2026-12-17): the deploy statement `ManageUsagePlansInDevAccount` covers every usage plan in the account and region, because usage plan IDs are random and cannot be scoped by tag. Prod must scope it by plan ID or use a separate account. | `infra/bootstrap/apply_deploy.tf`, `backend/tests/test_bootstrap_policies.py::test_concurrency_usage_plans_and_logging_stay_scoped` | Medium | Code (scope by plan ID before any shared or prod account) |
| G-IAM-4 | Accepted for dev: `ManageRestApisInDevAccount` and `TagApiGatewayResources` cover every REST API in the account and region (ARN only, API Gateway tag conditions unverified). | `infra/bootstrap/apply_modules.tf`, `infra/bootstrap/README.md` | Medium | Code before prod (G-ACC-1) |
| G-IAM-5 | Accepted for dev: `"*"` resource on read-only list actions (`ListWebAcls`, `DescribeLogGroups`, `ListMalwareProtectionPlans`, `ValidateStateMachineDefinition`). Each carries a comment. | `infra/bootstrap/apply_modules.tf`, `infra/bootstrap/apply_scan.tf`, `infra/bootstrap/apply_workflow.tf`, `backend/tests/test_bootstrap_policies.py::test_every_star_resource_is_explained_on_or_directly_above_its_line` | Low | Accepted; re-justify for prod |
| G-IAM-6 | Accepted for dev: `migrateiq-apigw-cloudwatch` can create, read and write every log group in the account and region; it carries no boundary (CLAUDE.md rule 3 exemption). Only API Gateway can assume it. Its `aws:SourceAccount` trust condition is unverified. | `infra/bootstrap/apigateway_account.tf::aws_iam_role.apigw_cloudwatch`, `backend/tests/test_bootstrap_policies.py::test_apply_role_cannot_modify_or_pass_the_apigw_cloudwatch_role` | Low | Accepted; re-verify after every apply-role or boundary change |
| G-IAM-7 | Accepted for dev: `sns:SetTopicAttributes` and `sqs:SetQueueAttributes` can rewrite resource policies and IAM cannot limit their content; `sns:Subscribe` is limited to email but not to an endpoint. | `infra/bootstrap/apply_workflow.tf`, `infra/bootstrap/README.md` | Low | Accepted; Checkov covers public policies |
| G-IAM-8 | Accepted for dev: CloudFront tag-on-create can adopt an existing distribution that has no Project tag; whether CloudFront evaluates the condition for `TagResource` is unverified. | `infra/bootstrap/apply_edge.tf`, `backend/tests/test_bootstrap_policies.py::test_cloudfront_tag_resource_only_applies_to_untagged_distributions` | Low | Accepted; separate prod account |
| G-IAM-9 | Accepted for dev: origin access controls, response headers policies and cache policies cannot be tagged, so the apply role can modify any of them in the account. | `infra/bootstrap/apply_edge.tf` | Low | Accepted; separate prod account |
| G-IAM-10 | Accepted for dev: `CreateMalwareProtectionPlan` needs `"*"`; limited by request tags. Tag-on-create of the plan is unverified. | `infra/bootstrap/apply_scan.tf` | Low | Accepted |
| G-IAM-11 | Accepted for dev: with pass-role and function creation the pipeline can reach whatever the boundary allows, including dev table items, indirectly. Controls are branch protection, CODEOWNERS and the boundary. | `infra/bootstrap/README.md`, `.github/CODEOWNERS` | Medium | Human: branch protection evidence; separate prod account |
| G-IAM-12 | Unverified IAM details that fail closed: `iam:PermissionsBoundary` on role actions, tag-on-create for Cognito, KMS and DynamoDB, `kms:GrantIsForAWSResource` for DynamoDB, `kms:ResourceAliases` evaluation for S3 calls, and the provider read actions marked "unverified provider read". | `infra/bootstrap/README.md`, `infra/bootstrap/apply_modules.tf`, `infra/modules/data/main.tf`, `infra/modules/storage/README.md` | Low | Human: observe at first apply; remove anything unused |
| G-IAM-13 | Accepted by the owner: `.claude/settings.json` allows `git push`, `gh pr merge` and `gh api`, so the "never auto-merge a protected path" rule is policy, not enforced by settings. | `docs/decisions.md` | Medium | Human: GitHub branch protection and required CODEOWNERS review as the enforcing control (evidence needed) |
| G-IAM-14 | The plan role can read Terraform state, which can contain sensitive values, and anyone who can open a same-repository pull request can trigger it. | `infra/bootstrap/README.md`, `.github/workflows/terraform-plan.yml` | Low | Human: keep repository write access tight |
| G-IAM-15 | Accepted for dev (`docs/decisions.md`, 2026-12-18): `wafv2:DisassociateWebACL` names only the API stage, so the apply role could remove WAF from any REST API stage in the region. `AssociateWebACL` is limited to the project's web ACL and `restapis/*/stages/*`. | `infra/bootstrap/apply_modules.tf`, `backend/tests/test_bootstrap_policies.py::test_web_acl_association_covers_the_acl_and_the_api_stage_only` | Low | Accepted; separate prod account |

## Encryption

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-ENC-1 | Lambda environment variables use the AWS managed key, not a CMK. They hold configuration only (enforced by a test). Logged decision, `docs/decisions.md` 2026-12-17. | `infra/modules/api/lambda.tf::aws_lambda_function.function`, `docs/api-module.md`, `backend/tests/test_infra_api_static.py::test_function_environment_holds_configuration_only` | Low | Code (bootstrap: `kms:CreateGrant` for the applier, `kms:Decrypt` for the roles) |
| G-ENC-2 | CloudWatch log groups (API access log, function logs, sign-up trigger) use the CloudWatch Logs service key; `logs_kms_key_arn` is empty. The apply role may now associate a key (`logs:AssociateKmsKey`), but no log key or key policy is defined. | `infra/modules/api/logs.tf::aws_cloudwatch_log_group.function`, `infra/bootstrap/apply_deploy.tf`, `docs/api-module.md` | Medium | Code (a log key with a CloudWatch Logs key policy, then set `logs_kms_key_arn`) |
| G-ENC-3 | CloudFront TLS floor: with the default `*.cloudfront.net` certificate, `minimum_protocol_version` is ignored and TLS 1.0 is accepted. CloudFront is off in dev (`enable_cloudfront`), so this applies only if it is switched on; the Pages equivalent is G-HOST-4. | `infra/modules/web/cloudfront.tf::aws_cloudfront_distribution.web`, `docs/web-hosting.md` | Medium | CloudThat (domain) + Human (ACM certificate DNS validation) + Code (set `custom_domain`, `acm_certificate_arn`) |
| G-ENC-4 | The data key policy has no `kms:EncryptionContext:aws:s3:arn` condition binding it to the two buckets; the exact context S3 sends is unverified. | `infra/modules/storage/README.md`, `infra/modules/storage/main.tf::data.aws_iam_policy_document.data_key` | Medium | Code (after verifying the context values) |
| G-ENC-5 | The two access-log buckets use SSE-S3, because S3 server access logging cannot deliver to SSE-KMS buckets. Documented exception to CLAUDE.md rule 8. | `infra/modules/storage/main.tf::aws_s3_bucket_server_side_encryption_configuration.logs`, `infra/bootstrap/main.tf::aws_s3_bucket_server_side_encryption_configuration.logs` | Low | Accepted (AWS limitation) |
| G-ENC-6 | The API is served on the default `execute-api` endpoint; no custom domain with a pinned TLS security policy is defined, so the minimum TLS version is AWS's default and not asserted in this repository. | `infra/modules/api/api.tf::aws_api_gateway_rest_api.this` | Low | Code (custom domain with a TLS 1.2 policy) or Human evidence of the endpoint's policy |
| G-ENC-7 | HSTS preload is off by default (`hsts_preload`), Checkov CKV_AWS_259 skipped. | `docs/web-hosting.md`, `infra/modules/web/variables.tf` | Low | CloudThat (once a custom domain exists) |

## Logging and monitoring

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-LOG-1 | API WAF has no logging configuration. The apply role may now manage WAF logging, but no destination exists and the module sets none; a CloudWatch Logs destination also needs `logs:CreateLogDelivery` and `logs:PutResourcePolicy`, deliberately not granted. | `infra/modules/api/waf.tf::aws_wafv2_web_acl.api`, `infra/bootstrap/apply_deploy.tf`, `docs/api-module.md` | Medium | Code (a destination that needs no account-wide permission, or a separate reviewed bootstrap change) |
| G-LOG-2 | CloudFront WAF logging and CloudFront standard (access) logging are off (CloudFront itself is off in dev; for Pages see G-HOST-1, G-HOST-2). | `infra/modules/web/cloudfront.tf::aws_cloudfront_distribution.web`, `docs/web-hosting.md` | Medium | Code (log destination in us-east-1, ACL-enabled log bucket or CloudWatch delivery) |
| G-LOG-4 | No named on-call reader for the alarms. The email subscription from the `ALARM_EMAIL` secret now exists, is confirmed and delivered the scan threats alarm on dev (`docs/ftr/evidence/e2e-dev-2026-12-21.md`), but it reaches one person and nobody is named as on call, with no escalation path. Every alarm treats missing data as not breaching, so silence is not evidence of health. | `docs/product-plan.md` (section 7), `docs/alarms.md`, `infra/modules/alarms/main.tf::aws_sns_topic_subscription.email` | High | CloudThat (who is on call and the escalation path; a monitored distribution list as the subscriber) |
| G-LOG-5 | Tracing: `docs/api-module.md` still says the boundary does not allow the X-Ray writes, but `infra/bootstrap/boundary.tf` has `TracingRequiresWildcardResource` and the roles' policies allow them (`backend/tests/test_infra_api_static.py::test_every_role_can_write_xray_traces_and_nothing_more_of_xray`). Whether that boundary version is applied is unverified. No Powertools Tracer or Metrics in code. | `docs/api-module.md`, `infra/bootstrap/boundary.tf::aws_iam_policy.boundary`, `docs/assessment-flow.md` | Low | Human (confirm boundary applied) + Code (fix the doc) |
| G-LOG-6 | Logged events `object_version_unavailable` and `assessment_rejected` have no metric filter or alarm (`tenant_isolation_violation` does). | `docs/assessment-flow.md`, `infra/modules/alarms/main.tf::aws_cloudwatch_log_metric_filter.tenant_isolation` | Low | Code |
| G-LOG-8 | API access logs keep `sourceIp` (personal data) for 365 days. | `infra/modules/api/api.tf::aws_api_gateway_stage.this`, `backend/tests/test_infra_api_static.py::test_aws_provider_is_6x_and_access_log_ip_is_documented` | Low | CloudThat (keep or drop) |
| G-LOG-9 | Mapping 403 to `/index.html` with 200 (CloudFront) and the Pages `_redirects` fallback hide blocked or missing paths from status codes; with CloudFront on, WAF blocks are visible only in WAF metrics. | `docs/web-hosting.md`, `backend/tests/test_infra_web_static.py::test_spa_error_responses_return_index_with_200_and_short_ttl`, `backend/tests/test_render_pages_headers.py::test_redirects_is_only_the_spa_fallback` | Low | Accepted |

## API availability and abuse

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-API-1 | No per-tenant rate limiting or quotas (assessments created, start calls, pending assessments per tenant), and with self sign-up open there is no per-account or global cap on uploads, assessments or storage either. | `docs/product-plan.md` (section 7), `docs/assessment-flow.md`, `docs/self-signup.md` | High | CloudThat (quotas) + Code |
| G-API-2 | Usage plan off by default (`create_usage_plan = false`) and methods carry no API key, so even when created it limits nothing per tenant. The apply role may now manage usage plans (accepted risk G-IAM-3). | `infra/modules/api/api.tf::aws_api_gateway_usage_plan.this`, `backend/tests/test_infra_api_static.py::test_usage_plan_has_limits_and_is_gated` | Medium | Code (set `create_usage_plan` and issue per-tenant keys) |
| G-API-3 | No reserved concurrency on any function (`reserved_concurrency` empty). The apply role may now set it (`apply_deploy.tf`), but the dev stack passes none. | `infra/modules/api/variables.tf`, `infra/modules/api/lambda.tf::aws_lambda_function.function`, `infra/bootstrap/apply_deploy.tf` | Medium | Code (set values in `infra/envs/dev`) |
| G-API-4 | No per-tenant rate limit on report download links. | `docs/reports.md` | Low | Code (with G-API-1) |

## Data lifecycle, retention and backup

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-DATA-2 | The retention period is not decided: `RETENTION_DAYS` defaults to 30 and the S3 expiries follow it (results and reports 37 days, uploads 7 days). All are placeholders pending CloudThat. | `backend/src/migrateiq/common/settings.py`, `docs/decisions.md`, `docs/assessment-flow.md` | Medium | CloudThat |
| G-DATA-6 | No customer-initiated deletion or tenant offboarding: no API or runbook deletes a tenant's items and objects on request. Deletion relies on TTL and bucket lifecycle (30 to 37 days at the default), and a deleted Cognito user leaves an orphaned tenant until retention removes it. | `backend/src/migrateiq/common/tenancy.py::TenantRepository`, `docs/assessment-flow.md`, `docs/self-signup.md` | Medium | CloudThat (policy) + Code |
| G-DATA-7 | No recovery objectives (RPO, RTO) and no periodic restore test of DynamoDB PITR or S3 versions. | `infra/modules/data/main.tf::aws_dynamodb_table.app` | Medium | CloudThat (objectives) + Human (restore test evidence) |
| G-DATA-8 | Dev items written under the old `ttl` attribute name are never deleted by DynamoDB (reads answer 410 once past retention). Cleaning them up deletes data, so it is the owner's decision (backlog H7). Whether DynamoDB TTL deletion works on `expires_at` has not been observed. | `docs/backlog.md`, `docs/assessment-flow.md`, `backend/tests/test_table_schema.py::test_terraform_table_ttl_uses_the_repository_ttl_attribute` | Low | Human (decide: cleanup, backfill or leave) |

## Upload scanning (verify items)

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-SCAN-1 | The maximum object size GuardDuty scans, and the status of an object over it, are unverified against the 10 MiB upload limit. | `docs/e2e-runbook-notes.md`, `docs/product-plan.md` (section 7) | Medium | Human |
| G-SCAN-2 | The protection plan ARN format used in the bootstrap policies is unverified. | `docs/e2e-runbook-notes.md`, `infra/bootstrap/apply_scan.tf` | Low | Human |
| G-SCAN-4 | The uploads bucket policy denies (`NoReadUnlessClean` and the tag denies) are not exercised by any test (moto does not enforce bucket policies); also unverified: role ARN vs session ARN in `aws:PrincipalArn`, the validation object's encryption header, objects outside `incoming/`. | `docs/assessment-flow.md`, `infra/modules/storage/README.md` | Medium | Human (post-apply checklist (a) to (j)) |

## Pricing (rule 13)

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-PRC-2 | The snapshot is for `ap-south-1` and prices 683 instance types, but records 218 coverage gaps (for example instance families that sizing does not support). How many real customer inventories are fully priced is unverified, because no sanitised real RVTools export has been supplied (backlog A5, H3). | `backend/src/migrateiq/core/price_snapshot.json`, `docs/backlog.md` | Medium | Human (supply an export) + Code |
| G-PRC-3 | The committed snapshot is refused once it is 35 days old (`MAX_SNAPSHOT_AGE`; generated 2026-12-18, so from 2027-01-22) and the refresh is a manual script run needing AWS credentials. After that date no assessment can complete (503) until a person refreshes it, and nothing alerts when the snapshot is close to expiry. | `backend/src/migrateiq/core/price_snapshot.py`, `scripts/build_price_snapshot.py`, `backend/tests/test_price_snapshot.py::test_stale_snapshot_is_refused` | High (functional) | Human (refresh on schedule) + Code (expiry alarm; scheduled refresh if CloudThat accepts the credentials it needs) |
| G-PRC-4 | Savings Plan rates are not in the AWS Price List API, so the snapshot has none and every Savings Plan figure in results and reports is withheld ("Not available" with a reason). The on-demand comparison is complete; the Savings Plan comparison does not exist. | `docs/reports.md`, `backend/src/migrateiq/core/tco.py::suppress_unavailable_savings_plan`, `backend/tests/test_tco.py::test_a_mixed_estate_gives_no_savings_plan_figures` | Low | CloudThat (accept, or source rates another way) |

## Web hosting (dev on Cloudflare Pages)

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-HOST-1 | No WAF and no rate limiting on `pages.dev`. Cloudflare WAF and rate limits need a zone, which needs a custom domain on Cloudflare DNS. The AWS web ACL for CloudFront is defined in code but not created while CloudFront is off (it would attach to nothing and cost about 9 USD a month). Pages serves static files only, and the API has its own WAF, throttling and authorizer. | `docs/web-hosting.md`, `infra/modules/web/waf.tf::aws_wafv2_web_acl.web` | Medium | CloudThat (custom domain) or Code (switch to CloudFront once AWS verifies the account) |
| G-HOST-2 | No access logs for the web app: Pages offers none on `pages.dev`, and CloudFront standard logging is not configured. | `docs/web-hosting.md` | Medium | CloudThat (custom domain) or Code (CloudFront once AWS verifies the account), as G-HOST-1 |
| G-HOST-3 | A third party serves and publishes the app. A compromised Cloudflare account, or its stored API token (GitHub secret, Pages Edit on one account), could serve altered JavaScript; that is the real risk. `npx wrangler@<exact version>` fetches its dependencies at run time with no lockfile, in a job with no AWS credentials. The verified hashes, allow-listed site layout and token scope reduce the risk and do not remove it. | `docs/web-hosting.md`, `.github/workflows/deploy-dev.yml`, `backend/tests/test_infra_deploy_static.py::test_pages_publish_verifies_both_hashes_and_the_site_layout_before_wrangler_runs` | Medium | CloudThat (accept for dev; prod decision) + Human (token scope and rotation evidence) |
| G-HOST-4 | The TLS floor and the HTTP-to-HTTPS redirect on `pages.dev` are Cloudflare-managed and cannot be asserted or configured from this repository. HSTS is sent by `_headers`; preload is off on a shared public suffix. | `docs/web-hosting.md`, `infra/modules/web/security_headers.json` | Low | Human (scan evidence) or a custom domain |

## Supply chain and disclosure

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-SUP-1 | boto3 is supplied by the Lambda runtime, so the deployed version can drift from the tested pin. | `docs/assessment-flow.md`, `backend/tests/test_requirements.py::test_boto3_is_deliberately_not_packaged` | Low | Code (smoke test or package boto3) |
| G-SUP-2 | Security mailbox in SECURITY.md is `TODO`; private vulnerability reporting is the only channel and must be enabled on the repository. | `SECURITY.md` | Medium | Human + CloudThat |
| G-SUP-3 | Dependabot covers GitHub Actions, two pip directories and five Terraform directories, but not npm (`frontend/`) or the Terraform modules `alarms`, `api`, `artifacts`, `scan` and `web`; CI has no dependency audit step for npm. `npx wrangler@<exact version>` in the publish job is version-pinned only and needs a manual bump. | `.github/dependabot.yml`, `.github/workflows/deploy-dev.yml` | Low | Code (protected path) |

## Authentication

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-AUTH-1 | Cognito sends email with the default Cognito sender (`COGNITO_DEFAULT`), about 50 messages a day. With open sign-up an attacker can exhaust it (sign-up, resend, forgot password), which also blocks password resets for admin-created users, and can cause confirmation mail to third parties. Move to SES before production. | `infra/modules/auth/main.tf::aws_cognito_user_pool.this`, `docs/self-signup.md` | High | Code + CloudThat (sending domain) |
| G-AUTH-2 | No CAPTCHA or bot protection on sign-up. Cognito advanced security (`ENFORCED`) gives risk scoring only. A WAF or CAPTCHA in front of Cognito is needed before production. | `docs/self-signup.md`, `infra/modules/auth/main.tf::aws_cognito_user_pool.this` | High | Code (CAPTCHA or WAF on sign-up) + CloudThat |
| G-AUTH-3 | No per-account or global caps on uploads, assessments or storage, and no AWS budget alarm; cost scales with the number of sign-ups (overlaps G-API-1). | `docs/self-signup.md`, `infra/modules/api/api.tf::aws_api_gateway_usage_plan.this` | High | CloudThat (caps, budget) + Code (budget alarm, quotas) |
| G-AUTH-4 | No email-domain allowlist or invitation step: anyone with an email address can sign up. One user is one tenant (no multi-user tenants; a colleague gets a separate, empty tenant), unconfirmed sign-ups are removed by Cognito only after a limited time, and confirmed but unused accounts are never cleaned up. The `t-` tenant prefix is reserved for derived tenants and administrators must never assign it (the trigger refuses a mismatching stored value). | `docs/self-signup.md`, `backend/tests/test_pre_token_generation.py::test_a_stored_tenant_in_the_derived_namespace_must_be_the_users_own` | Medium | CloudThat (product decision) + Code |

## Reports

| Id | Gap or risk | Source | Severity | Closes by |
|---|---|---|---|---|
| G-RPT-1 | PDF limits: characters outside Windows-1252 print as `?` (the CSV keeps them), and the PDF has no embedded fonts, so it is not PDF/A. | `docs/reports.md`, `backend/src/migrateiq/core/report.py::build_pdf` | Low | Accepted for the MVP; CloudThat if PDF/A is required |

## Open work item

| Id | Item | Source | Severity | Closes by |
|---|---|---|---|---|
| G-PEND-4 | The end-to-end runbook (`docs/runbooks/e2e-dev.md`) has been run against dev by a person only in part (`docs/ftr/evidence/e2e-dev-2026-12-21.md`: sign-up with MFA, the tenant claim, a clean file to both reports, formula input refused, EICAR rejected, the scan alarm email, a cross-tenant page read, the expired result (410) on the assessment page, the planted foreign key raising the tenant isolation and API 5XX alarms, a wrong TOTP code refused, and the live response headers). Not yet run: past TTL (404, runbook 5b), the 410 on the report links, the other alarms (429, WAF rate, DLQ, Lambda errors and throttles, scan failed) and the scan failed statuses (`UNSUPPORTED`, `ACCESS_DENIED`, `FAILED`), reading the `tenant_isolation_violation` log line, the API-level cross-tenant calls on reports and start with the log check, browser storage empty, the second user's claim, report link expiry, the CSV output escaping in a spreadsheet, the EICAR object unreadable and the bucket controls (G-SCAN-4), and the GuardDuty size limit (G-SCAN-1). Until these are run, the controls they cover are proven by code and tests only. | `docs/product-plan.md` (section 8), `docs/runbooks/e2e-dev.md`, `docs/backlog.md` | High | Human (run the remaining steps and record the results) |

## Stale documentation found while building this pack

| Id | Item | Source | Severity | Closes by |
|---|---|---|---|---|
| G-DOC-1 | The "Open gaps" list in `docs/assessment-flow.md` still lists the pricing provider, asynchronous processing, and the `tenant_isolation_violation` alarm, which are closed in code, and `docs/api-module.md` still lists the worker mapping, usage plan and X-Ray as blocked by the apply role. The remaining items there are carried above. | `docs/assessment-flow.md`, `docs/api-module.md` | Low | Code (docs) |
| G-DOC-2 | The repository README status line still says "Repository foundation only ... Application code is not added yet"; `docs/product-plan.md` sections 3 and 7 and the `docs/backlog.md` human list (H1 refers to PR #27, merged) predate T1-5, T2-4 and the price snapshot. | `README.md`, `docs/product-plan.md`, `docs/backlog.md` | Low | Code (docs) |

## Closed since the first draft

Closed in code means a test or workflow on `main` proves the change; those closures were not observed in the running account unless the row says so. Closed by live observation means a person saw the running dev account behave as required, recorded in the evidence file the row cites; the rest of the end-to-end run is still open (G-PEND-4).

| Id | What closed | Evidence | Remaining |
|---|---|---|---|
| G-DATA-1 | The TTL attribute mismatch: the table and the backend both use `expires_at`, and a test compares them. | `backend/tests/test_table_schema.py::test_terraform_table_ttl_uses_the_repository_ttl_attribute` | Legacy items: G-DATA-8 |
| G-DATA-3, G-DATA-4, G-DATA-5 | Results and reports expire under `results/` at retention plus a 7-day margin, abandoned uploads under `incoming/` after 7 days, noncurrent versions after 1 day. | `backend/tests/test_infra_storage_static.py::test_results_expire_under_results_after_retention_plus_margin`, `backend/tests/test_infra_storage_static.py::test_uploads_expire_under_incoming` | Values pending CloudThat: G-DATA-2 |
| G-PRC-1 | A sealed AWS Price List snapshot is committed. | `backend/src/migrateiq/core/price_snapshot.json`, `backend/tests/test_pricing_source.py::test_valid_snapshot_gives_the_real_provider` | Staleness and coverage: G-PRC-2, G-PRC-3 |
| G-API-5 | The worker event source mapping defaults to on and the apply role may create it. | `infra/envs/dev/variables.tf`, `infra/bootstrap/apply_deploy.tf`, `docs/ftr/evidence/e2e-dev-2026-12-21.md` | Consumption observed on dev (a clean upload completed); DLQ flow not observed: G-PEND-4 |
| G-PEND-1 | The frontend exists, with in-memory tokens and a CSP test against the built page. | `frontend/tests/csp.test.ts::has no inline script: every script element has a same-origin src` | Live headers observed (G-HOST-5, G-HOST-6 closed) |
| G-PEND-2 | Packaging, the artifact bucket and the deploy workflow are on `main`, and `module.api` is instantiated by the deploy workflow. | `.github/workflows/deploy-dev.yml`, `infra/envs/dev/main.tf` | Prod deploy: G-ACC-1 |
| G-PEND-3 | Lifecycle rules (T2-7). | `infra/modules/storage/main.tf::aws_s3_bucket_lifecycle_configuration.data` | |
| G-LOG-3 | Closed by live observation (`docs/ftr/evidence/e2e-dev-2026-12-21.md`): the scan threats alarm email was delivered through the topic encrypted with the customer managed key, so the `aws:SourceAccount` condition for `cloudwatch.amazonaws.com` in the alarm key policy lets CloudWatch publish. | `infra/modules/alarms/main.tf::data.aws_iam_policy_document.key`, `docs/alarms.md`, `docs/ftr/evidence/e2e-dev-2026-12-21.md` | Alarm history not read; on-call reader: G-LOG-4 |
| G-LOG-7 | Closed by live observation (`docs/ftr/evidence/e2e-dev-2026-12-21.md`): `AWS/Events` `TriggeredRules` is emitted for the scan threats rule, which has no target, and the alarm on it went from `OK` to `ALARM`. | `infra/modules/scan/main.tf::aws_cloudwatch_event_rule.scan`, `docs/e2e-runbook-notes.md`, `docs/ftr/evidence/e2e-dev-2026-12-21.md` | The scan failed alarm has not been seen to fire: G-PEND-4 |
| G-SCAN-3 | Closed by live observation (`docs/ftr/evidence/e2e-dev-2026-12-21.md`): the threats rule matched the GuardDuty Malware Protection scan result event for an EICAR upload, so the event source, detail type, bucket name and `scanResultStatus` fields the rules use are right. | `infra/modules/scan/main.tf::aws_cloudwatch_event_rule.scan`, `docs/e2e-runbook-notes.md`, `docs/ftr/evidence/e2e-dev-2026-12-21.md` | Only `THREATS_FOUND` was matched live; the failed status values (`UNSUPPORTED`, `ACCESS_DENIED`, `FAILED`) and the scan failed alarm remain unverified: G-PEND-4 |
| G-AUTH-5 | Closed by live observation (`docs/ftr/evidence/e2e-dev-2026-12-21.md`): the sign-up acceptance steps in `docs/self-signup.md` were run on dev: sign up, confirm by email, enrol TOTP, sign in, decode the ID token locally (`token_use` `id`, `custom:tenant_id` equal to `t-` plus `sub`); the API accepted the token, a wrong TOTP code was refused, and a second sign-up was refused access to the first tenant's assessment (the second user's claim was not decoded). The rollout (invoke permission before the trigger) is therefore in place. | `docs/self-signup.md`, `infra/modules/auth/pre_token.tf::aws_lambda_permission.pre_token`, `docs/ftr/evidence/e2e-dev-2026-12-21.md` | Second user's claim not decoded: G-PEND-4 |
| G-HOST-5 | Closed by live observation (`docs/ftr/evidence/e2e-dev-2026-12-21.md`): the orchestrator captured the `pages.dev` response headers with `curl` on `/`, `/assets/`, `/config.json` and an unknown route. CSP (with `connect-src` limited to self, the API, Cognito and the upload origin), HSTS, X-Frame-Options, nosniff, Referrer-Policy, Permissions-Policy and Cache-Control match `infra/modules/web/security_headers.json`. | `scripts/render_pages_headers.py`, `infra/modules/web/security_headers.json`, `docs/ftr/evidence/e2e-dev-2026-12-21.md` | Wildcard `Access-Control-Allow-Origin` found and removed: G-HOST-6 (closed) |
| G-HOST-6 | Closed by live observation (`docs/ftr/evidence/e2e-dev-2026-12-21.md`): every `pages.dev` response first carried `Access-Control-Allow-Origin: *` (a Cloudflare Pages default, against CLAUDE.md rule 10). PR #46 detaches it in `_headers`; after the deploy the orchestrator re-checked `/`, `/config.json`, `/assets/` and `/auth/callback` with `curl` and found no `Access-Control-Allow-Origin`, with HSTS, CSP and `X-Frame-Options: DENY` still present. | `scripts/render_pages_headers.py`, `backend/tests/test_render_pages_headers.py::test_the_pages_default_wildcard_cors_header_is_removed`, `docs/ftr/evidence/e2e-dev-2026-12-21.md` | |
