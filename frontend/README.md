# MigrateIQ frontend (T1-5)

React + Vite + TypeScript single-page app. Static build output only (`dist/`), served from the
private web bucket through CloudFront (`infra/modules/web`).

```
npm ci --ignore-scripts
npm run lint     # ESLint (security rules included) + tsc for app and tests
npm test         # Vitest, including a real production build checked against the CSP
npm run build    # tsc + vite build -> dist/
```

## Screens and API contract

Sign in -> upload -> start -> status polling -> results -> report download. The contract is the
backend's (`backend/src/migrateiq/handlers`, `docs/assessment-flow.md`):

| Step | Call | Notes |
|------|------|-------|
| Upload | `POST /assessments/upload-url` `{file_name, size, content_type}` | Returns a **pre-signed POST form** (not a PUT). The browser posts the signed fields, then the file last, to the uploads bucket. The form's `Content-Type` must equal the file's type and its origin must equal `VITE_UPLOAD_ORIGIN`, or the app refuses it. No token is sent to S3. |
| Start | `POST /assessments/{id}/start` `{current_monthly_cost: "12500.50"}` | 202 `PENDING` (scan not finished: the app calls start again), 202 `QUEUED`, 200 terminal state, 503 with `Retry-After` (retried up to 5 times). |
| Status | `GET /assessments/{id}` | Polled every 3 s for a minute, then every 10 s, for at most 20 minutes. 404 not found (or another tenant's), 410 result expired, 503 not presentable. |
| Report | `GET /assessments/{id}/report/{pdf,csv}` | `{assessment_id, format, url, expires_in}` (`docs/reports.md`); 404, 409 (not completed or `report_not_available`), 410, 503 get generic messages. The link must be on exactly the configured reports origin, with no credentials, the key `results/<tenant>/<id>/<attempt uuid>.<format>`, a signature, and the echoed id and format must match. The download window is opened synchronously in the click (no popup blocking), its opener is cut, and its location is set after the link is checked. |

Results are shown only if `tco.customer_presentable === true` and `tco.pricing_source ===
"aws-price-list"` (CLAUDE.md rule 13, checked again on this side). Errors are shown as fixed,
generic messages with the correlation ID only (rule 7). The API exposes `X-Correlation-Id` and
`Retry-After` to the browser (`Access-Control-Expose-Headers`, in the Lambda responses and the
API Gateway error responses). React escapes all text; there is no
`dangerouslySetInnerHTML`, `innerHTML` or inline style (ESLint and a static test enforce this).

## Sign-in (CLAUDE.md rule 1)

- Cognito managed login, OAuth 2.0 authorization code flow with **PKCE (S256)**, `state` and an
  OIDC `nonce`, implemented with `fetch` and WebCrypto (no Amplify, no SDK). Scopes `openid email`.
  The app client has no secret. MFA is enforced by the user pool (`mfa_configuration = ON`, TOTP).
- The **ID token** is sent as the `Authorization` header (the API Gateway authorizer is a Cognito
  user pool authorizer used with ID tokens; `custom:tenant_id` is only in the ID token). The
  access and refresh tokens are discarded on receipt. The client never sends a tenant or user ID.
- The app checks `iss`, `aud`, `token_use`, `exp`, `iat` and `nonce` for the user experience only.
  It does not verify the signature: API Gateway does, and the backend reads the verified claims.
- On the callback, the URL is captured and the address bar replaced with `/` **before** the code
  exchange, so the code never stays in history or the address bar. `index.html` and CloudFront
  both send `Referrer-Policy: no-referrer`.
- **Tokens live in module memory only** (`src/auth/tokenStore.ts`). Nothing is written to
  localStorage, cookies or IndexedDB. A reload or an expired token means signing in again (the
  managed login keeps its own session). sessionStorage holds one record during the redirect round
  trip: the PKCE verifier, state, nonce and the return path. It is per tab, read once and removed
  before the code exchange, expires after 10 minutes, and its values are worthless without the
  code Cognito sends to the registered redirect URI. A test spies on `Storage.prototype.setItem`
  through a full sign-in.

## Configuration (no secrets)

Two sources, one strict validator (`src/config.ts`):

- **Deployed builds: runtime `/config.json`.** The deploy workflow's build job has no AWS access,
  so the values cannot be baked in at build time. At startup the app fetches `/config.json` from
  its own origin (`cache: "no-store"`, `credentials: "omit"`; covered by `connect-src 'self'`).
  The deploy workflow writes it from `terraform output -json frontend_build_env` in
  `infra/envs/dev` (upload it with `Content-Type: application/json`; CloudFront answers a missing
  file with `index.html`, which the app rejects by its type). Exactly these keys, all strings:
  `apiBaseUrl`, `cognitoDomain`, `clientId`, `userPoolId`, `region`, `redirectUri`, `logoutUri`,
  `uploadOrigin`, `reportsOrigin`. Unknown or missing keys, `http` URLs, and a `redirectUri` or
  `logoutUri` on another origin than the page are refused.
- **Local development: `VITE_*` at build time.** If any `VITE_*` value is set, the build-time
  values are used and `/config.json` is not fetched. Copy `.env.example` to `.env.local`.
  `http://localhost` is accepted only here.

A missing or invalid configuration shows a configuration error page; the app does not run.

| Key | `VITE_*` | Example |
|-----|----------|---------|
| `apiBaseUrl` | `VITE_API_BASE_URL` | `https://abc123.execute-api.ap-south-1.amazonaws.com/dev` (stage invoke URL) |
| `cognitoDomain` | `VITE_COGNITO_DOMAIN` | `https://<prefix>.auth.ap-south-1.amazoncognito.com` |
| `clientId` | `VITE_COGNITO_CLIENT_ID` | app client ID |
| `userPoolId` | `VITE_COGNITO_USER_POOL_ID` | `ap-south-1_XXXX` (for the ID token issuer check) |
| `region` | `VITE_AWS_REGION` | `ap-south-1` |
| `redirectUri` | `VITE_REDIRECT_URI` | `https://<app>/auth/callback` (must be a client callback URL) |
| `logoutUri` | derived from the redirect URI | `https://<app>/` |
| `uploadOrigin` | `VITE_UPLOAD_ORIGIN` | `https://<uploads-bucket>.s3.ap-south-1.amazonaws.com` |
| `reportsOrigin` | `VITE_REPORTS_ORIGIN` | `https://<reports-bucket>.s3.ap-south-1.amazonaws.com` (report links must point exactly here) |

## CSP (CLAUDE.md rule 10)

The policy CloudFront sends (`infra/modules/web/cloudfront.tf`) is the source of truth:
`script-src 'self'`, `style-src 'self'`, no `unsafe-*`, and `connect-src 'self'` plus the API,
upload and Cognito origins. `tests/csp.test.ts` parses that policy, checks the dev wiring, runs a
production build into a temporary directory and asserts that `index.html` has no inline script,
style or event handler and loads nothing from another origin, and that the bundle has no `eval`.

## What still has to happen before an end-to-end sign-in works

These are infra steps outside this PR's reach (the apply role lacks the permissions, or the path
is protected):

1. **Bootstrap (human apply):** grant the apply role `cognito-idp:CreateUserPoolDomain`,
   `DescribeUserPoolDomain`, `UpdateUserPoolDomain`, `DeleteUserPoolDomain` on the pool, and
   `s3:PutBucketCORS` (and `s3:DeleteBucketCORS`) on the uploads bucket.
2. Then set `cognito_domain_prefix` (enables the managed login domain and the client's OAuth code
   flow with the CloudFront callback and logout URLs) and `enable_upload_cors = true` in
   `infra/envs/dev`.
3. Set the API's `allowed_origin` to the `web_app_origin` output (CORS on the API); it **must
   equal the web app origin** or the browser cannot read any API answer. It is not wired from
   `module.web` in dev because that would be a dependency cycle (web CSP <- API origin, API
   gateway responses <- allowed_origin <- CloudFront domain).
4. **Deploy workflow (protected path):** write `terraform output -json frontend_build_env` to
   `config.json` next to `index.html` (Content-Type `application/json`, `Cache-Control: no-cache`,
   and not removed by `s3 sync --delete`).

Local development against dev needs `http://localhost:5173/auth/callback` added to the client's
callback URLs; it is not added by default.
