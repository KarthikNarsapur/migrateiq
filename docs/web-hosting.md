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
| `cognito_origin` | Added to `connect-src` and `form-action` only if the hosted UI is used. |
| `custom_domain`, `acm_certificate_arn` | Both or neither. A person requests and DNS-validates the certificate in us-east-1; the pipeline has no Route 53 permission. Empty uses the `*.cloudfront.net` domain. |
| `hsts_preload` | Default false. |

The `web_app_origin` output is the app origin; give it to the API CORS allowed-origin variable (T2-3).

## Known limit

With the default `*.cloudfront.net` certificate, CloudFront ignores the minimum TLS version and accepts TLS 1.0.
`TLSv1.2_2021` is set in the configuration and takes effect once a custom domain and certificate are supplied.
