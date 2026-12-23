# Architecture, data flow and trust boundaries

Part of the FTR evidence pack (`docs/ftr/README.md`). Every component below links to the
Terraform, workflow or code that defines it. A component that exists in code but is switched off
in dev (CloudFront) is named "off" in the diagram and drawn with a dashed outline (the `off` style); it is not counted as evidence
of a running control in `docs/ftr/controls.md`. The diagrams show the design on `main`. A first, partial end-to-end run on dev
(`docs/ftr/evidence/e2e-dev-2026-12-21.md`) observed sign-up, the clean upload to report flow, the EICAR rejection,
the scan, tenant isolation and API 5XX alarms, the expired-result answer and the live response
headers (one finding, G-HOST-6, fixed and re-checked); the rest of the run is open (G-PEND-4).

Region: `ap-south-1` for the workload; `us-east-1` for the CloudFront-scope WAF and the optional
ACM certificate (provider alias `aws.us_east_1` in `infra/envs/dev/versions.tf`). One standalone dev
account; there is no production account yet (gap G-ACC-1 in `docs/ftr/gaps.md`). The dev web app is
served from Cloudflare Pages (`*.pages.dev`), not from AWS, by owner decision after AWS blocked new
CloudFront resources pending account verification (`docs/web-hosting.md`).

## 1. Architecture

```mermaid
flowchart LR
  subgraph TB0["TB0 Internet (untrusted)"]
    U["Browser<br/>React SPA (tokens in memory only)"]
  end

  subgraph TB6["TB6 Third party (dev web host)"]
    CFP["Cloudflare Pages (pages.dev)<br/>static files + _headers<br/>no WAF, no access logs"]
  end

  subgraph TB1["TB1 AWS edge"]
    CF["CloudFront + OAC (off in dev)<br/>response headers policy"]
    WAFW["WAF (CLOUDFRONT scope, us-east-1)<br/>not created while CloudFront is off"]
    APIGW["API Gateway REST (REGIONAL)<br/>Cognito ID-token authorizer<br/>request validation, throttling"]
    WAFA["WAF (REGIONAL)"]
    COG["Cognito user pool<br/>MFA ON (TOTP), self sign-up"]
    PTG["Lambda pre_token_generation<br/>adds custom:tenant_id = t-sub"]
  end

  subgraph TB2["TB2 Workload account: compute"]
    L1["Lambda upload_url"]
    L2["Lambda assessment_start"]
    L3["Lambda assessment_get"]
    L4["Lambda report_url"]
    L5["Lambda assessment_delete"]
    L6["Lambda assessment_list"]
    L7["Lambda connections"]
    W["Lambda assessment_worker"]
    L8["Lambda account_reader,<br/>connection_test"]
    Q["SQS work queue (KMS)"]
    AQ["SQS account-reads,<br/>connection-tests (KMS)"]
    DLQ["SQS dead-letter queue (KMS)"]
  end

  subgraph TB3["TB3 Workload account: data"]
    S3W["S3 web bucket (KMS)<br/>not created while CloudFront is off"]
    S3U["S3 uploads bucket<br/>incoming/&lt;tenant&gt;/... (KMS, versioned)"]
    S3R["S3 reports bucket<br/>results/&lt;tenant&gt;/... (KMS)"]
    S3L["S3 access-log bucket (SSE-S3)"]
    DDB["DynamoDB single table<br/>pk = TENANT#&lt;id&gt; (KMS, PITR)"]
    KMS["KMS CMKs: data, db, queue,<br/>web, alarms, tfstate"]
  end

  subgraph TB8["TB8 Customer's own AWS account"]
    CR["Role MigrateIQReadOnly<br/>13 read calls, our external ID required"]
  end

  subgraph TB4["TB4 AWS managed security services"]
    GD["GuardDuty Malware Protection for S3<br/>scan role (bootstrap)"]
    EB["EventBridge rules (scan result)"]
    CW["CloudWatch Logs, metric filters, alarms"]
    SNS["SNS alarm topic (KMS)"]
  end

  subgraph TB7["TB7 Artifacts"]
    S3A["S3 artifact bucket (KMS, versioned)<br/>lambda/&lt;commit&gt;/lambda.zip"]
  end

  subgraph TB5["TB5 Delivery pipeline"]
    GH["GitHub Actions deploy-dev<br/>build / prepare-web / deploy / publish-web<br/>OIDC only in deploy"]
    PLAN["Role migrateiq-gha-plan<br/>(pull_request)"]
    APPLY["Role migrateiq-gha-apply<br/>(refs/heads/main)"]
    STATE["Terraform state bucket + key"]
  end

  U -- HTTPS --> CFP
  U -. "HTTPS (CloudFront option, off)" .-> WAFW -.-> CF -. "OAC SigV4" .-> S3W
  U -- "HTTPS + ID token" --> WAFA --> APIGW
  U -- "managed login: code + PKCE, MFA" --> COG
  COG -- "invoke on every token" --> PTG
  APIGW -- verifies JWT --> COG
  APIGW --> L1 & L2 & L3 & L4 & L5 & L6 & L7
  U -- "pre-signed POST (5 min)" --> S3U
  S3U --> GD -- writes scan tag --> S3U
  GD --> EB --> CW
  L1 --> DDB & Q
  L2 --> S3U & DDB & Q
  Q --> W
  Q -- "maxReceiveCount 3" --> DLQ
  W --> S3U & S3R & DDB
  L3 --> DDB & S3R
  L4 --> DDB & S3R
  L5 --> DDB
  L5 -- "delete only" --> S3U
  L5 -- "delete only" --> S3R
  L6 -- "query only" --> DDB
  L7 -- "connection records" --> DDB
  L7 --> AQ & Q
  AQ --> L8
  AQ -- "maxReceiveCount 3" --> DLQ
  L8 -- "AssumeRole, 15 min" --> CR
  L8 -- "write only" --> S3U
  L8 --> DDB
  U -- "pre-signed GET (5 min)" --> S3R
  L1 & L2 & L3 & L4 & L5 & L6 & L7 & L8 & W --> CW
  CW --> SNS -- email --> OPS["Operator (human)"]
  S3U & S3R & S3W --> S3L
  GH --> PLAN & APPLY --> STATE
  classDef off stroke-dasharray: 5 5,color:#666
  class CF,WAFW,S3W off
  GH -- "package, sha256 checked" --> S3A
  S3A --> L1 & L2 & L3 & L4 & L5 & L6 & L7 & L8 & W & PTG
  GH -- "publish job, no AWS credentials" --> CFP
```

