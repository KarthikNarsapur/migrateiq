# Web hosting

The single-page app (`frontend/`, a static build) has two possible hosts. Dev runs on the first; the second is
built, tested and switched off until AWS verifies the account.

| | A. Cloudflare Pages (dev now) | B. CloudFront + private S3 |
|---|---|---|
| Address | `https://<project>.pages.dev` (no custom domain yet) | `https://<id>.cloudfront.net` or a custom domain |
| Switch | `WEB_HOSTING` unset or `cloudflare-pages` | repository variable `WEB_HOSTING=cloudfront` |
| Published by | `publish-web` job (wrangler) | `deploy` job (`aws s3 sync`, invalidation) |
| Headers | `_headers` file from `scripts/render_pages_headers.py` | CloudFront response headers policy |
| Edge WAF, rate limit | none (see gaps) | AWS WAF web ACL (us-east-1, created with the distribution) |

Why Pages and not S3 behind Cloudflare: CloudFront's private-origin access (OAC) does not work with Cloudflare, and
CLAUDE.md rule 8 forbids a public bucket. Pages stores the static files itself.

## The switch

Two layers, both default to Pages and off for CloudFront:

- Terraform: `enable_cloudfront` (module `web` and `infra/envs/dev`, default `false`). It gates the distribution and
  everything that costs money and is used only by it, all with `count`: `aws_cloudfront_distribution.web`, the web
  bucket and every setting on it (public access block, ownership controls, versioning, SSE-KMS, access logging,
  lifecycle, bucket policy), the bucket's KMS key and alias, and the CloudFront-scope web ACL in us-east-1. The two
  policy documents (bucket and key) are gated with them, so their CloudFront statements are plain statements again.
  The outputs for gated resources are `null` while it is off. The origin access control and the response headers
  policy are free and stay ungated, so they never churn. The gated resources are named `site`
  (they were `web` before the gate), so no state address moves: a moved instance (explicit or the one Terraform infers
  when `count` is added) would have to be included in the deploy's targeted `-target=module.artifacts` plan, which
  then fails. The old `web` addresses are plain destroys, and switching CloudFront on creates the `site` ones.
- Workflows: the repository variable `WEB_HOSTING` (`cloudflare-pages`, the default, or `cloudfront`) makes
  `deploy-dev.yml` and `terraform-plan.yml` pass `-var=enable_cloudfront=true` and makes the `deploy` job publish to S3
  instead of handing a bundle to `publish-web`.

To move to CloudFront after AWS verifies the account: set `WEB_HOSTING=cloudfront` (and leave `WEB_APP_ORIGIN` empty),
merge nothing else, and run the dev deploy twice. The first creates the bucket, its key, the web ACL, the distribution
and the S3 content; the API CORS
origin cannot be wired to the distribution inside Terraform without a dependency cycle (the web CSP needs the API
origin), so the second deploy reads the origin from state and applies it. Nothing in Cloudflare or the old web
resources is deleted by the switch. Switching back is the same in reverse; Terraform then destroys the distribution,
the bucket, its key (scheduled for deletion, 30-day window) and the web ACL, which is a deliberate step the owner
approves. No resource sets `force_destroy`, so the bucket (versioned) must be emptied by a person, every object version
and delete marker, before that deploy, or its destroy fails.

## What exists in each mode, and what it costs

| Resource (module `web`) | `enable_cloudfront = false` (dev now) | `true` | Cost (approximate, list prices) |
|---|---|---|---|
| Origin access control, response headers policy | yes | yes | free |
| CloudFront distribution | no | yes | per request and per GB |
| Web bucket and its settings and policy | no | yes | storage and requests (small) |
| KMS key `alias/<prefix>-web` | no | yes | about 1 USD a month, plus requests |
| WAF web ACL (CLOUDFRONT scope, us-east-1), 4 rules | no | yes | about 5 USD a month per ACL plus 1 USD per rule (about 9 USD a month), plus requests |

