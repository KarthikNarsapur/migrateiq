# MigrateIQ frontend (T1-5)

React + Vite + TypeScript single-page app. Static build output only (`dist/`), served from
Cloudflare Pages (dev now) or from CloudFront with a private S3 bucket (`infra/modules/web`); see
`docs/web-hosting.md`.

```
npm ci --ignore-scripts
npm run lint     # ESLint (security rules included) + tsc for app and tests
npm test         # Vitest, including a real production build checked against the CSP
npm run build    # tsc + vite build -> dist/
```

## Screens and API contract

Sign in -> overview -> upload -> start -> status polling -> results -> report download. The contract is the
backend's (`backend/src/migrateiq/handlers`, `docs/assessment-flow.md`):

| Step | Call | Notes |
|------|------|-------|
| Upload | `POST /assessments/upload-url` `{file_name, size, content_type}` | Returns a **pre-signed POST form** (not a PUT). The browser posts the signed fields, then the file last, to the uploads bucket. The form's `Content-Type` must equal the file's type and its origin must equal `VITE_UPLOAD_ORIGIN`, or the app refuses it. No token is sent to S3. |
| Start | `POST /assessments/{id}/start` `{current_monthly_cost: "12500.50", region: "eu-west-1"}`, or `{}` or `{move: {...}}` for the file of an AWS account | 202 `READING` (a connected account is still being read) or `PENDING` (scan not finished): the app calls start again; 202 `QUEUED`, 200 terminal state, 503 with `Retry-After` (given up after 5 tries in a row). |
| List | `GET /assessments` | The last 7 days for History: file name, kind, date, status and server count, newest first, at most 200. |
| Status | `GET /assessments/{id}` | Polled every 3 s for a minute, then every 10 s, for at most 20 minutes (slower in the background: see "Running assessments"). A 503, a 429 or a network failure is tried again, and given up after 5 tries in a row. 404 not found (or another tenant's), 410 result expired, 503 not presentable. |
| Report | `GET /assessments/{id}/report/{pdf,csv}` | `{assessment_id, format, url, expires_in}` (`docs/reports.md`); 404, 409 (not completed or `report_not_available`), 410, 503 get generic messages. The link must be on exactly the configured reports origin, with no credentials, the key `results/<tenant>/<id>/<attempt uuid>.<format>`, a signature, and the echoed id and format must match. The download window is opened synchronously in the click (no popup blocking), its opener is cut, and its location is set after the link is checked. |

An AWS account assessment has `kind: "aws_account"` and its own body (`docs/aws-assessment-api.md`), checked in
`api/awsAccount.ts` and, for savings and the move, `api/awsAdvice.ts`. Their codes get their words in
`components/awsWords.ts`; one that is not known there gets a neutral sentence, never the code. The figures
are above the tabs "Savings", "Move" (only when one was asked for) and "Your account". The page offers the reports only when the body says `reports: true`.

An Azure assessment has `kind: "azure_estate"` (`docs/azure-assessment-api.md`), checked in `api/azureEstate.ts`. Its words are in
`components/azureWords.ts` and are those of its reports (`core/azure_words.py`): a test compares the two. The page keeps the order of
`docs/azure-assessment-design.md`, section 5, has the limits beside each saving, and never adds currencies up. The label "Preview" stays until a real
Azure bill has been checked.

A Google Cloud assessment has `kind: "gcp_estate"` (`docs/gcp-assessment-api.md`), checked in `api/gcpEstate.ts`. It is shown by the page of
Azure (`components/EstateResultsView.tsx`); `components/GcpResultsView.tsx` adds what only Google has, such as commitments and one-time credits. Its
words are in `components/gcpWords.ts` and must be those of its reports (`core/gcp_words.py`). An answer with neither the month of a bill nor a date of
Google's list prices is refused if it has any amount for Google Cloud. A date is refused too, until that estimate exists. It has the label "Preview" as well.

Results of a server list are shown only if `tco.customer_presentable === true` and `tco.pricing_source ===
"aws-price-list"` (CLAUDE.md rule 13, checked again on this side). Errors are shown as fixed,
generic messages with the correlation ID only (rule 7). The API exposes `X-Correlation-Id` and
`Retry-After` to the browser (`Access-Control-Expose-Headers`, in the Lambda responses and the
API Gateway error responses). React escapes all text; there is no
`dangerouslySetInnerHTML`, `innerHTML` or inline style (ESLint and a static test enforce this).

| Path | Screen |
|------|--------|
| `/` | Overview of On-Prem to AWS (signed in) or the landing page (signed out) |
| `/on-prem/new` | Upload an inventory |
| `/on-prem/history` | The server list assessments of the last 7 days; also where a deletion of one leads |
| `/aws-to-aws` | The steps for an AWS account: the collector script, the upload of its file, and an optional move to compare |
| `/aws-to-aws/history` | The same for AWS account assessments |
| `/aws-to-aws/connect` | Connect an AWS account, test it and read it; the overview while that is off (see "Connecting an AWS account") |
| `/azure-to-aws` | The steps for an Azure estate: the collector script, the AWS Region to move to and the upload of its file. Marked "Preview" |
| `/azure-to-aws/history` | The same for Azure assessments |
| `/azure-to-aws/connect` | Connect Azure subscriptions, test and read them; the overview while that is off (see "Connecting Azure") |
| `/gcp-to-aws` | The steps for a Google Cloud estate: the billing export, the collector script, the AWS Region and the upload of its file. Marked "Preview" |
| `/gcp-to-aws/history` | The same for Google Cloud assessments |
| `/assessments/<uuid>` | One assessment: status, then results |
| `/auth/callback` | Sign-in redirect, handled before the app renders |

Any other path shows the overview (`src/router.ts`). Sign-in returns to the page it started from, if
that is exactly one of these paths (`safeReturnPath` in `src/auth/oauth.ts`), otherwise to `/`.

The session is in memory only, so a reload ends it. Every page but `/` then goes to the managed login
by itself (`resumeSignIn`) and comes back. Cognito does not ask for the password again while its own
session lasts, about an hour, so on a shared computer only Sign out ends the access. `/` is also the public page, so it stays there and waits for a click.

## Connecting an AWS account

Off unless the optional key `accountReaderRoleArn` is in `/config.json` (`VITE_ACCOUNT_READER_ROLE_ARN` for local
builds): then there is no link, no page and no request. It must be exactly
`arn:aws:iam::<12 digits>:role/migrateiq-account-reader-<a-z, 0-9, ->`; any other value, an empty one in
`config.json` included, shows the configuration error page.

`components/ConnectScreen.tsx` adds, lists and deletes connections (`api/connections.ts`) and explains how to make
the role. `connect/role.ts` makes the template and the two policies in the browser from fixed text, that ARN and the
connection's external ID, both checked again right before use. The 13 allowed calls are in
`connect/readActions.json`; a backend test keeps them equal to the collector's list. The design is in `docs/aws-connect-design.md`.

- **Test.** `POST /connections/{id}/test` answers `TESTING`. While one is `TESTING`, the page asks for the list every
  3 s, at most 20 times (about a minute) and never in a hidden tab, and takes over only the tested ones. After that it
  offers the test again. `problem` says why a test did not end in `CONNECTED`; each value has fixed words.
- **Read.** "Read my account" asks first (it only reads, the possible AWS charge, the time), and offers the same move as
  an upload (`MoveFields`). `POST /connections/{id}/assessments` gives an assessment ID, which goes to the tracker
  (`follow`), and the assessment's page opens. There is no second flow: the tracker repeats the start call, which
  answers `READING`, then as for an upload.
- **`READING`** is polled every 10 s, for at most 65 minutes; the time for the scan and the queue starts after it.
  The first start call goes out at once, and the service stores its move while it still answers `READING`, so the page
  can be closed.
- **After a reload** a reading is taken up from the list, and one that has been read is started with `{}`, up to 27 hours
  after it began. `connected` in each row of the list tells it from an uploaded file, which waits for a click on Start.
- **`FAILED` with a `code`**: the words are in `tracker/progress.ts`. An unknown code gets the general sentence.
- **Limits.** A 429 with the code `limit_reached` is a used up limit (10 tests an hour, 5 readings a day). API Gateway's
  own 429 has another body and keeps the words "Too many requests". If it is not known whether a reading started (no
  answer, 5xx), the page says to look in History first, because each reading costs the customer.

An assessment that was started here can be opened, followed and deleted while the feature is off.

## Connecting Azure

Off unless both optional keys are in `/config.json`: `azureIssuer` (`https://` and a host name, nothing after it) and
`azureReaderRoleArn` (`arn:aws:iam::<12 digits>:role/migrateiq-azure-reader-<a-z, 0-9, ->`). For local builds they are
`VITE_AZURE_ISSUER` and `VITE_AZURE_READER_ROLE_ARN`. One without the other, or any other value, shows the configuration
error page. The design and the contract are in `docs/azure-connect-design.md`.

The page is the one for AWS (`Connections` in `components/ConnectScreen.tsx`) with its own texts and steps
(`components/AzureConnectScreen.tsx`). Each page lists only its own `kind`; the limit of 10 is for both together.

- **The commands** run in the customer's Azure Cloud Shell with the rights of an Owner. They are fixed text in
  `connect/azure*.sh`. `connect/azure.ts` puts only the issuer, the role ARN and the connection's external ID into them,
  each checked against its exact pattern right before use, and never the name that the user typed. The permissions of the
  role are in `connect/azureActions.json`. `tests/azureCommands.test.ts` runs the commands against `tests/fakeAz.mjs`.
  Keep `!` and tabs out of the `.sh` files: an interactive shell changes them when they are pasted.
- **Test.** The first one sends the two IDs that the commands show, later ones send `{}`. The page then shows how many
  subscriptions we see and asks the user to compare.
- **Read.** The question asks for the AWS Region, which goes with the first start call. If the service has none (the page
  was closed too early), its 400 makes the assessment ask for it, also while the subscriptions are still being read.

## Landing page

Signed-out visitors see a public landing page (`src/landing/`), styled after the CloudThat brand.
Login and Sign in start the managed login sign-in (`beginSignIn`). Signup, Get Started and the
footer Sign up open the managed login sign-up page (`beginSignUp`, Cognito `/signup`). Both share
one PKCE/state/nonce flow, redirect URI and return path, and both come back through
`completeSignIn` (ID token only, kept in memory). Signed-in users never see the page.

Optional runtime flag `selfSignUpEnabled` (boolean, in `/config.json`, or `VITE_SELF_SIGNUP_ENABLED`
for local builds; default `true` when absent). When `false` the Signup and footer Sign up buttons
and the "Create an account" wording are hidden and Get Started opens sign-in. It only hides UI:
whether sign-up works is decided by the user pool (`enable_self_signup`, docs/self-signup.md). Keep
the two in step. The key is optional, so the `frontend_build_env` Terraform output is unchanged.

- `tokens.css` holds every colour, font, radius, shadow, spacing and motion value (`--mq-*`),
  for the light theme on `:root` and the dark theme on `.landing[data-theme="dark"]`, with the
  WCAG contrast of each pair noted. Restyle by editing tokens only.
- Roboto is self-hosted from `@fontsource/roboto` (latin, 300/400/500/700); font files are served
  from `'self'` (`font-src` falls back to `default-src 'self'`).
- The theme follows `prefers-color-scheme` until the visitor uses the toggle. The choice is kept in
  memory for the tab only: web storage stays reserved for the OAuth redirect.
- `BrandLogo.tsx` is the slot for an official logo file; it renders the text wordmark today.
- No external images, fonts, scripts or links; icons are inline SVG (`icons.tsx`).

## Signed-in area

`src/shell/AppShell.tsx` frames every signed-in screen: top bar, sidebar menu and main region.

- The menu (`src/shell/MainNav.tsx`) shows the four options in `src/shell/navigation.tsx`: On-Prem,
  AWS, Azure and GCP to AWS, each a disclosure with "New assessment" and "History".
- Each option's name is a link that opens its page and its list; the chevron beside it only opens
  and closes the list.
- "On-Prem to AWS" itself opens the overview (`components/OverviewScreen.tsx`) and its list. Its copy
  must stay true of the backend: tests tie the limits, CSV columns and region to the backend's.
- What a user leaves behind is kept in memory by `SignedInApp` (`src/App.tsx`), which exists only
  while there is a session: the unsent upload form and the tracker (next section). An upload that
  finishes after the user left its screen never navigates. A finished deletion navigates only from
  that assessment's page.
- The option that holds the current page starts open. Narrowed to icons, the lists are closed and
  choosing an option widens the sidebar.
- From 60rem the sidebar is always shown and the menu button narrows it to icons. Below that it is
  a modal drawer (focus moves in and back, the rest is `inert`, Escape, the scrim and navigation
  close it). Both states are in memory only.
- The look comes from the landing page: the same `tokens.css`, icons, `BrandLogo`, theme toggle and
  the shared part of `landing.css` (buttons, cards, notices, focus ring). `shell/shell.css` holds
  the frame and `components/screens.css` the screens. `App.tsx` imports the four files in cascade
  order; do not import them elsewhere in another order.
- A dropped file only becomes the chosen file; submitting runs the same `upload/guard.ts` checks as
  for a picked one. The upload screen takes its size limits from `guard.ts`, and a test keeps the
  server limit equal to the parser's `MAX_ROWS`.
- The shell stops a file dropped outside the drop zone from opening in the tab, which would end the
  in-memory session.
- Amounts and counts get thousands separators from the digits of the API's decimal strings
  (`components/format.ts`), never through a floating-point number.
- History (`components/HistoryScreen.tsx`) shows `GET /assessments`: the last 7 days, newest first, no
  costs. There is one for each kind, `servers`, `aws_account`, `azure_estate` and `gcp_estate`: the call returns all and the page filters, so a
  list that was cut never leads to "there are none". It loads when opened
  and on Refresh, never by itself, and keeps nothing afterwards; the status of an assessment that the
  tracker follows is live. A
  malformed row is left out and the page says so; a malformed answer is an error, never an empty
  list. Every status links to its assessment: one that was never started asks for the monthly cost,
  and the failed ones say what happened and can be deleted.
- To check it by hand: open History with no assessments (it offers a new one), run one, press
  Refresh, open it from its file name, delete it and open History again (it is gone).

## Running assessments

`src/tracker/tracker.ts` owns every assessment of the session from the submitted upload to its final
state, whatever page is shown. Pages only look at it (`useSyncExternalStore`), so leaving one stops
nothing, and there is one poller per assessment.

- **Why the tab matters.** The repeated start call is what takes an assessment from the malware scan to
  the queue, so the tab must stay open and signed in until the scan is done. From then on the backend
  finishes alone. The upload form, the overview and the assessment page say so.
- **Where it shows.** "Running" beside the option in the sidebar on every page (open, closed or
  narrowed; on small screens also a mark on the menu button, named in its label), a panel on the
  overview and the upload page (`components/RunningPanel.tsx`), and the status in History.
- **Notices** (`shell/ShellNotices.tsx`), only while the user is not on that assessment's page: complete,
  did not complete, longer than expected (the 20 minute bound), progress could not be checked, or needs
  its monthly cost again (the service put a restored one back). Two show at a time. Opening the
  assessment takes its notice away and asks again if the polling stopped.
- **The bound** counts time awake: one round counts for at most two minutes, so a computer that slept does
  not use it up. It starts again, once, when the scan is done and the assessment is queued.
- **Going on by itself.** What stopped without an end is taken up again when the browser is online again,
  when the tab is shown again, or when a fresh list says `QUEUED`. One after the other, 3 s apart, and
  after an `online` or a shown tab each at most every 30 s. Each such event is good for one more go per
  assessment, also when its last try was still under way; without an event nothing is tried again. The
  next answer takes back "could not be checked"; if it fails again, nothing is said twice.
- **Request volume.** The assessment on the page polls at the normal pace. The others wait that time
  multiplied by the number of assessments being polled. In a hidden tab nobody polls more often than
  every 30 s; showing the tab catches up. A change of the number applies to waits already under way.
- **After a reload or sign-in** the memory is empty, so the list (`GET /assessments`) is asked for once
  (History shares that request). `QUEUED` ones under 2 hours old are followed again, read-only, at
  most 10; so are `READING` ones (see "Connecting an AWS account"). `PENDING` ones under 60 minutes old, at most 10, are shown as "Not started" and never
  polled: starting needs the cost, which only the browser that uploaded the file had. The backend
  expires them after about 60 minutes, so older ones are left out (`PENDING_MAX_AGE_MS`; a test keeps it
  equal to `pending_max_age_minutes` of the dev stack). If the list fails, nothing is said.
- **A failed upload** leaves a `PENDING` record that the service cannot tell from one to start. This
  session remembers it: it is left out of the panel, and History says "Upload may not have finished". After a
  reload that is forgotten, and it is listed as "Not started" until it expires; its page says what to do
  if the file did not finish uploading.
- **Limit: a second tab.** Tabs share nothing (memory only). Another tab shows what the list said when it
  was opened or History was last loaded there: one that still waits for its scan in the first tab is "Not
  started" in the second, and asks for the cost. Starting it there too is harmless, since the start call
  can be repeated.
- **The end of the session** (sign-out, expiry, a 401, another user) aborts every call and forgets
  everything; an answer that is still on its way changes nothing, and a file still being checked is not
  sent. A 404 or 410 removes the entry.
- Entries carry their migration option (`OptionId`), so another option can use the tracker: pass its
  ID to `submit`, `watch` and the panel. The list says the kind of each assessment. Until it, or the result, has,
  the menu marks no option on an assessment's page (`knownOption`), and its links and a deletion lead to the overview.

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
  exchange, so the code never stays in history or the address bar. `index.html` and the web host
  (CloudFront or Cloudflare Pages) both send `Referrer-Policy: no-referrer`.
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
  `infra/envs/dev` (served with `Content-Type: application/json`; CloudFront and Cloudflare Pages both answer a
  missing file with `index.html`, which the app rejects by its type). Exactly these keys, all strings:
  `apiBaseUrl`, `cognitoDomain`, `clientId`, `userPoolId`, `region`, `redirectUri`, `logoutUri`,
  `uploadOrigin`, `reportsOrigin`. Unknown or missing keys, `http` URLs, and a `redirectUri` or
  `logoutUri` on another origin than the page are refused. Optional keys: `selfSignUpEnabled`, `accountReaderRoleArn`,
  `azureIssuer` and `azureReaderRoleArn`.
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

## Collector scripts

`collector.plugin.ts` copies `migrateiq_collect.py`, `migrateiq_collect_azure.py` and `migrateiq_collect_gcp.py` from `collector/`, in the root of the
repository, to `assets/` in the build and gives the pages of AWS, Azure and GCP to AWS their address and SHA-256. The
build fails if a script is missing or if its checksum is not the one in the page. Never commit a copy here. What a page says
about its script must stay true of it; `tests/aws.test.tsx`, `tests/azure.test.tsx` and `tests/gcp.test.tsx` tie the commands, names, limits and permissions.

## CSP (CLAUDE.md rule 10)

The policy is defined once, in `infra/modules/web/security_headers.json`, and read by the CloudFront
response headers policy (`cloudfront.tf`) and by `scripts/render_pages_headers.py`, which renders the
Cloudflare Pages `_headers` file. It is the source of truth:
`script-src 'self'`, `style-src 'self'`, no `unsafe-*`, and `connect-src 'self'` plus the API,
upload and Cognito origins. `tests/csp.test.ts` reads that file, checks the dev wiring, runs a
production build into a temporary directory and asserts that `index.html` has no inline script,
style or event handler and loads nothing from another origin, and that the bundle has no `eval`.

## Dev stack switches (`infra/envs/dev`)

The bootstrap stack grants the apply role what these need, so they are on by default:

- **Managed login domain.** The prefix is derived as `<name_prefix>-<first 8 hex of
  sha256(account ID)>`: globally unique, no account ID in code, and hex cannot spell `aws`,
  `amazon` or `cognito`. `cognito_domain_prefix` overrides it (`""` turns the domain and the
  client's OAuth flow off). The client's callback and logout URLs are the app origin's
  `/auth/callback` and `/` (`web_app_origin`, else the CloudFront origin; with neither, OAuth stays off).
- **Uploads bucket CORS** (`enable_upload_cors`): POST from the app origin only.
- **Worker event source mapping** (`enable_worker_event_source_mapping`): without it the queue is
  never consumed.

The deploy workflow passes `web_app_origin` (the Cloudflare Pages address; it is also the API's CORS
origin) or, with CloudFront, `allowed_origin` read from state (the module origin cannot be wired to
the API without a dependency cycle), and writes `config.json` from `frontend_build_env` through
`scripts/validate_frontend_config.py`. On Pages it also renders `_headers` and `_redirects`
(`scripts/render_pages_headers.py`); see `docs/web-hosting.md`.
`frontend_build_env` never emits null: a missing or switched-off piece is an empty string, which
the validator accepts and the app answers with its configuration error page.

Local development against dev needs `http://localhost:5173/auth/callback` added to the client's
callback URLs; it is not added by default.

## Third-party notices

- Roboto (`@fontsource/roboto` 5.3.1, latin subsets, self-hosted): Copyright 2011 The Roboto Project Authors,
  licensed under the SIL Open Font License, Version 1.1. The licence text ships with the package
  (`node_modules/@fontsource/roboto/LICENSE`).
