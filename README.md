# MigrateIQ

MigrateIQ is a multi-tenant SaaS that turns a customer's server inventory
(RVTools `.xlsx` or CSV) into a right-sized AWS migration assessment with a TCO
estimate and a PDF report.

Security is the top priority and the product must pass the AWS Foundational
Technical Review (FTR). See [SECURITY.md](SECURITY.md) for how to report a
vulnerability and [CLAUDE.md](CLAUDE.md) for the engineering rules.

## Status

Repository foundation only: CI skeleton, governance files and the Terraform
bootstrap. Application code is not added yet.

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
infra/modules/      Reusable Terraform modules (planned)
infra/envs/         dev and prod stacks (planned)
backend/            Lambda handlers, core logic, common code, tests (planned)
frontend/           React application (planned)
docs/               Design and compliance documents (planned)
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
