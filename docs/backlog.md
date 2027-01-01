# MigrateIQ backlog (status: todo / doing / done / blocked-human)

Item IDs follow `docs/product-plan.md` section 4. Updated 2026-12-22 by the orchestrator.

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
| T2-8 End-to-end runbook | written; first live run partial (`docs/ftr/evidence/e2e-dev-2026-12-21.md`), open checks are H6 | #47 |

## Human only
- H1 done: PR #27 merged and `infra/bootstrap/apply.sh` run (latest apply after #49, second plan no changes).
- H2 done for the 2026-12-18 snapshot (#40). Replaced by the regional snapshots of 2026-12-22 (T5-13); the next refresh is T5-14.
- H3 Supply a sanitised RVTools export.
- H4 done 2026-12-21.
- H5 CloudThat decisions: retention (30 days default), upload expiry (7 days), quotas, company accounts.
- H6 Execute the end-to-end runbook against dev (T2-8) and supply FTR evidence that lives outside the repository (root MFA, CloudTrail, contacts, incident response).
- H7 Approve or decline a one-off cleanup of dev items written under the old `ttl` attribute name (deletes data).

## Added 2026-12-18
| ID | Item | Status | PR |
|---|---|---|---|
| T3-1 | Serve dev web app from Cloudflare Pages; CloudFront switchable | done, live at the dev pages.dev address | #34 |
| T3-2 | Self sign-up with a server-assigned tenant | done, deployed (verify token claim) | #38, #39 |
| T3-3 | Price snapshot; report download and Savings Plan fixes | done, verified live | #40, #41 |

## Added 2026-12-21
**Phase-0 closed by the owner on 2026-12-22.** The last check (T5-12) passed on 2026-12-23.

Phase-0 (pilot) is on-premises to AWS only: RVTools-style CSV or XLSX inventory in; TCO and per-service monthly cost out; export as PDF and CSV. Phase-1 (AWS to AWS) starts only once Phase-0 is complete, passes every security check and gives accurate results on complex inventories; the owner's further features belong to Phase-1 onwards and are discussed first (2026-12-22).

| ID | Item | Status | PR |
|---|---|---|---|
| T4-1 | Alarms: rejections, object version, price snapshot expiring and refused (G-LOG-6, G-PRC-3 code) | done, deployed | #48 |
| T4-2 | Bootstrap: boundary `DeleteAssessmentObjects`, `kms:DeleteAlias` on tagged dev keys | done, applied | #49 |
| T4-3 | Cost: unused CloudFront WAF, web key and web bucket gated on `enable_cloudfront` and destroyed on dev (about 10 USD a month) | done, deployed | #50, #51, #52 |
| T4-4 | Customer deletion of one assessment (`DELETE /assessments/{id}`, G-DATA-6 part) | done, deployed; the owner has deleted an assessment on dev | #53, #55 |
| T4-5 | Logs CMK (G-ENC-2) | declined (cost, owner) | - |
| T4-6 | Accuracy on complex inventories: cheapest-fit sizing, licence gaps flagged, complex RVTools parsing, approved defaults as explained assumptions, per-service monthly summary | done; checked independently (T5-10) | #57, #61, #62 |
| T4-7 | Real sanitised RVTools export to prove accuracy (A5) | deferred: the owner has none; the first pilot customer's export is the final check, before anyone relies on that report. Phase-0 closed on T5-10 instead (owner, 2026-12-22) | - |

## Added 2026-12-22
| ID | Item | Status | PR |
|---|---|---|---|
| T5-1 | Public landing page; direct Cognito sign-up from it | done, live | #59, #60 |
| T5-2 | Signed-in app shell, sidebar with four migration options, On-Prem overview | done, live | #64, #66 |
| T5-3 | Styled Cognito sign-in and sign-up pages (managed login version 2) | done, live; checklist in `docs/self-signup.md` open (T5-7) | #63, #65 |
| T5-4 | History of the last 7 days (`GET /assessments` and its page) | done, live; the owner saw their real assessments listed (2026-12-22) | #67, #68 |
| T5-5 | A page for each migration option; AWS, Azure and GCP marked "Coming soon" | done, live | #68 |
| T5-6 | Running assessments remembered across pages | done, live | #69 |
| T5-7 | Owner's test round (2026-12-22): History, running label, new sign-up, wrong password, reset, sign-out and a made-up 46-server RVTools file all passed; it found codes in the Notes column (#70) and cut-off text in the reports (T5-9) | done; a real export stays open as T4-7 (the owner has none yet) | #70 |
| T5-8 | Security testing of the pilot on dev (2026-12-22, `docs/ftr/evidence/security-2026-12-22.md`): run, including the access token check (2.5); what was not tested is listed there; no access-control, tenant or upload failure; three low findings: the owner accepted G-HOST-7 and asked for G-API-6 and G-ENC-6 to be fixed | done: both fixes checked on dev | - |
| T5-9 | Reports: assumptions and the disclaimer were cut at 256 characters, PDF headings and operating systems shortened to "..." | done, live | #71 |
| T5-10 | Accuracy check in place of a real export: today's AWS price list against all 683 types in the snapshot (no difference), and a made-up 594-row export against a separate calculation (575 servers: 569 equal to the cent, 5 differ because `x1e` is excluded on purpose, 1 because `u-6tb1` is missing). Found and fixed: vCLS VMs and unreadable entries rejected the whole file | done, deployed; the owner's own check is T5-12 | #76 |
| T5-11 | Read the `u-*tb1` names in `scripts/build_price_snapshot.py` | done with T5-13 | #78 |
| T5-12 | Owner's check: upload the 5-server file on dev (expected total 1,070.14 USD, 4 rows left out) and compare the 5 servers with the AWS Pricing Calculator | done on 2026-12-23: 1,070.14 USD on dev and in the calculator, all 5 servers equal to the cent | - |
| T5-13 | The user chooses the AWS Region for prices before starting an assessment (missed in the Phase-0 scope; owner request): 35 regional snapshots built from the public AWS price list, region on the page and in both reports | done, deployed; a signed-in run is part of T5-12 | #78 |
| T5-14 | Refresh all regional snapshots monthly with `scripts/build_price_snapshot.py`, together with `build_service_prices.py` and `build_azure_prices.py` (no AWS credentials needed). The ones of 2026-12-22 are refused from 2027-01-26 | open; next by 2027-01-19 | - |

### Phase-1: AWS to AWS (`docs/phase-1-plan.md`)

| ID | Item | Status | PR |
|---|---|---|---|
| P1-1 | Collector script, inventory reader, upload and page | done, live | #84, #87 |
| P1-2 | Service prices for 35 Regions | done, live | - |
| P1-3 | Savings and move comparison, API and pages | done, live | #91, #92 |
| P1-4 | Owner's first real account (2026-12-23): the costs matched the bill. Found: no report download, one history for both products, old costs on new disks, a move headline from almost no cost, reload losing the page | done, live; the owner confirmed reports, separate histories and reload | #93 |
| P1-5 | A real account with databases, Savings Plans and reservations: their names in Cost Explorer are not checked on a real bill yet | open; needs a customer's agreement | - |
| P1-6 | Stage 4, connecting an account directly: design in `aws-connect-design.md` | done, live. Security test without a sign-in passed (`ftr/evidence/security-2026-12-24.md`). **Open: the real run on a second account.** The owner postponed it on 2026-12-24 (no second account yet). The feature is not offered to customers before it passes | #94, #95, #96 |
| P1-7 | Stage 5, wave 2: load balancers, NAT gateways, addresses, snapshots, EFS, data transfer. Design in `aws-wave-2-design.md` | done 2026-12-24 in three pull requests. Not yet compared with a real bill that has these services | - |
| P1-9 | Stage 5, wave 3, and stage 6 (accuracy check with a real bill) | open, after Phase-2 has started: the owner's order of 2026-12-24 is wave 2, then Phase-2 | - |
| P2-1 | Phase-2, Azure to AWS: decisions and plan (`phase-2-plan.md`) | done, approved 2026-12-24 | - |
| P2-2 | Azure stage 1: file format, strict reader, read-only script | done, tested only against a simulated Azure | - |
| P2-4 | Azure stage 3, before stage 2: mapping to AWS services and cost (`azure-move.md`) | done, not checked with a real bill | - |
| P2-5 | Azure stage 2: an estimate at Azure's list prices, only for files without a cost (`azure-move.md`) | done | - |
| P2-7 | The exchange rate for Azure bills that are not in USD, when Azure gives no USD figure | open | - |
| P2-8 | Azure stage 6: connect an Azure account (`azure-connect-design.md`). Records, API, page and faster script are done and switched off | the sign-in waits for the proof in `azure-connect-proof.md`, by the owner | - |
| P2-6 | Azure stage 4: page, reports, and the download of the script with its checksum (`azure-assessment-design.md`) | done with the label Preview until a real bill is checked | - |
| P2-3 | A personal Azure account for the real test. Resources running before 31 December, the run on 6 January or later, when the costs of December are final | with the owner | - |
| P2-9 | Azure bill: no false saving from paid extras of databases and disks (speed, replicas, extended support, bursting) | done 2027-01-01 | - |
| P2-10 | Azure script and format: cost by meter for databases and disks, so that paid extras are an amount of their own | open | - |
| P1-10 | AWS to AWS: the RDS gp3 speed included from 400 GiB (`rds_speed`), as in the Azure mapping. Today 3,000 IOPS for every size | open | - |
| P3-1 | Phase-3, Google Cloud to AWS: plan (`phase-3-plan.md`) | done, approved 2026-12-28 | - |
| P3-2 | Google stage 1: file format and strict reader | done, reviewed | - |
| P3-3 | Google stage 2: move the common parts out of the Azure code | done, reviewed | - |
| P3-4 | Google stages 3 to 7: script, list prices, mapping, API and reports, page | open; list prices need the owner's API key | - |
| P3-5 | Google stage 8: real test. Needs an own Google Cloud account with the detailed billing export | with the owner | - |
| P1-8 | CSV reports opened with `;` as separator: a name such as `a;=1+1` can become a formula cell. Both products | fixed, `reports.md` | - |

Phase-1 starts after T5-8, on the gate above, with accuracy shown by T5-10 instead of a real export (T4-7). The plan for AWS to AWS is `docs/phase-1-plan.md` (approved 2026-12-22, stage 1 in progress). Azure and GCP come later and still need an inventory tool chosen.
