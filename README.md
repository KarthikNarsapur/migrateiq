# MigrateIQ

MigrateIQ is a multi-tenant SaaS that turns a customer's server inventory
(RVTools `.xlsx` or CSV) into a right-sized AWS migration assessment with a TCO
estimate and a PDF report.

Security is the top priority and the product must pass the AWS Foundational
Technical Review (FTR). See [SECURITY.md](SECURITY.md) for how to report a
vulnerability and [CLAUDE.md](CLAUDE.md) for the engineering rules.

## Status

Pilot (Phase 0, on-premises to AWS) closed 2026-12-22 on a single dev account. On
`main`: the backend (RVTools/CSV parser, sizing, AWS Price List snapshot pricing,
TCO, PDF and CSV reports, asynchronous processing through SQS, assessment
deletion), the React frontend with Cognito sign-in and self sign-up, the
Terraform modules (auth, data, storage, scan, api, alarms, artifacts, web) and
the dev stack, the deploy workflow, and the FTR evidence pack in `docs/ftr/`.
Dev deploys from `main` through GitHub Actions; the end-to-end runbook
(`docs/runbooks/e2e-dev.md`) has been run against dev only in part (see
`docs/ftr/gaps.md`, G-PEND-4). Not production ready: see `docs/ftr/gaps.md`.

## Stack

- Infrastructure: Terraform, S3 backend with native lockfile, regions
  `ap-south-1` (plus `us-east-1` for CloudFront, ACM and WAF).
- Backend: Python 3.12 on AWS Lambda (arm64), Powertools for AWS Lambda,
  Step Functions, DynamoDB single table, S3, KMS, Cognito, API Gateway REST.
- Frontend: React, Vite and TypeScript, served from CloudFront (private S3, origin access
  control) or Cloudflare Pages (static); see `docs/web-hosting.md`.
- CI/CD: GitHub Actions with OIDC to AWS (no stored keys). `main` deploys to
  dev automatically; prod is behind an environment approval.

## Layout

```
.github/            CI workflows, CODEOWNERS, Dependabot, hash-pinned CI tool requirements
infra/bootstrap/    State bucket, state KMS key, GitHub OIDC provider and roles (applied once, by a human)
infra/modules/      Reusable Terraform modules (auth, data, storage, scan, api, alarms, artifacts, web)
infra/envs/         The dev stack (no prod stack yet)
backend/            Lambda handlers, services, core logic, common code, tests
frontend/           React application
docs/               Design documents, runbooks and the FTR evidence pack
```

## Commands

```
# Backend
cd backend && ruff check . && ruff format --check . && pytest -q

# Frontend
cd frontend && npm ci && npm run lint && npm test && npm run build

# Infrastructure
cd infra/envs/dev && terraform fmt -check && terraform validate && checkov -d ../..
```

## Deployments

Infrastructure and application deploys run only from GitHub Actions. Do not run
`terraform apply`, `terraform destroy` or any state-changing `aws` command from a
workstation. The single exception is the one-time bootstrap in
[infra/bootstrap](infra/bootstrap/README.md), which a person runs with their own
administrator credentials.

## CI

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`:

- backend lint and test, frontend lint, test and build (skipped until those
  directories exist)
- Terraform format check and validate
- Checkov (Terraform and GitHub Actions)
- Semgrep
- gitleaks over the full history

Workflows default to `permissions: {}`. Third-party actions are pinned to full
commit SHAs, and CI tools are installed from a hash-pinned requirements file.
`pull_request_target` is not used.

## Repository moves

The GitHub owner and repository name are Terraform variables in
`infra/bootstrap`. See the bootstrap README for the steps to move the repository
to another owner.
