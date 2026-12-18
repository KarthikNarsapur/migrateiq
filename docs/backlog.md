# MigrateIQ backlog (status: todo / doing / done / blocked-human)

Item IDs follow `docs/product-plan.md` section 4. Updated 2026-12-17 by the orchestrator.

## T1 (application)
| Item | Status | PR |
|------|--------|----|
| A1 Autopilot (ship.sh, settings, policy) | done | #15, #17 |
| T1-1 Pricing provider and snapshot script | done (human runs the snapshot script, H2) | #22 |
| T1-2 RVTools header aliases | done | #21 |
| T1-3 Async processing (SQS worker, expiry, retention) | done | #26 |
| T1-4 PDF and CSV reports, short-lived download links | done | #28 |
| T1-5 Frontend (Cognito PKCE, upload, polling, results, reports, runtime config.json) | done | #31 |
| T1-6 FTR evidence pack | doing: draft ready, finalised last | - |
| A5 RVTools alias check against a real sanitised export | blocked-human (H3) | - |

## T2 (infrastructure)
| Item | Status | PR |
|------|--------|----|
| T2-1 Scan module (GuardDuty plan, alarms) | done | #19 |
| T2-2 Bootstrap widening | done, applied | #20 |
| T2-3 API module (Lambdas, REST API, ID-token authorizer, WAF, queue) | done | #24 |
| T2-4 Packaging, artifact bucket, deploy workflow, bootstrap permissions | done (applied; deploys proceed) | #27, #32, #33 |
| T2-5 Web hosting (CloudFront, OAC, WAF, headers) | done; CloudFront blocked by AWS account verification, dev served from Cloudflare Pages instead (see T3-1) | #23 |
| T2-6 Alarms (encrypted SNS topic, 5XX, 429, WAF, DLQ, Lambda, tenant isolation) | done | #25 |
| T2-7 Lifecycle rules and DynamoDB TTL fix | done | #29 |
| T2-8 End-to-end runbook | doing | - |

## Human only
- H1 Merge PR #27 and run `infra/bootstrap/apply.sh`.
- H2 Run the price snapshot script and commit the snapshot.
- H3 Supply a sanitised RVTools export.
- H4 Confirm the SNS alarm email subscription.
- H5 CloudThat decisions: retention (30 days default), upload expiry (7 days), quotas, company accounts.
- H6 Execute the end-to-end runbook against dev (T2-8) and supply FTR evidence that lives outside the repository (root MFA, CloudTrail, contacts, incident response).
- H7 Approve or decline a one-off cleanup of dev items written under the old `ttl` attribute name (deletes data).

## Added 2026-12-18
| ID | Item | Status | PR |
|---|---|---|---|
| T3-1 | Serve dev web app from Cloudflare Pages; CloudFront switchable | done, live at the dev pages.dev address | #34 |
| T3-2 | Self sign-up with a server-assigned tenant | done, deployed (verify token claim) | #38, #39 |
| T3-3 | Price snapshot; report download and Savings Plan fixes | done, verified live | #40, #41 |
