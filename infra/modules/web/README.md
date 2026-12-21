# web module

Private web bucket (SSE-KMS, versioned, logged, TLS-only) and its KMS key, the CloudFront origin access control, the
response headers policy, the us-east-1 WAF web ACL and the CloudFront distribution.

`enable_cloudfront` (default `false`) exists because AWS blocks the first distribution on an account until the account
is verified. While it is off the app is served from elsewhere (Cloudflare Pages in dev) and the module creates only
the two free CloudFront configuration objects: `aws_cloudfront_origin_access_control.web` and
`aws_cloudfront_response_headers_policy.web`. Everything that costs money and is used only by the distribution has
`count = local.cloudfront_count`: the distribution itself, the web bucket and all its settings and policy, the bucket's
KMS key and alias, and the CloudFront-scope web ACL. The outputs for them are `null` while it is off. `app_origin` is
`""` while it is off; the calling stack then supplies the origin the app is served from (`web_app_origin` in
`infra/envs/dev`, for example a Cloudflare Pages address).

The gated resources are named `site` (they were `web` before the gate) so that no state address moves: the deploy's
targeted artifacts plan fails on any moved instance. Switching CloudFront on creates them with the same settings. A static test (`backend/tests/test_infra_web_static.py`) fails if a
cost-bearing resource loses its gate, if a reference to a gated resource is not indexed, or if a security property of
the gated resources changes. No resource sets `force_destroy`: a non-empty web bucket must be emptied by a person
before CloudFront is switched off.

`security_headers.json` is the one definition of the CSP directives (with a `{connect_src}` placeholder), HSTS,
X-Frame-Options, X-Content-Type-Options, Referrer-Policy and Permissions-Policy. `cloudfront.tf` reads it with
`jsondecode(file(...))`; `scripts/render_pages_headers.py` renders the Cloudflare Pages `_headers` file from it; the
backend and frontend tests read it. Change a header there, not in three places.

See `docs/web-hosting.md` for the two hosting options, the switch, the setup steps and the gaps.