Before this gate the bucket, key and web ACL existed in dev with no distribution in front of them, so they protected
nothing and cost about 10 USD a month of a 15 USD budget. The first dev deploy with the gate destroys them (the plan
should list up to 11 gated `module.web` resources as destroys and nothing else; a resource that was never created
simply does not appear). The alias destroy needs `kms:DeleteAlias` on the key in the apply role's `ManageTaggedKeys`,
so this change must merge only after that bootstrap change is applied; otherwise the deploy fails with AccessDenied
on the alias and the key stays billed. The storage module's log bucket policy still names the web bucket
as a log source; that is free, and keeps the switch back a single deploy.


## `web_app_origin`: where the browser loads the app from

Terraform input `web_app_origin` in `infra/envs/dev` (empty, or `https://<lowercase host>` with no path, port or
wildcard; validated). When set it feeds the Cognito callback and logout URLs, the API CORS origin, the uploads
bucket CORS rule, `frontend_build_env` (`redirectUri`, `logoutUri`) and the `web_app_origin` output. When empty and
CloudFront is on, the module's CloudFront origin is used instead (the API CORS origin takes `allowed_origin`, the
state value, as before). With neither, OAuth and CORS stay off until an origin exists: the plan never fails on it.

The deploy workflow sets it, in this order: the repository variable `WEB_APP_ORIGIN` if present (use it for a custom
domain later), otherwise the project's `subdomain` read from the Cloudflare API by the `prepare-web` job (curl and jq).
Reading it, rather than hard-coding `<project>.pages.dev`, is deliberate: Cloudflare appends a suffix when a project
name is taken globally, and the API is the only reliable source. If neither is available the origin of the last
apply is read back from state, so removing a Cloudflare setting does not unset a working Cognito or CORS
configuration. The pull-request plan job holds an OIDC token and so never sees the Cloudflare token: it uses
`WEB_APP_ORIGIN` or the state value, which is the same value the last deploy applied.

## Option A: Cloudflare Pages

Workflow `deploy-dev.yml` has five jobs, arranged so that no job holds both an AWS OIDC token and anything
third-party. The first, `gate`, passes only when `ci.yml` succeeded for exactly the same files; the jobs that hold a
secret or AWS access start after it. The other four:

1. `build`: pip and npm. `contents: read`, no `id-token`, no secret. Packs `frontend/dist` into one tar and reports its
   SHA-256.
2. `prepare-web`: curl and jq only, no checkout. Holds `CLOUDFLARE_API_TOKEN`. Creates the Pages project if missing
   (idempotent, `production_branch: main`) and reads its `*.pages.dev` subdomain, then outputs the validated origin.
   The token goes to curl on stdin, is shape-checked first and is never printed.
3. `deploy`: holds `id-token: write` and assumes the apply role. Runs no npm, wrangler or Cloudflare call. After the
   Terraform apply it renders `config.json` from `frontend_build_env` through `scripts/validate_frontend_config.py`,
   renders `_headers` and `_redirects` with `scripts/render_pages_headers.py`, tars the three files and hands them
   over as an artifact with their SHA-256 as a job output. The bundle holds only public endpoints.
4. `publish-web`: `contents: read`, no `id-token`, no checkout. Verifies both hashes, refuses a site that holds
   anything but `index.html` and `assets/` (a `_worker.js`, `_routes.json`, `functions/` or a foreign `_headers`
   would change what Pages runs or sends), lays the verified bundle over it and runs
   `npx wrangler@<exact version> pages deploy` to the project's production branch.

A static test (`backend/tests/test_infra_deploy_static.py`) fails the build if a job with `id-token: write` also sees
the Cloudflare token or runs npm, npx or wrangler, or if a job that holds the token has an `id-token`.

If `CLOUDFLARE_API_TOKEN` (secret) or `CLOUDFLARE_ACCOUNT_ID` (variable) is missing, `prepare-web` prints a notice and
`publish-web` is skipped; the AWS apply still runs, so the API stays deployable. If they are set but Cloudflare
answers an error, the run fails before the AWS apply rather than apply an origin it could not confirm.

### Headers on Pages

