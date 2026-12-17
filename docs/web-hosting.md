# Web hosting

Module: `infra/modules/web`, wired into `infra/envs/dev`. It serves the React build from a private S3 bucket
through CloudFront.

## What it creates

- Private web bucket `migrateiq-dev-web-<account>-<region>`: Block Public Access, SSE-KMS with its own
  customer managed key, versioning, access logs to the storage module's log bucket (prefix `web/`), and a
  bucket policy that denies non-TLS and allows `s3:GetObject` only to `cloudfront.amazonaws.com` when
  `aws:SourceArn` is this distribution. No OAI, no public principal.
- CloudFront distribution with Origin Access Control, `index.html` as root object, 403 and 404 answered with
  `/index.html` and status 200 (cached 10 seconds), redirect to HTTPS, HTTP/2 and HTTP/3.
- WAF web ACL (scope CLOUDFRONT, created in us-east-1 through the `aws.us_east_1` alias): AWS managed Common,
  Known Bad Inputs and IP Reputation rule groups, and a per-IP rate limit.
- Response headers policy: strict CSP, HSTS, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy.

## Who uploads the build

Terraform creates the empty bucket only. The deploy workflow (T2-4) builds `frontend/`, uploads `dist/` to the
bucket named by the `web_bucket_name` output (its role needs `kms:GenerateDataKey` on the web key, output
`kms_key_arn` of the module) and invalidates the distribution named by `web_distribution_id`.

## Headers are tested

`backend/tests/test_infra_web_static.py` reads the `.tf` text and fails the build if a rule 10 header is missing
or changed, if the CSP gains `unsafe-inline` or `unsafe-eval`, if HSTS max-age drops below one year, or if the
bucket stops being private. It does not need Terraform.

## Variables that other tasks set

| Variable | When |
|---|---|
| `api_origin` | Added to `connect-src` once the API URL exists (T2-3). Empty means same-origin only. |
| `upload_origin` | Added to `connect-src` so the browser can PUT to a pre-signed S3 URL. Dev builds it from the uploads bucket name and region; it must be a regional `https://<bucket>.s3.<region>.amazonaws.com` origin. |
| `cognito_origin` | Added to `connect-src` only if the hosted UI is used (the code-for-token exchange is a `fetch`). |
| `custom_domain`, `acm_certificate_arn` | Both or neither. A person requests and DNS-validates the certificate in us-east-1; the pipeline has no Route 53 permission. Empty uses the `*.cloudfront.net` domain. |
| `hsts_preload` | Default false. |

The `web_app_origin` output is the app origin; give it to the API CORS allowed-origin variable (T2-3).

## Known limits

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