Where each component is defined:

| Component | Defined in |
|---|---|
| CloudFront (count-gated, off), OAC, response headers policy | `infra/modules/web/cloudfront.tf` |
| Security headers, one source for both hosts | `infra/modules/web/security_headers.json`, `scripts/render_pages_headers.py` |
| WAF for CloudFront (not created while CloudFront is off) | `infra/modules/web/waf.tf` |
| Web bucket and its key (not created while CloudFront is off; not the dev host) | `infra/modules/web/main.tf` |
| Cloudflare Pages publishing and runtime config | `.github/workflows/deploy-dev.yml`, `scripts/validate_frontend_config.py`, `docs/web-hosting.md` |
| Frontend | `frontend/src/auth/tokenStore.ts`, `frontend/src/auth/oauth.ts`, `frontend/src/api/client.ts` |
| Sign-up trigger (Pre Token Generation Lambda, role, log group) | `infra/modules/auth/pre_token.tf`, `backend/src/migrateiq/handlers/pre_token_generation.py`, `backend/src/migrateiq/common/cognito_trigger.py` |
| Lambda package bucket | `infra/modules/artifacts/main.tf`, `scripts/package_lambda.py`, `scripts/check_plan_scope.py` |
| Price snapshot | `backend/src/migrateiq/core/price_snapshots/ap-south-1.json` (one file per Region), `backend/src/migrateiq/services/pricing_source.py`, `backend/src/migrateiq/core/price_snapshot.py`, `scripts/build_price_snapshot.py` |
| Deploy workflow and plan workflow | `.github/workflows/deploy-dev.yml`, `.github/workflows/terraform-plan.yml`, `.github/workflows/ci.yml` |
| API Gateway, authorizer, validators, stage, usage plan (off) | `infra/modules/api/api.tf` |
| Uploads bucket CORS (the app origin only) | `infra/envs/dev/main.tf` |
| WAF for the API | `infra/modules/api/waf.tf` |
| Lambda functions | `infra/modules/api/lambda.tf`, `infra/modules/api/reader.tf` |
| One IAM role per function | `infra/modules/api/iam.tf` |
| SQS work queue, DLQ, queue key, event source mapping (on by default) | `infra/modules/api/queue.tf` |
| Log groups | `infra/modules/api/logs.tf` |
| Cognito user pool and web client | `infra/modules/auth/main.tf` |
| Uploads, reports and log buckets, data key | `infra/modules/storage/main.tf` |
| DynamoDB table and its key | `infra/modules/data/main.tf` |
| GuardDuty protection plan, EventBridge rules, scan alarms | `infra/modules/scan/main.tf` |
| GuardDuty scan role (created by a person) | `infra/bootstrap/scan_role.tf` |
| Alarms (5XX, 429, WAF rate, DLQ, Lambda errors and throttles, tenant isolation), SNS topic and its key | `infra/modules/alarms/main.tf`, `docs/alarms.md` |
| OIDC provider, plan and apply roles | `infra/bootstrap/github_oidc.tf` |
| Permissions boundary | `infra/bootstrap/boundary.tf` |
| State bucket, state key, bootstrap log bucket | `infra/bootstrap/main.tf` |
| API Gateway CloudWatch role (account setting) | `infra/bootstrap/apigateway_account.tf` |
| Environment wiring | `infra/envs/dev/main.tf` |
| Lambda code | `backend/src/migrateiq/handlers/`, `backend/src/migrateiq/services/`, `backend/src/migrateiq/core/`, `backend/src/migrateiq/common/` |

