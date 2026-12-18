# MigrateIQ – Claude Code Guide

MigrateIQ is a multi-tenant SaaS that turns a customer's server inventory (RVTools .xlsx or CSV)
into a right-sized AWS migration assessment with TCO and a PDF report. It must pass the
AWS Foundational Technical Review (FTR). Security is the top priority; speed is second.

## Stack
- Infra: Terraform (infra/), S3 backend with native lockfile, AWS regions ap-south-1 (+ us-east-1 for CloudFront/ACM/WAF)
- Backend: Python 3.12 on AWS Lambda (arm64), Powertools for AWS Lambda, Step Functions, DynamoDB single table, S3, KMS, Cognito, API Gateway REST
- Frontend: React + Vite + TypeScript, served from CloudFront (private S3, OAC) or Cloudflare Pages (static)
- CI/CD: GitHub Actions with OIDC to AWS (no stored keys); main -> dev auto, prod behind environment approval

## Layout
- infra/bootstrap, infra/modules/*, infra/envs/{dev,prod}
- backend/src/migrateiq/handlers  – thin Lambda entry points only: authenticate via `common.auth`, read the body and path through `common.http`, call a service, return. Handlers never index the event and never import boto3.
- backend/src/migrateiq/services  – use cases behind the handlers: request validation, orchestration and AWS calls. They receive a verified `TenantContext` and plain values, never the raw event.
- backend/src/migrateiq/core      – pure business logic (parsing, sizing, pricing, tco, report); no AWS calls here
- backend/src/migrateiq/common    – auth context, tenant guard, logging, errors, settings, AWS clients, HTTP plumbing
- backend/tests, frontend/, docs/

## Commands
- Backend: `cd backend && ruff check --no-cache . && ruff format --check . && pytest -q` (`--no-cache` because ruff caches by file content, not by which modules exist, so a stale cache can hide an import-order error that CI, which starts clean, reports)
- Frontend: `cd frontend && npm ci && npm run lint && npm test && npm run build`
- Infra: `cd infra/envs/dev && terraform fmt -check && terraform validate && checkov -d ../..`
- Never run `terraform apply`, `terraform destroy`, or any `aws` command that changes resources. Deploys happen only via GitHub Actions.

## Security rules (non-negotiable)
1. Tenant ID comes ONLY from the verified Cognito JWT claim (`custom:tenant_id`) via `common.auth`. Never read tenant or user IDs from the request body, query string or path for authorisation. The claim exists only in the Cognito ID token; access tokens do not carry custom attributes. The API Gateway authorizer and the frontend must therefore use ID tokens, and a request without the claim is rejected. A static test (`backend/tests/test_handlers_static.py`) fails the build if a handler, service or `common/http.py` contains an exact identity literal (`tenant_id`, `custom:tenant_id`, `sub`, `username`, `user_id`, `cognito:username`), reads the query string, headers or authorizer, or uses `event` other than as a call argument.
2. Every DynamoDB key is prefixed `TENANT#<tenant_id>`. All data access goes through the tenant-scoped repository in `common`; no raw table access in handlers. The table's key attributes are `pk` (partition, string) and `sk` (sort, string). They are coupled to the repository: defined once as `PK_ATTRIBUTE` and `SK_ATTRIBUTE` in `common/tenancy.py` and used everywhere the repository touches a key. The Terraform table definition must match them, and `tests/test_table_schema.py` fails if the table schema and the repository constants diverge.
3. Every Lambda has its own IAM role with only the specific actions and resource ARNs it needs. No `*` actions, no `*` resources unless the AWS API requires it (document why in a comment). Every `aws_iam_role` must set `permissions_boundary` to the project boundary policy. The only exemptions are `aws_iam_role.plan` and `aws_iam_role.apply` in `infra/bootstrap`, which are protected by explicit denies instead, and `aws_iam_role.apigw_cloudwatch` (`migrateiq-apigw-cloudwatch`) in `infra/bootstrap`, which is exempt only while all three of these hold: it is created by hand in `infra/bootstrap`, the pipeline roles have no path to modify or pass it, and its trust policy names only an AWS service principal. Whenever an apply role policy or the boundary policy changes, re-verify that the apply role has no path to `migrateiq-apigw-cloudwatch`. Every other role must set the boundary.
4. No secrets, keys, tokens or account IDs in code, tests, fixtures, logs or commit messages. Use Secrets Manager / SSM at runtime. The one exception is the bootstrap stack's `backend.tf`, which is the only place the state bucket name and state KMS key ARN are committed; every other stack receives them through `-backend-config`.
5. Validate all input with explicit, strict schemas: standard-library validators that reject unknown fields, wrong types and oversize values. Pydantic and the Powertools parser are not used: they add a compiled dependency, and rule 12 prefers the standard library. Enforce max sizes: request body, upload file, rows, columns, cell length.
6. Uploaded files are untrusted: process only after the GuardDuty malware scan tag is clean; never execute, eval, unpickle or shell out on content; reject macros and archives with suspicious ratios; escape cells beginning with `= + - @ \t \r` in any CSV/XLSX export.
7. Errors returned to clients are generic with a correlation ID. Full detail goes to structured logs only; never log tokens, file contents or PII.
8. All S3 buckets: Block Public Access, SSE-KMS with customer-managed keys, bucket policy denying non-TLS. All DynamoDB tables: KMS, PITR, deletion protection.
9. Pre-signed URLs: shortest practical expiry (minutes), single object key, fixed content type and size limit.
10. Security headers on the web host (CloudFront response headers policy or Cloudflare Pages `_headers`): strict CSP, HSTS, X-Frame-Options DENY, nosniff, Referrer-Policy. CORS allows only the app domain.
11. GitHub Actions: pin third-party actions to full commit SHAs, set minimal `permissions`, use OIDC roles scoped to this repo + branch + environment.
12. Add dependencies only when necessary; pin versions; prefer the standard library.
13. No cost figure derived from the test pricing fixture (`backend/tests/fixtures/pricing_fixture.json`, source `fixture`) may ever be shown to a customer, and the real AWS Price List provider (source `aws-price-list`) must land before any report is generated. Reports and API responses must refuse any result whose `customer_presentable` is false.

## How to work
- Start each task by stating a short plan and the files you will touch; wait for approval on anything touching auth, IAM, tenant isolation or infra.
- Write tests first for security-critical code (tenant guard, upload validation, parser limits) including negative tests for cross-tenant access.
- Keep changes small and focused on one module per session.
- After implementing, review your own diff against the security rules above and list any rule you could not satisfy.
- Use moto for AWS mocks in tests; tests must not call real AWS.

## Autonomy policy
- Decide using the AWS Well-Architected Framework (security first) and log each decision in `docs/decisions.md`.
- Ask the human ONLY for: bootstrap, IAM or permissions-boundary applies; AWS credentials; CloudThat business decisions (pricing, retention, quotas, company accounts); deleting data or resources; weakening any rule in this file.
- Start every branch with `git switch -c <name> origin/main`.
- Before shipping, run a fresh-context review subagent on the diff and fix what it finds.
- Ship only with `scripts/ship.sh`: it pushes, opens the PR, waits for CI and squash-merges only if every check is green. Never run `git push`, `gh pr create` or `gh pr merge` directly; they are denied in `.claude/settings.json`.
- A diff touching `infra/bootstrap/`, `.github/`, `.claude/`, `CLAUDE.md` or `scripts/ship.sh` is never auto-merged: `ship.sh` opens the PR and exits 3 with the manual merge command.
- Never ask the human to run git or gh commands, except that manual merge of a protected-path PR.
