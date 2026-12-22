# MigrateIQ product plan (MVP by 31 December 2026)

This is the single plan Claude Code works from. Read it with `CLAUDE.md` (the security rules win over
anything here), `docs/backlog.md` (live status) and `docs/decisions.md` (decisions taken so far).
Where this plan and the code disagree, trust the code, and fix the plan in the same PR.

## 1. What the product is

A customer signs in (Cognito, MFA), uploads a server inventory (RVTools `.xlsx` or CSV), and gets a
right-sized AWS migration assessment: readiness findings, instance sizing, a TCO comparison against
the current estate, and a downloadable PDF and CSV report. It is multi-tenant SaaS on AWS, and it must
pass the AWS Foundational Technical Review (FTR). Security comes first, speed second.

Out of scope for the MVP: other clouds, connecting a customer's own AWS account, billing and
subscriptions, a prod account. Do not build these. (AWS to AWS, including connecting an account, is
planned in `docs/phase-1-plan.md`.) Note them in `docs/backlog.md` if they come up.

## 2. Architecture (target)

```
Browser (React SPA) -> CloudFront (WAF, OAC, security headers) -> private S3 (static build)
Browser -> API Gateway REST (Cognito ID-token authorizer, WAF, throttling) -> Lambda handlers
Browser -> pre-signed PUT -> S3 uploads bucket (incoming/) -> GuardDuty Malware Protection (tag)
Lambda handlers -> services -> DynamoDB single table (TENANT#<id> keys) + S3 results (results/<tenant>/...)
Worker Lambda (queue or Step Functions) -> parser -> sizing -> pricing -> TCO -> report
Alarms -> SNS (email)
```

Decisions already taken (do not reopen without a written reason in `docs/decisions.md`):

- Tenant ID comes only from the verified Cognito ID token (`common.auth`). Keys are `pk`/`sk`,
  prefixed `TENANT#<id>`. Status changes go through `TenantRepository.transition_status`.
- Uploads are read only after the GuardDuty tag is exactly `NO_THREATS_FOUND`. The flow is
  `get_object_tagging` (no version id) and then `get_object` pinned to that `VersionId`.
  The uploads bucket has versioning enabled (verified live).
- No cost figure from the pricing fixture is ever shown to a customer (rule 13). Until the real Price
  List provider exists, `assessment_start` returns 503 when deployed.
- Account `056793557731`, region `ap-south-1`, standalone, dev only. The existing GuardDuty detector is
  never managed by Terraform. Terraform never declares `aws_s3_bucket_notification` for the uploads
  bucket.

## 3. Current state

Done and applied: bootstrap stack (OIDC roles, permissions boundary, state bucket), auth, storage and
data modules in dev, the uploads bucket scan policy, the scan role, the API Gateway CloudWatch role.
Done and merged in code: parser, sizing, TCO core, the three handlers (`upload_url`, `assessment_start`,
`assessment_get`), services, hash-pinned runtime requirements.
Since merged in code: pricing provider (T1-1), RVTools headers (T1-2), async processing (T1-3),
reports (T1-4, `docs/reports.md`), frontend (T1-5), FTR evidence pack (T1-6, `docs/ftr/`), scan module
(T2-1), bootstrap widening (T2-2), API module (T2-3), packaging and the dev deploy workflow (T2-4),
web hosting (T2-5; dev is served from Cloudflare Pages, CloudFront is gated off), alarms (T2-6, with
the alarm email subscription), lifecycle rules (T2-7), the end-to-end runbook (T2-8,
`docs/runbooks/e2e-dev.md`), self sign-up (`docs/self-signup.md`) and assessment deletion. One
sealed AWS Price List snapshot per commercial Region is committed (`backend/src/migrateiq/core/price_snapshots/`),
so `assessment_start` no longer returns 503 for want of a provider while the snapshot is in date.
Deployed: `main` deploys to dev through GitHub Actions. Not done: the end-to-end runbook has been run
against dev only in part (G-PEND-4 in `docs/ftr/gaps.md`); open gaps are listed in `docs/ftr/gaps.md`.

