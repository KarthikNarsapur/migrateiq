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
| Report | `GET /assessments/{id}/report/{pdf,csv}` | **Not on main yet (T1-4).** Implemented against the assumed contract `{url, expires_in}` in the isolated module `src/api/reports.ts`; adjust only there when T1-4 lands. |

Results are shown only if `tco.customer_presentable === true` and `tco.pricing_source ===
"aws-price-list"` (CLAUDE.md rule 13, checked again on this side). Errors are shown as fixed,
generic messages with the correlation ID only (rule 7). React escapes all text; there is no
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
- **Tokens live in module memory only** (`src/auth/tokenStore.ts`). Nothing is written to
  localStorage, cookies or IndexedDB. A reload or an expired token means signing in again (the
  managed login keeps its own session). sessionStorage holds one record during the redirect round
  trip: the PKCE verifier, state, nonce and the return path. It is per tab, read once and removed
  before the code exchange, expires after 10 minutes, and its values are worthless without the
  code Cognito sends to the registered redirect URI. A test spies on `Storage.prototype.setItem`
  through a full sign-in.

## Configuration (build time, no secrets)

Copy `.env.example` to `.env.local` and fill in. Every value is validated at startup
(`src/config.ts`); a bad or missing value shows a configuration error page instead of running.
`terraform output frontend_build_env` in `infra/envs/dev` prints the values for dev.

| Variable | Example |
|----------|---------|
| `VITE_API_BASE_URL` | `https://abc123.execute-api.ap-south-1.amazonaws.com/dev` (stage invoke URL) |
| `VITE_COGNITO_DOMAIN` | `https://<prefix>.auth.ap-south-1.amazoncognito.com` |
| `VITE_COGNITO_CLIENT_ID` | app client ID |
| `VITE_COGNITO_USER_POOL_ID` | `ap-south-1_XXXX` (for the issuer check) |
| `VITE_AWS_REGION` | `ap-south-1` |
| `VITE_REDIRECT_URI` | `https://<app>/auth/callback` (must be a client callback URL) |
| `VITE_UPLOAD_ORIGIN` | `https://<uploads-bucket>.s3.ap-south-1.amazonaws.com` |

The build itself does not need the variables, so CI builds succeed without them; a deployed build
without them shows the configuration error page.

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
3. Set the API's `allowed_origin` to the `web_app_origin` output (CORS on the API).
4. **Deploy workflow (protected path):** export the `frontend_build_env` values as `VITE_*`
   before `npm run build`.

Local development against dev needs `http://localhost:5173/auth/callback` added to the client's
callback URLs; it is not added by default.
