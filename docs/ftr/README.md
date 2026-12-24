# FTR evidence pack

Evidence for the AWS Foundational Technical Review (work item T1-6 in `docs/product-plan.md`).

- Generated: 2026-12-21
- Reflects: `main` at commit `f55948f6ce452c71d7e8e493daecadf191919b07`
  ("feat(alarms): subscribe the alarm email from the ALARM_EMAIL secret (#45)")
- Status: **third draft, with the first live results.** Every Met row cites a file and a test or CI
  job. The end-to-end runbook `docs/runbooks/e2e-dev.md` has been run against dev in part by the
  owner (2026-12-18 and 2026-12-21), recorded in `docs/ftr/evidence/e2e-dev-2026-12-21.md`; that run
  closed G-LOG-3, G-LOG-7, G-SCAN-3, G-AUTH-5 and G-HOST-5 (the header capture was made by the
  orchestrator), and found and closed G-HOST-6 (a wildcard CORS header on `pages.dev`, removed by
  PR #46 and re-checked live). The rest of the run (G-PEND-4) and the 12 "Needs
  human evidence" controls are the owner's. Re-run this refresh after the remaining steps.

Control counts (checked by the test): 98 controls, of which 50 Met, 22 Partially met, 13 Gap,
12 Needs human evidence and 1 Not applicable.

## Contents

| File | What it holds |
|---|---|
| `docs/ftr/architecture.md` | Architecture diagram, trust boundaries, upload to report data flow, and the authentication flow (Mermaid). |
| `docs/ftr/controls.md` | Each FTR control area mapped to the file, Terraform resource or test that implements it, with a status. |
| `docs/ftr/gaps.md` | Every known gap, unverified assumption and accepted risk, with source, severity and what closes it. |
| `docs/ftr/evidence/` | Dated records of live observations of the running dev account (`docs/ftr/evidence/e2e-dev-2026-12-21.md`: the first, partial end-to-end run; `docs/ftr/evidence/security-2026-12-22.md`: the security test round; `docs/ftr/evidence/security-2026-12-24.md`: the connect feature, without a sign-in). They hold no account ID, email address, ARN, token, user, assessment or correlation ID; screenshots and emails stay with the owner, outside the repository. |

## Rules this pack follows

- A control is **Met** only when the repository implements it and the row names the evidence.
  Anything not yet met is **Gap** or **Partially met**, with an id in `docs/ftr/gaps.md`.
- Controls that can only be shown outside the repository (root MFA, account contacts, CloudTrail,
  incident response contact, support plan) are **Needs human evidence** and are never counted as
  met. The notes in `docs/ftr/controls.md` say exactly what to provide.
- A **Met** row is proven by code, a test or a CI job on `main`. It is not an observation of the
  deployed system. A live observation is recorded in `docs/ftr/evidence/` and cited in a row's
  notes or a closed gap; it can close a gap that only an observation could close, but it never
  replaces the code or test proof of a Met row. Where a control also depends on what a third party does (Cloudflare Pages
  headers and TLS), the row says so and is at most **Partially met**.
- Dev serves the web app from Cloudflare Pages; the CloudFront distribution is code-gated off
  (`enable_cloudfront`), so CloudFront-only controls are not claimed (`docs/web-hosting.md`).
- `backend/tests/test_ftr_evidence.py` parses `docs/ftr/controls.md`, `docs/ftr/gaps.md`, this
  directory's other files and the files under `docs/ftr/evidence/` (the pack and the evidence
  files must hold no account ID, ARN, UUID, token, API host, Cognito pool ID or tenant ID; evidence
  files also no email address or unsubscribe link) and fails if any backtick reference to a repository path, Terraform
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
4. When a person runs runbook steps against dev, add a dated file under `docs/ftr/evidence/` with
   expected and observed results and no identifiers, cite it from the rows it supports, and close
   only the gaps the observations actually close.
5. Update the date and commit at the top of this file.