Not built, and therefore not drawn: a production account and stack, a complete observed run of the
end-to-end runbook (`docs/runbooks/e2e-dev.md`; run in part, `docs/ftr/evidence/e2e-dev-2026-12-21.md`, the rest G-PEND-4), any WAF or access log for the Pages host (G-HOST-1, G-HOST-2), and a CAPTCHA for
sign-up (G-AUTH-2). `infra/envs/dev/main.tf` instantiates `module.api` only when the deploy
workflow supplies the Lambda package (`lambda_artifact_bucket`), so a plain `terraform apply`
without those values creates no API; the dev pipeline always supplies them.

## 2. Trust boundaries

| Id | Boundary | What crosses it | Control at the boundary | Evidence |
|---|---|---|---|---|
| TB0 to TB1 | Internet to AWS edge | Browser HTTPS to API Gateway; managed-login sign-in to Cognito | WAF managed rules and a per-IP rate rule on the API; Cognito threat protection. Sign-up is open, with no CAPTCHA (G-AUTH-2). | `infra/modules/api/waf.tf::aws_wafv2_web_acl.api`, `infra/modules/auth/main.tf::aws_cognito_user_pool.this` |
| TB0 to TB6 | Internet to the static web host | Browser HTTPS to `pages.dev` for HTML, JavaScript, CSS and the public `config.json` | Strict CSP, HSTS and the other rule 10 headers from one shared file, rendered into `_headers`; no customer data passes through the host. No WAF, rate limit or access log, and the TLS floor is Cloudflare-managed (G-HOST-1, G-HOST-2, G-HOST-4). The CloudFront option (off) has a WAF and a response headers policy built from the same file. | `infra/modules/web/security_headers.json`, `scripts/render_pages_headers.py`, `infra/modules/web/waf.tf::aws_wafv2_web_acl.site`, `infra/modules/web/cloudfront.tf::aws_cloudfront_response_headers_policy.web` |
| TB1 to TB2 | API Gateway to Lambda | Requests that carry a Cognito ID token that API Gateway verified | `COGNITO_USER_POOLS` authorizer on every non-OPTIONS method; request models reject unknown fields; each function re-reads the tenant only from the verified `custom:tenant_id` claim via `common.auth`; Lambda invoke permission limited to this API's execution ARN | `infra/modules/api/api.tf::aws_api_gateway_authorizer.cognito`, `backend/src/migrateiq/common/auth.py::get_tenant_context`, `infra/modules/api/lambda.tf::aws_lambda_permission.api` |
| TB0 to TB3 (direct) | Browser to S3 uploads and reports | A pre-signed POST (upload) and a pre-signed GET (report) | 5 minute expiry, one exact key, fixed content type, `content-length-range`, required SSE-KMS key; the uploads and reports bucket policy denies non-TLS and TLS below 1.2 (the web and artifact buckets deny non-TLS only) | `backend/src/migrateiq/services/uploads.py`, `backend/src/migrateiq/services/reports.py`, `infra/modules/storage/main.tf::data.aws_iam_policy_document.data_bucket`, `backend/tests/test_infra_storage_static.py::test_data_bucket_policy_denies_non_tls_and_tls_below_1_2` |
| TB3 untrusted to trusted | Uploaded object to parser | Customer file bytes | Readable only after GuardDuty tags the version `NO_THREATS_FOUND` (bucket policy `NoReadUnlessClean`); read pinned to the tagged `VersionId`; size and type checked before reading; parser rejects formulas, macros, archive bombs | `infra/modules/storage/main.tf`, `backend/src/migrateiq/services/processing.py`, `backend/src/migrateiq/core/_xlsx_safety.py` |
| TB2 to TB3 | Lambda to data stores | DynamoDB items, S3 objects | One role per function under the permissions boundary; DynamoDB through `TenantRepository` only (`TENANT#<id>` keys); `assessment_delete` may only delete: `DeleteItem` (conditional, in the caller's partition) and `s3:DeleteObject` on `incoming/*` and `results/*`, on keys read from the item and matched against the exact tenant and assessment shape, never named by the request; `assessment_worker` may also use `s3:DeleteObject` on `incoming/*`, for the file of an ended AWS account assessment; KMS use only via the owning service (`kms:ViaService`). The IAM `dynamodb:LeadingKeys` condition is `TENANT#*` and does not separate tenants (gap). | `infra/modules/api/iam.tf::aws_iam_role.function`, `backend/src/migrateiq/common/tenancy.py::TenantRepository`, `infra/bootstrap/boundary.tf::aws_iam_policy.boundary` |
| TB4 into TB3 | GuardDuty to uploads bucket | The scan-result tag | Only the scan role may set `GuardDutyMalwareScanStatus` (bucket policy `OnlyGuardDutyCanTagScanStatus`, `DenyScanTagOnUpload`); the role is created by a person and is outside the pipeline's reach | `infra/bootstrap/scan_role.tf::aws_iam_role.scan`, `infra/modules/scan/main.tf::aws_guardduty_malware_protection_plan.uploads` |
| TB4 to human | Alarm topic to operator | Alarm notifications | KMS-encrypted topic, TLS-only topic policy, publish only from this account's `migrateiq-dev-*` alarms; email subscription needs a human confirmation | `infra/modules/alarms/main.tf::aws_sns_topic.alarms` |
| TB5 to account | GitHub Actions to AWS | Terraform plan and apply; the Lambda package upload | OIDC with exact `sub` (repository id and owner id) and `aud`; plan role read only for `pull_request`; apply role only from `refs/heads/main`; apply role explicitly denied changes to its own role, the boundary, the state key and the state buckets. The `deploy` job is the only job with `id-token: write` and runs no npm or Cloudflare call; it checks the build output's SHA-256 before assuming the role. No GitHub environment in the trust (accepted for dev, G-IAM-2). | `infra/bootstrap/github_oidc.tf::aws_iam_role.apply`, `infra/bootstrap/github_oidc.tf::aws_iam_role.plan`, `.github/workflows/deploy-dev.yml` |
| TB2 to TB8 | Reader functions to a customer's AWS account | Temporary credentials of the customer's role, 13 read calls | Server-made external ID per connection, tried without and with a wrong one before every use; own account denied; session policy with the same 13 calls; collector runs in a process of its own | `backend/src/migrateiq/services/account_access.py`, `backend/src/migrateiq/services/account_reading.py`, `infra/bootstrap/account_reader_role.tf` |
| TB5 to TB6 | GitHub Actions to Cloudflare | The static bundle and the Pages project | A separate `publish-web` job holds the Cloudflare token and no AWS credentials; it verifies two hashes and the site layout before running wrangler. The token is a stored secret (G-HOST-3). | `.github/workflows/deploy-dev.yml`, `backend/tests/test_infra_deploy_static.py::test_only_id_token_free_jobs_hold_the_cloudflare_token_and_only_publish_runs_wrangler` |
| TB1 to TB2 (sign-up) | Cognito to the trigger Lambda | The sign-in event; the function returns the tenant claim | Only Cognito from this pool may invoke the function; it reads only the stored attribute and the user's `sub`, never the email, user name or client metadata; a malformed event raises so no token is issued. | `infra/modules/auth/pre_token.tf::aws_lambda_permission.pre_token`, `backend/src/migrateiq/common/cognito_trigger.py`, `backend/tests/test_pre_token_generation.py::test_client_metadata_never_selects_the_tenant` |
| Human to account | Administrator to bootstrap stack | Bootstrap applies | A person runs `infra/bootstrap/apply.sh` with a named profile; it refuses destroy or replace and uncommitted changes | `infra/bootstrap/apply.sh`, `backend/tests/test_apply_script.py` |

## 3. Data flow: upload, scan, process, report

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser (TB0)
  participant A as API Gateway + authorizer (TB1)
  participant UL as upload_url (TB2)
  participant ST as assessment_start (TB2)
  participant Q as SQS queue (TB2)
  participant WK as assessment_worker (TB2)
  participant U as S3 uploads (TB3)
  participant GD as GuardDuty (TB4)
  participant D as DynamoDB (TB3)
  participant R as S3 reports (TB3)
  participant GT as assessment_get (TB2)
  participant RU as report_url (TB2)
  participant DL as assessment_delete (TB2)
  participant LS as assessment_list (TB2)

  B->>A: POST /assessments/upload-url {file_name,size,content_type} + ID token
  A->>UL: verified claims
  UL->>UL: strict body schema, size per type
  UL->>D: put UPLOAD_PENDING under TENANT#&lt;id&gt;
  UL->>Q: expire message (delayed)
  UL-->>B: pre-signed POST, key incoming/&lt;tenant&gt;/&lt;assessment&gt;/&lt;uuid&gt;, 5 min
  B->>U: POST object (SSE-KMS with the data key, exact type and size)
  U->>GD: object created under incoming/
  GD->>U: tag version GuardDutyMalwareScanStatus
  B->>A: POST /assessments/{id}/start {current_monthly_cost, region}
  A->>ST: verified claims
  ST->>U: GetObjectTagging (no VersionId)
  alt no tag yet
    ST-->>B: 202 PENDING
  else not exactly NO_THREATS_FOUND
    ST->>D: UPLOAD_PENDING -> REJECTED
    ST-->>B: generic rejection
  else clean
    ST->>D: UPLOAD_PENDING -> QUEUED (conditional)
    ST->>Q: process message {tenant, assessment}
    ST-->>B: 202 QUEUED
  end
  Q->>WK: message (batch 1)
  WK->>D: re-read item for that tenant (QUEUED, key under tenant prefix)
  WK->>U: GetObjectTagging, then GetObject pinned to that VersionId
  WK->>WK: parse (limits, formula and macro rejection), size, price, TCO
  WK->>R: results/&lt;tenant&gt;/&lt;assessment&gt;/&lt;attempt&gt;.json (+ .pdf, .csv if presentable)
  WK->>D: QUEUED -> COMPLETED (conditional, records keys)
  B->>A: GET /assessments/{id}
  A->>GT: verified claims
  GT->>D: item for this tenant
  GT->>R: result only if customer_presentable and source aws-price-list
  GT-->>B: status and, when allowed, the result
  B->>A: GET /assessments/{id}/report/pdf
  A->>RU: verified claims
  RU->>D: item for this tenant, flags re-checked (rule 13)
  RU-->>B: pre-signed GET, one key, 5 min, fixed content type
  B->>R: download over TLS
  B->>A: DELETE /assessments/{id}
  A->>DL: verified claims
  DL->>D: item for this tenant (404 if missing or another tenant's; 409 while QUEUED or the upload form is valid)
  DL->>U: DeleteObject on the stored upload key (exact shape checked)
  DL->>R: DeleteObject on the stored result and report keys (exact shape checked)
  DL->>D: delete the item, conditional on its status
  DL-->>B: 200 deleted
  B->>A: GET /assessments (no parameters)
  A->>LS: verified claims
  LS->>D: query ASSESSMENT# items of this tenant (at most 10 pages)
  LS-->>B: last 7 days, newest first, five fields per row, no cost figures
```

Notes on the flow:

- The tenant never comes from the body, path or query. `test_handlers_static.py` fails the build if
  a handler, service or `common/http.py` reads identity from anywhere but `common.auth`
  (`backend/tests/test_handlers_static.py::test_handlers_obey_the_rules`).
- The worker builds keys from the tenant in the validated queue message and then re-checks that the
  item's upload key is under that tenant's prefix
  (`backend/tests/test_assessment_worker.py::test_a_foreign_upload_key_in_the_item_is_never_read_and_fails_the_assessment`).
- Rule 13: no cost figure from the fixture provider can be presented, and the report is refused
  three times (worker, `core.report`, download) unless the source is `aws-price-list`
  (`docs/reports.md`). The sealed real snapshots, one per Region, are committed
  (`backend/src/migrateiq/core/price_snapshots/`); each is refused once 35 days old and they are
  refreshed by hand (G-PRC-3); a log-based alarm warns from 7 days before refusal. Savings Plan figures are withheld because the snapshots have no
  Savings Plan rates (G-PRC-4).
- The queue is consumed by the worker through an event source mapping that is on by default
  (`infra/modules/api/queue.tf::aws_lambda_event_source_mapping.worker`); a clean upload completing on
  dev showed the worker consuming the queue (`docs/ftr/evidence/e2e-dev-2026-12-21.md`); a message reaching the DLQ is
  not yet observed (G-PEND-4).
- A connected AWS account is read by `account_reader` with the role `migrateiq-account-reader-dev`, which only
  `infra/bootstrap` can change. It signs in to the customer's role for 15 minutes with an external ID made by the
  server, refuses a role that works without it, and writes the inventory to `incoming/`, from where it takes the
  path of an upload, malware scan included
  (`backend/tests/test_account_reading.py`, `docs/aws-connect-design.md`). Not yet run against a real second account.
- Retention is 30 days by default, pending a CloudThat decision (G-DATA-2): the item carries
  `expires_at`, reads treat a past-`expires_at` item as missing (404/410), DynamoDB TTL removes it,
  and S3 lifecycle removes `results/` objects at retention plus 7 days and `incoming/` uploads at
  7 days (`backend/tests/test_infra_storage_static.py::test_results_expire_under_results_after_retention_plus_margin`).

## 4. Authentication and authorisation flow

```mermaid
sequenceDiagram
  autonumber
  participant Admin as CloudThat administrator
  participant C as Cognito user pool
  participant PT as Pre token Lambda
  participant B as Browser
  participant A as API Gateway authorizer
  participant L as Lambda handler
  participant Auth as common.auth
  participant Repo as TenantRepository

  Admin->>C: optional: AdminCreateUser with custom:tenant_id (immutable)
  B->>C: managed login: authorization code + PKCE (self sign-up allowed)
  C->>B: TOTP challenge (MFA ON)
  B->>C: TOTP code
  C->>PT: pre token generation (every sign-in and refresh)
  PT-->>C: custom:tenant_id (stored admin value, else t- plus sub)
  C-->>B: ID token (carries custom:tenant_id) via code exchange
  B->>A: Authorization: <ID token>
  A->>A: verify signature, issuer, audience, expiry (COGNITO_USER_POOLS)
  A->>L: event with verified claims
  L->>Auth: get_tenant_context(event)
  Auth-->>L: TenantContext or 403 (claim missing or malformed)
  L->>Repo: TenantRepository(table, TenantContext)
  Repo->>Repo: every key = TENANT#&lt;tenant&gt;#..., foreign items refused
  Repo-->>L: items of this tenant only (else tenant_isolation_violation logged, alarm)
```

- Pool settings: `mfa_configuration = "ON"` with software tokens only, self sign-up on in dev with
  the trigger attached by the same switch, threat protection `ENFORCED`, immutable `tenant_id`
  attribute that the client can read but never write
  (`infra/modules/auth/main.tf::aws_cognito_user_pool.this`,
  `infra/modules/auth/main.tf::aws_cognito_user_pool_client.web`). Each sign-up is its own tenant
  (`docs/self-signup.md`); there are no multi-user tenants (G-AUTH-4).
- The authorizer type and identity source are asserted by
  `backend/tests/test_infra_api_static.py::test_authorizer_is_cognito_user_pools_with_id_tokens`.
- A request whose token lacks the claim is refused before any data access
  (`backend/tests/test_report_url.py::test_no_tenant_claim_is_a_403`).
- The browser keeps only the ID token, in memory (`frontend/src/auth/tokenStore.ts`); the PKCE
  record lives in `sessionStorage` for the redirect only.