`infra/modules/web/security_headers.json` is the single source for the CSP directives, HSTS, X-Frame-Options,
X-Content-Type-Options, Referrer-Policy and Permissions-Policy. The CloudFront response headers policy reads it with
`jsondecode(file(...))` (the CSP string it produces is byte-identical to the one already applied, so the existing
policy does not change), `scripts/render_pages_headers.py` reads it for `_headers`, and the tests read it.
`connect-src` is `'self'` plus the API, Cognito and upload origins taken from the validated `config.json`, each only
when set; every origin must match a strict lowercase https pattern, so nothing can add a directive or a line.
Cache rules: `/config.json` `no-store`, `/index.html` and `/` `no-cache`, `/assets/*` immutable. `_redirects` holds
`/* /index.html 200` (the app already rejects an `index.html` served for a missing `config.json` by its content
type). A missing file under `/assets/` answers 404 with `no-store`, because the build holds
`assets/404.html` (`frontend/public/assets/404.html`); before, it was `index.html` with a cache time of a year. Pages
looks for the nearest `404.html` upwards, so only `/assets/` is affected. **Never add a `404.html` at the top**: Pages
then stops answering deep links such as `/auth/callback` with the app, because it ignores our `_redirects` rule as a
loop (seen with `wrangler pages dev` 4.177.0 on 2027-01-01). The CORS rule is unchanged: the API and the uploads bucket allow only the app origin. The app itself is
same-origin and needs no CORS headers; Pages adds `Access-Control-Allow-Origin: *` to every response by default, so
the `/*` rule detaches it with `! Access-Control-Allow-Origin` (found by the live header check on 2026-12-21).

### Human setup steps (Cloudflare, once)

1. Create a Cloudflare account. No domain is needed.
2. Create a Pages token: My Profile, API Tokens, custom token, permission **Account / Cloudflare Pages / Edit**, scoped
   to this one account. Nothing else (no Zone, DNS, Workers or User permissions).
3. In GitHub, repository Settings: secret `CLOUDFLARE_API_TOKEN` (the token), variable `CLOUDFLARE_ACCOUNT_ID`
   (the 32-character account ID). Optionally variable `WEB_APP_ORIGIN` for a custom domain later.
4. The Pages project (default name `migrateiq-dev`, set by `PAGES_PROJECT` in the workflow) is created by the first
   deploy; creating it by hand with the same name, as a Direct Upload project, is also fine.
5. Merge the PR (it touches `.github/` and `CLAUDE.md`, so it is a manual merge) and run the dev deploy.

### Gaps against the CloudFront option (not met on Pages)

- **No WAF and no rate limiting on `pages.dev`.** Cloudflare's WAF, managed rules and rate limiting need a zone, which
  needs a custom domain whose DNS is on Cloudflare. The AWS WAF web ACL on the CloudFront option has no equivalent
  here. Pages serves static files only, so the exposed surface is read-only content; the API keeps its own regional
  WAF, throttling and authorizer.
- **TLS floor and HTTP-to-HTTPS are Cloudflare-managed.** The pipeline cannot set a minimum TLS version (the
  CloudFront default certificate has the same gap, see below), and `http://` requests are redirected by Cloudflare,
  not by a configuration here. HSTS is sent by `_headers`.
- **No access logs.** Pages offers none on `pages.dev`; the S3 access log and WAF metrics that exist for the
  CloudFront option do not apply.
- **A new third party in the data path, for the static app only.** Cloudflare serves the HTML, JavaScript and CSS and
  the public `config.json`. No customer data passes through it: sign-in goes to Cognito, uploads go to S3 with
  pre-signed POSTs, and API and report calls go to AWS from the browser (`connect-src` lists those origins). Tokens
  are kept in browser memory only. A compromised Cloudflare account could serve altered JavaScript, which is the
  real risk; the token's narrow scope, the verified hashes and the allow-listed site layout reduce, not remove, it.
- **Token scope.** Keep the token to Pages Edit on one account. A broader token in a repository secret would be a
  larger blast radius than the AWS side, which uses OIDC with no stored key.
- **Third-party code on the runner.** `npx wrangler@<exact version>` pulls wrangler and its dependencies at run time
  (no lockfile). It runs in a job with no AWS credentials, no checkout and only the Pages token.
