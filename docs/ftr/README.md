# FTR evidence pack

Evidence for the AWS Foundational Technical Review (work item T1-6 in `docs/product-plan.md`).

- Generated: 2026-12-18
- Reflects: `main` at commit `019bc406825f4812318efc8185b7b084ef4e4ac0`
  ("docs: refresh the end-to-end dev runbook for the live stack (#43)")
- Status: **second draft, refreshed against `main`.** Every Met row cites a file and a test or CI
  job. Nothing here records an observation of the running AWS account: the end-to-end run (the runbook
  `docs/runbooks/e2e-dev.md` is on `main` but has not been run by a person, G-PEND-4) and the 12 "Needs human evidence" controls are the owner's. Re-run this refresh after
  the runbook is executed.

Control counts (checked by the test): 98 controls, of which 49 Met, 19 Partially met, 17 Gap,
12 Needs human evidence and 1 Not applicable.

## Contents

| File | What it holds |
|---|---|
| `docs/ftr/architecture.md` | Architecture diagram, trust boundaries, upload to report data flow, and the authentication flow (Mermaid). |
| `docs/ftr/controls.md` | Each FTR control area mapped to the file, Terraform resource or test that implements it, with a status. |
| `docs/ftr/gaps.md` | Every known gap, unverified assumption and accepted risk, with source, severity and what closes it. |

## Rules this pack follows

- A control is **Met** only when the repository implements it and the row names the evidence.
  Anything not yet met is **Gap** or **Partially met**, with an id in `docs/ftr/gaps.md`.
- Controls that can only be shown outside the repository (root MFA, account contacts, CloudTrail,
  incident response contact, support plan) are **Needs human evidence** and are never counted as
  met. The notes in `docs/ftr/controls.md` say exactly what to provide.
- A **Met** row is proven by code, a test or a CI job on `main`. It is not an observation of the
  deployed system. Where a control also depends on what a third party does (Cloudflare Pages
  headers and TLS), the row says so and is at most **Partially met**.
- Dev serves the web app from Cloudflare Pages; the CloudFront distribution is code-gated off
  (`enable_cloudfront`), so CloudFront-only controls are not claimed (`docs/web-hosting.md`).
- `backend/tests/test_ftr_evidence.py` parses `docs/ftr/controls.md`, `docs/ftr/gaps.md` and this
  directory's other files and fails if any backtick reference to a repository path, Terraform
  address, Python symbol, test name or frontend test title does not exist, if a control row has no
  evidence, if a **Met** row cites no test or workflow, if a status is not one of the five allowed
  values, or if the count of "Needs human evidence" rows changes without this pack being updated. The acceptance line of T1-6, "every row points to
  something that exists in the repository", is therefore checked on every build.

## How to update

1. After a change to a control, a workflow or a gap, update the row and rerun
   `cd backend && python3 -m pytest -q tests/test_ftr_evidence.py`.
2. When a gap closes, change the control's status in `docs/ftr/controls.md` and remove or mark the
   gap row in `docs/ftr/gaps.md` in the same change.
3. When a person supplies evidence for a "Needs human evidence" row, store it outside the
   repository (it may contain account identifiers) and note where in the row.
4. Update the date and commit at the top of this file.
