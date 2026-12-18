# web module

Private web bucket (SSE-KMS, versioned, logged, TLS-only), the CloudFront origin access control, the response
headers policy, the us-east-1 WAF web ACL and, only when `enable_cloudfront` is true, the CloudFront distribution.

`enable_cloudfront` (default `false`) exists because AWS blocks the first distribution on an account until the account
is verified. It gates `aws_cloudfront_distribution.web` (a `count`) and what needs the distribution: the
CloudFront statements in the bucket policy and the key policy (`dynamic` blocks) and the distribution outputs, which
are `null` while it is off. `app_origin` is `""` while it is off; the calling stack then supplies the origin the app
is served from (`web_app_origin` in `infra/envs/dev`, for example a Cloudflare Pages address).

Nothing that already exists may gain a `count` or `for_each`, which would destroy it: a static test
(`backend/tests/test_infra_web_static.py`) lists the resources in the dev state and fails if any is gated or moved.

`security_headers.json` is the one definition of the CSP directives (with a `{connect_src}` placeholder), HSTS,
X-Frame-Options, X-Content-Type-Options, Referrer-Policy and Permissions-Policy. `cloudfront.tf` reads it with
`jsondecode(file(...))`; `scripts/render_pages_headers.py` renders the Cloudflare Pages `_headers` file from it; the
backend and frontend tests read it. Change a header there, not in three places.

See `docs/web-hosting.md` for the two hosting options, the switch, the setup steps and the gaps.