## 4. Work items

Each item is one branch and one PR. "Acceptance" is what must be true before the PR ships. Every item
also needs tests (negative and cross-tenant cases for anything security-relevant), a self-review of the
diff against `CLAUDE.md`, and an updated `docs/backlog.md`.

### Track T1: application (`backend/`, `frontend/`, `docs/`)

**T1-1 Pricing provider.**
Real AWS Price List provider that reads a build-time snapshot. A script generates the snapshot; a human
runs it (since 2026-12-22 one snapshot per Region, from the public price list, without credentials). The provider is the only code allowed to set
`customer_presentable=true`, with `source` equal to `aws-price-list`. It enforces a maximum snapshot age
and checks a content hash before use.
Acceptance: the fixture provider can never produce a presentable result; a stale or tampered snapshot is
refused; the script prints exactly what the human has to run.

**T1-2 RVTools header handling.**
Verify the column aliases and units against the documented vInfo headers (VM, Powerstate, CPUs, Memory,
Provisioned MiB, In use MiB, OS according to the configuration file, VM UUID). Older exports say MB but
the values are base-2. Matching is case-insensitive and covers both eras. Use a synthetic fixture only.
Acceptance: both header eras parse to the same result; unknown or missing required columns give a clear,
generic error.

**T1-3 Async processing.**
`assessment_start` validates and queues, then returns quickly. A worker does the heavy parse. Keep the
tenant guard, the version pinning and the conditional status transitions. Add expiry of assessments
stuck in `PENDING`, and TTL plus retention fields (the retention period is a configuration value
pending a business decision, so default it conservatively and mark it in `docs/decisions.md`).
Acceptance: a 5,000-row workbook completes without hitting the API timeout; a lost race returns the
stored result; a worker crash leaves the item recoverable.

**T1-4 Report generation.**
PDF and CSV of the assessment (readiness findings, sizing, TCO). Refuse any result whose
`customer_presentable` is false. Escape any cell that starts with `= + - @ \t \r` in every export.
Write the report under the tenant prefix and return a short-lived pre-signed URL. Prefer the standard
library; add at most one pinned dependency and justify it in `docs/decisions.md`.
Acceptance: a fixture-priced result cannot produce a report; a formula-like cell is neutralised; a
cross-tenant download attempt returns 404.

**T1-5 Frontend.**
React, Vite, TypeScript. Cognito sign-in with ID tokens and MFA. Screens: upload (pre-signed POST),
start, status polling, results, report download. Strict CSP with no inline scripts and no third-party
scripts; the API origin comes from build-time configuration. Static build output only.
Acceptance: `npm run lint`, `npm test` and `npm run build` pass; no token is written to `localStorage`;
the CSP is asserted in a test against the built `index.html`.

**T1-6 FTR evidence pack.**
Architecture diagram (Mermaid), data flow and trust boundaries, and a table mapping each FTR control to
the file, test or resource that implements it. A control that is not yet met is listed as a gap, never
as met.
Acceptance: every row points to something that exists in the repository.

### Track T2: infrastructure (`infra/`)

T2 never runs `terraform apply` and never uses AWS credentials. Pipelines apply everything except
`infra/bootstrap`, which a person applies with `infra/bootstrap/apply.sh`.

**T2-1 Scan module.**
GuardDuty Malware Protection plan for the uploads bucket with `object_prefixes = ["incoming/"]`, tags that
satisfy the apply-scan conditions, and alarms on scan failure.
Acceptance: Terraform plan is clean; checklist items (a) to (j) in `infra/modules/storage/README.md`
are carried into the end-to-end runbook.

**T2-2 Bootstrap widening (protected path, human applies).**
Extend the boundary and apply-role policies for what T2-3 to T2-6 need (API Gateway, Lambda, queue or
Step Functions, CloudFront, WAF, SNS, and `s3:GetObjectTagging` plus `s3:GetObjectVersion` on
`incoming/*`). Scope every statement to `migrateiq-dev-*`. Re-verify that the apply role has no path to
`migrateiq-apigw-cloudwatch`. Keep Checkov clean.
Acceptance: a bootstrap plan with no destroy or replace; the PR text lists every new permission and why.