- **Dev only, no custom domain.** `pages.dev` is a shared public suffix; HSTS preload stays off.

## Option B: CloudFront (switched off until AWS verifies the account)

Module: `infra/modules/web`, wired into `infra/envs/dev`. With `enable_cloudfront` it serves the React build from a
private S3 bucket through CloudFront.

### What the module creates (with `enable_cloudfront = true`)

- Private web bucket `migrateiq-dev-web-<account>-<region>`: Block Public Access, SSE-KMS with its own
  customer managed key, versioning, access logs to the storage module's log bucket (prefix `web/`), and a
  bucket policy that denies non-TLS and allows `s3:GetObject` only to `cloudfront.amazonaws.com` when
  `aws:SourceArn` is this distribution. No OAI, no public principal.
- CloudFront distribution with Origin Access Control, `index.html` as root object, 403 and 404 answered with
  `/index.html` and status 200 (cached 10 seconds), redirect to HTTPS, HTTP/2 and HTTP/3.
- WAF web ACL (scope CLOUDFRONT, created in us-east-1 through the `aws.us_east_1` alias): AWS managed Common,
  Known Bad Inputs and IP Reputation rule groups, and a per-IP rate limit.
- Response headers policy: strict CSP, HSTS, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy.

### Who uploads the build

Terraform creates the empty bucket only (and only with `enable_cloudfront`). The deploy workflow (T2-4) builds `frontend/`, uploads `dist/` to the
bucket named by the `web_bucket_name` output (its role needs `kms:GenerateDataKey` on the web key, output
`kms_key_arn` of the module) and invalidates the distribution named by `web_distribution_id`.

### Headers are tested

`backend/tests/test_infra_web_static.py` reads the `.tf` text and fails the build if a rule 10 header is missing
or changed, if the CSP gains `unsafe-inline` or `unsafe-eval`, if HSTS max-age drops below one year, or if the
bucket stops being private. It does not need Terraform.

### Variables that other tasks set

| Variable | When |
|---|---|
| `api_origin` | Added to `connect-src` once the API URL exists (T2-3). Empty means same-origin only. |
| `upload_origin` | Added to `connect-src` so the browser can PUT to a pre-signed S3 URL. Dev builds it from the uploads bucket name and region; it must be a regional `https://<bucket>.s3.<region>.amazonaws.com` origin. |
| `cognito_origin` | Added to `connect-src` only if Cognito managed login is used (the code-for-token exchange is a `fetch`). |
| `custom_domain`, `acm_certificate_arn` | Both or neither. A person requests and DNS-validates the certificate in us-east-1; the pipeline has no Route 53 permission. Empty uses the `*.cloudfront.net` domain. |
| `hsts_preload` | Default false. |

The `web_app_origin` output is the app origin; give it to the API CORS allowed-origin variable (T2-3).

### Known limits (CloudFront)

- **TLS floor (rule 10): met only with a custom domain and an ACM certificate.** The configuration always sets
  `TLSv1.2_2021`, but with the default `*.cloudfront.net` certificate CloudFront ignores it and accepts TLS 1.0.
  This is a known gap, not met, until `custom_domain` and `acm_certificate_arn` are set. If the provider shows a
  perpetual diff on that attribute for the default certificate at first apply, the follow-up is a lifecycle
  `ignore_changes` on that one attribute, decided then.
- **HSTS preload is off** (`hsts_preload`, default false), so checkov CKV_AWS_259 is skipped inline. Max age,
  includeSubDomains and override are enforced.
- **SPA error mapping.** Mapping 403 to `/index.html` with status 200 also turns a 403 that the WAF returns into
  the app shell with 200. Blocked requests are visible in WAF metrics, not in the status code.
- **`style-src 'self'` blocks inline style attributes and `<style>` tags.** The frontend (T1-5) must ship only
  external stylesheets and must not set `style=` attributes or use libraries that inject inline styles.
- **Follow-up list:** WAF logging (needs a log destination in us-east-1) and CloudFront standard logging.