**T2-3 API module.**
REST API with a Cognito ID-token authorizer, request validation, WAF, throttling and usage limits, log
groups with retention, one least-privilege Lambda role per function (all with the permissions
boundary), and the worker. Lambda memory at least 1,769 MB; API timeouts under 29 seconds.
Acceptance: Checkov clean; no `*` action or resource without a comment explaining why AWS requires it.

**T2-4 Packaging and deploy workflow (protected path).**
Hash-pinned runtime zip, Lambda code delivered from S3, actions pinned to full SHAs, minimal
`permissions`, OIDC scoped to repository, branch and environment.
Acceptance: a merge to `main` deploys to dev; no stored AWS keys anywhere.

**T2-5 Web hosting.**
Private S3, CloudFront with OAC and WAF, ACM and WAF in `us-east-1` through a provider alias, the
security headers from rule 10, CORS limited to the app domain.
Acceptance: the bucket is unreachable except through CloudFront; headers asserted by a test.

**T2-6 Alarms.**
KMS-encrypted SNS topic; alarms for scan failures, API 5xx and throttles; a metric filter and alarm for
the `tenant_isolation_violation` log event. A human confirms the email subscription.

**T2-7 Lifecycle rules.**
Expiry for orphaned results and abandoned uploads, and noncurrent-version expiry on the uploads bucket.

**T2-8 End-to-end runbook.**
A document of steps with expected results: a clean file (report produced), an EICAR file through the
real upload flow (rejected, alarm raised), a cross-tenant attempt (404 and a
`tenant_isolation_violation` log), an expired result (410), and sign-in with MFA.

## 5. Order and dependencies

```
T1-1 -> T1-4        T1-2, T1-3 independent        T1-5 needs T2-3 and T2-5 for a live test
T2-1, T2-2 first    T2-3 needs T2-2 applied       T2-5, T2-6 need T2-2 applied
T2-4 after T2-3     T2-8 last (needs everything)  T1-6 can run any time, finalise last
```

## 6. Things only a person can do

1. Merge PRs that touch `infra/bootstrap/`, `.github/`, `.claude/`, `CLAUDE.md` or `scripts/ship.sh`.
2. Run `infra/bootstrap/apply.sh` (admin credentials) after each bootstrap change merges.
3. Run the price snapshot script.
4. Confirm the SNS email subscription.
5. Sign in once with MFA to complete the end-to-end run.
6. Business decisions for CloudThat: pricing, data retention, quotas, and connecting company accounts.
   Ask Sana and IT before any company account is used.

## 7. Known gaps to close before any real customer data

Per-tenant rate limiting and quotas, an alarm target that someone reads, a separate prod account with its
own boundary, a `kms:EncryptionContext:aws:s3:arn` condition on the data key policy, the GuardDuty maximum
object size and plan ARN format (verify), and Mumbai pricing coverage in the snapshot.

Current state of each (details and ids in `docs/ftr/gaps.md`): per-tenant rate limiting and quotas are
not built (G-API-1); the alarm email subscription exists and is confirmed, but nobody is named as on
call (G-LOG-4); there is no prod account (G-ACC-1); the data key policy has no encryption context
condition (G-ENC-4); the GuardDuty size limit and plan ARN format are unverified (G-SCAN-1, G-SCAN-2);
the snapshots cover 35 Regions with recorded coverage gaps, and coverage of real inventories is
unverified (G-PRC-2).

## 8. Definition of done

- Every item above merged, CI green, Checkov clean, tests green in a clean clone.
- The end-to-end runbook has been run against dev by a person and every expected result observed.
- The FTR evidence pack has no row pointing at something missing.
- No rule in `CLAUDE.md` is knowingly unmet; any exception is written down with a reason.
