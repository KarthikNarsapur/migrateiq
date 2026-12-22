# End-to-end runbook: dev (T2-8)

A person runs this against the **dev** environment, once, after every precondition in step 0 holds.
It proves five things through the real system: self sign-up and sign-in with MFA, a clean file that
produces a report, a malware test file that is rejected and raises an alarm, a cross-tenant attempt
that is refused, and an expired result that answers 410. The results table in step 6 feeds the FTR
evidence pack (`docs/product-plan.md`, section 8: "The end-to-end runbook has been run against dev
by a person and every expected result observed").

It describes the system as it is live on `main` and dev: the web app on Cloudflare Pages
(`docs/web-hosting.md`), self sign-up with a derived tenant (`docs/self-signup.md`), the deploy
pipeline (`.github/workflows/deploy-dev.yml`) and the committed price snapshot.

## Rules for the operator

- **Dev only.** Never run any step against production. Production is a separate AWS account; if the
  console or `AWS_PROFILE=<your-profile>` points anywhere but the dev account, stop.
- **Read-only AWS commands only**, always with `AWS_PROFILE=<your-profile>`. The only changes this
  runbook makes are the clearly marked *dev-only test-data changes* in step 4b and step 5, made in
  the console on items that this run created and restored afterwards, plus the optional SNS
  subscription in 0.3 and the writes in 0.6, which are checks that they are denied.
- **Nothing sensitive in evidence or in this repository.** No tokens, pre-signed URLs, passwords,
  TOTP secrets or QR codes, email addresses, account IDs or ARNs. Correlation IDs, assessment IDs
  and alarm names are fine. Crop or blur screenshots before you store them. Evidence goes in the
  FTR evidence store, not in git.
- Placeholders used below: `<app-url>` (the web app origin, `https://migrateiq-dev.pages.dev`
  unless Cloudflare appended a suffix or `WEB_APP_ORIGIN` is set), `<api-base-url>` (the API stage
  invoke URL, ending in the stage name), `<id-token>`, `<tenant-a-id>`, `<tenant-b-id>`,
  `<test-user-a>`, `<test-user-b>`, `<user-pool-id>`, `<upload-bucket>`, `<table-name>`,
  `<assessment-a-id>` and so on. Never write the real values into this file.

## Contents

0. Preconditions
1. Self sign-up and sign-in with MFA
2. Clean upload, report and CSV escaping
3. Malware test file (EICAR) through the real upload flow
4. Cross-tenant attempt
5. Expired result (410), then past TTL (404)
6. Cleanup and recording results

---

## 0. Preconditions

Tick every box before step 1. Record the date and your initials against each in the results table
(step 6). If one cannot be ticked, the run is not valid: stop and record why.

### 0.1 Pipeline and bootstrap

- [ ] **Bootstrap applied** and current (`infra/bootstrap/README.md`, "Applying a later change"):
      the apply script ends with a second plan that says `No changes`.
- [ ] **The latest `deploy-dev` run on `main` is green** (GitHub: Actions, deploy-dev). It builds
      the Lambda package, applies the dev stack, renders `config.json` and publishes the frontend to
      Cloudflare Pages. A green run with the `publish-web` job skipped means the Cloudflare secret
      or variable is missing and the app was not published: that is not valid.
- [ ] **A second deploy ran after the first.** Only matters on a fresh stack: the first run has no
      origin in state, the second reads it back. Not needed once `<app-url>/config.json` loads.
- [ ] **The app is up.** `<app-url>` shows a sign-in page and `<app-url>/config.json` loads with
      `apiBaseUrl`, `userPoolId` and `cognitoDomain` (an https URL); all are public endpoints. No CloudFront
      distribution is involved (`enable_cloudfront` is off, `WEB_HOSTING` is unset or `cloudflare-pages`).
- [ ] **Dev switches are on.** They default to on in `infra/envs/dev/variables.tf`; confirm they
      took effect (all read-only):

      | Switch | Default | Without it | Check |
      |---|---|---|---|
      | `enable_worker_event_source_mapping` | `true` | The queue is never consumed: step 2 stays `QUEUED` | Lambda console, `migrateiq-dev-assessment-worker`, Configuration, Triggers: one SQS trigger, Enabled |
      | `cognito_domain_prefix` | `null` (derives a prefix from the account) | No managed login domain: nobody can sign in | Cognito console, user pool, App integration, Domain exists; `cognitoDomain` in `config.json` is an https URL |
      | `enable_upload_cors` | `true` | The browser cannot POST the upload form to S3 | `AWS_PROFILE=<your-profile> aws s3api get-bucket-cors --bucket <upload-bucket>`: one rule, `POST`, origin `<app-url>` |
      | `enable_self_signup` | `true` (needs the Lambda package) | No "Sign up" link; step 1 cannot start | Cognito console, user pool, Sign-up experience: self-registration enabled; the pool has a Pre token generation Lambda trigger |

### 0.2 Price snapshots

- [ ] **The AWS Price List snapshots are committed**, one per Region
      (`backend/src/migrateiq/core/price_snapshots/`, `source` `aws-price-list`), and the deployed
      package includes them (the package build prints `price snapshots included: 35` in the job log).
- [ ] **The snapshots are fresh.** They must be refreshed at least every 30 days: run
      `python3 scripts/build_price_snapshot.py` (public price list, no AWS credentials, all Regions,
      about 6 GB downloaded one file at a time), check that it reports no Region as not written,
      commit the new files and ship them; the next deploy packages them. The code refuses a snapshot older than 35 days
      (`MAX_SNAPSHOT_AGE` in `backend/src/migrateiq/core/price_snapshot.py`), which the 30-day
      practice keeps clear of. Check `generated_at` in the file against the day of the run.

A Region without a packaged snapshot is not offered: `assessment_start` answers **400**
(`invalid_region`). If the chosen Region's snapshot is stale or fails its check, or the package has
none at all, it answers **503** (`service_unavailable`, `Retry-After: 5`) before it looks at the scan tag, so neither step 2 nor step 3 can get past
`PENDING`, and no report can be produced (CLAUDE.md rule 13). Steps 1, 4a and 4b do not need the
snapshot.

### 0.3 Alarm email

The deploy workflow passes the GitHub Actions secret `ALARM_EMAIL` to Terraform as the sensitive
variable `alarm_email` (`TF_VAR_alarm_email`); the address is never committed or printed (personal data,
`docs/alarms.md`, "Email subscription"). If the secret is not set, no subscription exists. So,
before this run, a person:

- sets the repository secret `ALARM_EMAIL` and lets a deploy run (any merge to `main`, or a manual
  run of the deploy workflow);
- confirms the subscription from the email SNS sends ("AWS Notification - Subscription
  Confirmation"); until then the subscription is `PendingConfirmation` and nothing is delivered.

Pull request plans do not receive the secret, so their plan shows the subscription as removed;
that is expected and harmless (only the deploy applies).
SNS deletes an unconfirmed email subscription after about three days; the next deploy creates it
again and sends a new confirmation email.

Then:

- [ ] **The subscription is Confirmed**: someone opened the "AWS Notification - Subscription
      Confirmation" email and clicked Confirm subscription. Check: SNS console, Topics,
      `migrateiq-dev-alarms`, Subscriptions: status `Confirmed`. Read-only CLI:
      `AWS_PROFILE=<your-profile> aws sns list-subscriptions` and look for the topic name in the
      output (do not paste the endpoint into evidence).
- [ ] Use a shared team mailbox, not a personal one, and never write the address into the repo.
      Cognito's default sender also mails the sign-up codes in step 1 (about 50 a day account-wide).

### 0.4 Two test accounts in two tenants (self sign-up)

Nobody creates users or sets a tenant. Each sign-up becomes its own tenant: a Cognito Pre Token
Generation trigger (`backend/src/migrateiq/handlers/pre_token_generation.py`,
`backend/src/migrateiq/common/cognito_trigger.py`, `docs/self-signup.md`) puts the claim
`custom:tenant_id` = `t-<sub>` into the ID token, where `<sub>` is the user's Cognito `sub`.
Nothing the client sends can choose it.

| | Account | Tenant (known after step 1) |
|---|---|---|
| A | `<test-user-a>`, an email address the tester can read | `<tenant-a-id>` = `t-` + A's `sub` |
| B | `<test-user-b>`, a **different** address | `<tenant-b-id>` = `t-` + B's `sub` |

A second tenant is a second sign-up with a different email address. A plus-address of a shared
mailbox works (for example `team+runbook-a@example.com` and `team+runbook-b@example.com`, if the
mail provider supports it). Use made-up, obviously test addresses and never write them into this
file. Each tester needs an authenticator app (TOTP) on a device they control.

The attribute stays empty on self sign-up users; the claim is added at token issue. After step 1,
read-only:

```
AWS_PROFILE=<your-profile> aws cognito-idp admin-get-user \
  --user-pool-id <user-pool-id> --username <test-user-a>
```

Expected: `UserStatus` `CONFIRMED`, `UserMFASettingList` contains `SOFTWARE_TOKEN_MFA`, and an
attribute `sub` (record it as your own note: `<tenant-a-id>` is `t-` plus that value). The
`custom:tenant_id` attribute is absent or empty here; it is the **ID token** that carries the
claim (step 1, "Check the tenant claim"). Capture the output with the email and `sub` redacted in
the evidence copy.

Tenant IDs are valid by `validate_tenant_id` in `backend/src/migrateiq/common/auth.py`; a derived
`t-<sub>` always is. The `t-` prefix is reserved: never create an administrator user with a `t-`
tenant.

### 0.5 Where the URLs and names come from

All from the dev stack's Terraform outputs (`infra/envs/dev/outputs.tf`). Reading outputs is
read-only, but needs access to the state bucket (use the same `-backend-config` values as the
pipeline):

```
cd infra/envs/dev
AWS_PROFILE=<your-profile> terraform init -input=false \
  -backend-config="bucket=<state-bucket>" -backend-config="kms_key_id=<state-kms-key-arn>"
AWS_PROFILE=<your-profile> terraform output -raw web_app_origin       # <app-url>
AWS_PROFILE=<your-profile> terraform output -raw api_invoke_url       # <api-base-url>
AWS_PROFILE=<your-profile> terraform output -raw user_pool_id         # <user-pool-id>
AWS_PROFILE=<your-profile> terraform output -raw upload_bucket_name   # <upload-bucket>
AWS_PROFILE=<your-profile> terraform output -raw reports_bucket_name  # <reports-bucket>
AWS_PROFILE=<your-profile> terraform output -raw app_table_name       # <table-name>
```

Run only `init` and `output`; never `plan` or `apply` from a workstation. Without state access,
`<app-url>/config.json` lists `apiBaseUrl`, `userPoolId` and the other runtime values, and the
Cloudflare Pages project `migrateiq-dev` shows the app address.

### 0.6 Bucket controls (T2-1 checklist)

The post-apply checklist (a) to (j) in `infra/modules/storage/README.md` is part of this run.
Steps 2 and 3 cover (f), (g) and (i). Run the others from that README and record them in the
results table as rows 0.6a to 0.6j. Items (a), (c) and (d) are attempted writes that must be
**denied**; run them exactly as that README says, and nothing else. Item (b) is read-only:

```
AWS_PROFILE=<your-profile> aws guardduty list-malware-protection-plans
AWS_PROFILE=<your-profile> aws guardduty get-malware-protection-plan --malware-protection-plan-id <plan-id>
```

Expected: `Status` `ACTIVE`. The plan ID is the `scan_protection_plan_id` output.

---

## 1. Self sign-up and sign-in with MFA

Browser: a current Chrome or Firefox, a fresh private window, DevTools open (F12) before you load
the page.

### Actions

1. Open `<app-url>`. Expect a sign-in button, no data.
2. Choose sign in. The browser goes to the Cognito managed login domain. Choose **Sign up**, enter
   `<test-user-a>` and a new password (the pool's policy applies: length, upper, lower, number,
   symbol).
3. Cognito emails a confirmation code to that address. Enter it. (If it does not arrive, check spam
   and the 50 a day default-sender cap in `docs/self-signup.md`.) If the page shows "User cannot be
   confirmed. Current status is CONFIRMED", the account works: go back to the site and choose Login.
   Record it (`docs/self-signup.md`, "Code entry error seen on the classic pages").
4. Sign in. Cognito asks you to set up an authenticator app: scan the QR code with your app, enter
   the 6-digit code. **Do not screenshot the QR code or the secret.**
5. You return to `<app-url>`, signed in, on the On-Prem to AWS overview.
6. Sign out, then sign in again: this time Cognito asks for the password and then a TOTP code.
   Enter a wrong code once: it is refused. Then enter the right code.
7. Repeat steps 2 to 5 for `<test-user-b>` (a different email address) in a **different** private
   window (or browser profile), and keep both windows open for step 4.

### Check that no token is stored

In DevTools of the signed-in window:

1. Application (Chrome) or Storage (Firefox), Local Storage, the `<app-url>` origin: **no entries**.
2. Session Storage, the `<app-url>` origin: **no entries** (one short-lived PKCE record exists only
   during the redirect and is removed before the code exchange).
3. Cookies for `<app-url>`: **none**. Cookies on the Cognito domain belong to the managed login and
   are expected.
4. IndexedDB for `<app-url>`: **none**.
5. Console: `Object.keys(localStorage).length` and `Object.keys(sessionStorage).length` both
   print `0`.
6. Network tab, any request to `<api-base-url>`: the request has an `Authorization` header (do not
   copy its value into evidence). The address bar shows no `code=` parameter after the callback.
7. Reload the page: the app has to go through sign-in again (the managed login may complete it
   without asking for the password while its own session lasts). Tokens live only in module memory
   (`frontend/src/auth/tokenStore.ts`).

### Check the tenant claim

Take A's ID token with the procedure in step 4 ("Getting B's ID token without storing it"),
run in A's signed-in window and read into `ID_TOKEN_A` instead of `ID_TOKEN_B`, then decode the
payload **locally** (never in an online decoder), for example in a terminal:

```
python3 -c "import sys,json,base64; p=sys.stdin.read().strip().split('.')[1]; p+='='*(-len(p)%4); d=json.loads(base64.urlsafe_b64decode(p)); print(d.get('token_use'), d.get('custom:tenant_id'), d.get('sub'))" <<< "$ID_TOKEN_A"
```

Expected: `id`, then `custom:tenant_id` equal to `t-` plus the printed `sub` (that is
`<tenant-a-id>`). Do the same for B: its tenant differs from A's. If the claim is absent, the API
answers 403 `forbidden` (`missing_tenant_claim`), which fails closed. Record only the
`t-<first 8 characters of sub>` form in evidence, never a token.

### Expected

- Sign-up needs the emailed code, and MFA is required for both users; a wrong TOTP code is refused.
- No token in localStorage, sessionStorage, cookies or IndexedDB of the app origin.
- `admin-get-user` (0.4) shows `CONFIRMED` and `SOFTWARE_TOKEN_MFA`.
- The ID token of each user carries `custom:tenant_id` = `t-<sub>`, and the two tenants differ.

### Evidence

- Screenshot of the TOTP prompt (no QR code, no secret).
- Screenshots of the empty Local Storage and Session Storage panels with the origin visible
  (`pages.dev` is public; crop the address if your evidence store is shared outside the project).
- Redacted `admin-get-user` output for both users, and the claim check output (tenant shortened).

---

## 2. Clean upload, report and CSV escaping

Signed in as `<test-user-a>`.

### 2a. Clean CSV

Sample: `docs/runbooks/samples/clean-inventory.csv` (eight made-up servers; the columns are the CSV
template's: `name, os, vcpu, memory_gb, storage_gb, cpu_utilisation_pct, memory_utilisation_pct,
environment`). An RVTools `.xlsx` export with made-up data can be used as well; record which.

Actions:

1. Choose "New assessment" in the sidebar, under "On-Prem to AWS" (it is there on every page). On the
   upload screen choose the sample file and enter a current monthly cost of `5000.00`. Submit once without
   a Region: the form says "Choose the AWS Region whose prices to use." and sends nothing. Then choose
   "Asia Pacific (Mumbai), ap-south-1".
2. Submit. The app requests the upload form, posts the file to S3, then calls start and polls. While it
   is still scanning, open "AWS to AWS" in the sidebar. Expected: "On-Prem to AWS" says "Running", the
   Network tab still shows `start` calls, "New assessment" lists the file under "Running now", and a
   notice appears when it ends; follow its link. Keep the tab open until the scan is done.
3. Note the assessment ID from the address bar (`<app-url>/assessments/<assessment-a-id>`).
4. Repeat 1 to 3 with the same file and Region, and a monthly cost of `1.00` (a deliberately low figure: it
   makes the savings negative, which step 2c uses). Note this second ID as `<assessment-a2-id>`;
   step 5 uses it.
5. Choose "History" in the sidebar, under "On-Prem to AWS". Expected: both assessments, newest first,
   with the file name, your local date and time, "Complete" and 8 servers, and no cost anywhere. A
   file name opens its assessment. In `<test-user-b>`'s window, History does not list them.

Expected sequence (the API's names; the app shows them as status text):

| Stage | Where to see it | Expected |
|---|---|---|
| Created | `POST <api-base-url>/assessments/upload-url` in the Network tab | 200, body with `assessment_id`, an upload form and `expires_in: 300`. The item is `UPLOAD_PENDING`. |
| Uploaded | POST to `<upload-bucket>` | 204 from S3 |
| Scanning | `POST .../assessments/<assessment-a-id>/start` | 202 `{"status":"PENDING"}` (the API's name for `UPLOAD_PENDING`) while GuardDuty has not tagged the object; the app calls start again |
| Clean | scan tag (below) | `GuardDutyMalwareScanStatus` = `NO_THREATS_FOUND`, usually within a minute or two |
| Queued | start | 202 `{"status":"QUEUED","assessment_id":"<assessment-a-id>"}` |
| Completed | `GET .../assessments/<assessment-a-id>` | first 202 `QUEUED`, then 200 with `status: COMPLETED`, `summary`, `tco` (with `customer_presentable: true`, `pricing_source: "aws-price-list"`) and `servers` |

The results screen shows "AWS prices for Asia Pacific (Mumbai), ap-south-1", the TCO and the eight servers. The Red Hat server carries the finding
"Red Hat or SUSE licence premium not included".

**Expected figures for `<assessment-a-id>`** (sample file, Region `ap-south-1`, current cost
`5000.00`, the committed snapshot of the day; a newer snapshot can move them slightly, so compare with the snapshot's
`price_list_version`):

| Figure | Expected |
|---|---|
| Servers | 8 |
| AWS monthly cost, On-Demand | `883.36` USD |
| Saving, On-Demand | `82.33` % against the current cost of `5000.00` |
| Savings Plan rows and columns (monthly, annual, saving, percent) | **Not available**, with the reason "AWS publishes Savings Plan rates outside the Price List API; they are not included" and the count of servers without a rate |

Savings Plan figures are not available **by design**: the AWS Price List has no Savings Plan rates,
so the backend withholds every Savings Plan figure rather than show On-Demand numbers under those
names (`docs/reports.md`, "Savings Plan figures"). Seeing real Savings Plan numbers would be the
defect. Any other On-Demand figure that disagrees with the table above is a failure: record the
snapshot version and the figure seen.

Scan tag, read-only (the object key is the item's `upload_key`; list it by prefix):

```
AWS_PROFILE=<your-profile> aws s3api list-objects-v2 --bucket <upload-bucket> \
  --prefix incoming/<tenant-a-id>/<assessment-a-id>/ --query 'Contents[].Key'
AWS_PROFILE=<your-profile> aws s3api get-object-tagging --bucket <upload-bucket> \
  --key incoming/<tenant-a-id>/<assessment-a-id>/<object-uuid>
```

Expected: `TagSet` contains `GuardDutyMalwareScanStatus` = `NO_THREATS_FOUND` (checklist item (f)).

Logs (CloudWatch Logs Insights, log groups `/aws/lambda/migrateiq-dev-upload-url`,
`/aws/lambda/migrateiq-dev-assessment-start`, `/aws/lambda/migrateiq-dev-assessment-worker` and
`/aws/lambda/migrateiq-dev-assessment-get`, last hour):

```
fields @timestamp, @log, level, message, correlation_id
| filter tenant_id = "<tenant-a-id>"
| filter message in ["upload_url_issued", "assessment_queued", "assessment_completed",
    "assessment_read", "request_failed", "tenant_isolation_violation"]
| sort @timestamp asc
| limit 100
```

Expected: `upload_url_issued`, `assessment_queued` from start, `assessment_completed` from the
worker, then `assessment_read`; no `request_failed` at level ERROR and no
`tenant_isolation_violation`.

### 2b. PDF and CSV download

1. On the results screen of `<assessment-a-id>` choose Download PDF, then Download CSV. Each
   download happens **in the same tab**: no new tab or window opens, the page stays signed in, and
   the browser saves the file (the response is `Content-Disposition: attachment`).
2. In the Network tab, `GET .../assessments/<assessment-a-id>/report/pdf` answers 200 with
   `{"assessment_id", "format": "pdf", "url", "expires_in": 300}`; the same for `csv`. The browser
   then downloads `migrateiq-assessment-<assessment-a-id>.pdf` and `.csv` directly from S3.
3. Link expiry: copy the `url` from the response body into a scratch note **on your machine only**
   (it carries temporary credentials: never paste it into evidence, chat or a ticket). Wait 6
   minutes, open it in a new private window: S3 answers 403 `AccessDenied` with "Request has
   expired". Delete the note.

Expected: both files download without a new tab; the CSV and PDF show On-Demand `883.36` USD and
Savings Plan rows as `Not available`; each link works for 5 minutes and then expires; `expires_in` is
`300`.

### 2c. CSV formula cells are neutralised

Two layers (CLAUDE.md rule 6, `docs/reports.md`, "Escaping"):

1. **Input layer.** Upload `docs/runbooks/samples/formula-injection.csv` (one server is named
   `=1+1`) with any monthly cost. Expected: the assessment ends `INVALID`, not `COMPLETED`; the app
   shows "The file could not be read as an inventory." and the API body lists
   `3:name:formula_like`. No report exists for it. A crafted server name **cannot** reach the CSV
   report, because the parser (`backend/src/migrateiq/core/inventory.py`) refuses any cell that
   starts with `= + - @`, a tab or a carriage return.
2. **Output layer.** Download the CSV of `<assessment-a2-id>` the same way (cost `1.00`, so every
   saving is negative) and open it in Excel,
   LibreOffice Calc or Google Sheets (import, do not let it auto-convert). Expected: the saving
   cells read `'-…` and show as **text** (for example `-…USD` left-aligned with the apostrophe
   visible in the cell editor), not as a number or formula; no cell is evaluated. In a text editor
   the cells begin with a single quote.

The escaping of crafted names in the export is covered by unit tests
(`backend/tests/test_report_core.py`), because the input layer stops them first.

### Evidence

- Screenshot of the results screen with `<assessment-a-id>` visible.
- The `get-object-tagging` output.
- The Logs Insights result (correlation IDs are fine to keep).
- The downloaded PDF and CSV (made-up data only), and a screenshot of the expired-link answer
  without the URL.
- Screenshot of the `INVALID` screen with `3:name:formula_like`, and of the spreadsheet showing a
  negative saving as text.

---

## 3. Malware test file (EICAR) through the real upload flow

The EICAR test file is a harmless, industry-standard string that every antivirus product, and
GuardDuty Malware Protection for S3, reports as malware. It is used here to make GuardDuty tag an
upload `THREATS_FOUND`.

### Do not commit it

The EICAR string is **never** committed to this repository, pasted into a doc, issue, PR or chat,
or attached to evidence. gitleaks, GitHub and antivirus scanners on laptops and in CI may flag or
quarantine anything that contains it. `backend/tests/test_runbook_static.py` fails the build if the
string appears anywhere in the repository.

Create it locally, just before the step, outside the repository:

1. Get the 68-character test string from the EICAR organisation's own website (eicar.org, the
   anti-malware test file page). Copy it from there; do not retype it from memory.
2. Save it, as the only content of the file, as `eicar-test.csv` in a temporary folder outside any
   git checkout (for example your Downloads folder). A plain text editor is enough; no trailing
   characters other than an optional newline.
3. Your laptop's antivirus may delete or quarantine the file at once. If it does, use a machine or
   folder where that is acceptable and approved by IT (ask first), or a disposable VM. Do not turn
   off endpoint protection on a managed laptop.

The browser-side checks (`frontend/src/upload/guard.ts`) accept it: the name ends in
`.csv`, it is not empty and does not start like a zip archive.

### Actions

Signed in as `<test-user-a>`:

1. Upload `eicar-test.csv` with a monthly cost of `100.00`. Note the ID as `<assessment-eicar-id>`.
2. The app calls start repeatedly while the scan runs (202 `PENDING`).
3. Delete the local file once the upload has finished.

### Expected

| Check | Expected |
|---|---|
| Scan tag (read-only, as in 2a with `<assessment-eicar-id>`) | `GuardDutyMalwareScanStatus` = `THREATS_FOUND` |
| Start / status | `POST .../start` answers **200** `{"status":"REJECTED","message":"The file could not be accepted."}`; `GET .../assessments/<assessment-eicar-id>` answers the same. The app shows "The file could not be accepted." Nothing in the answer says why. |
| Logs | `/aws/lambda/migrateiq-dev-assessment-start`: `assessment_rejected` with `reason` `scan_not_clean`. The worker never sees the file. |
| Object read | `AWS_PROFILE=<your-profile> aws s3api head-object --bucket <upload-bucket> --key <eicar-object-key>` is **denied** (403) for any principal: the bucket policy denies reads of objects not tagged clean (checklist item (g)). Do not try to download it. |
| GuardDuty | GuardDuty console, Findings: a malware finding for the uploads bucket object (for example `Object:S3/MaliciousFile`). |
| Alarm | `migrateiq-dev-scan-threats` goes to `ALARM` within about 5 minutes (period 300 s, `AWS/Events` `TriggeredRules` on the rule `migrateiq-dev-scan-threats`), and back to `OK` later. |
| Email | An "ALARM: migrateiq-dev-scan-threats …" email arrives at the confirmed address, and later an "OK" email. |

Read-only alarm checks:

```
AWS_PROFILE=<your-profile> aws cloudwatch describe-alarms --alarm-names migrateiq-dev-scan-threats \
  --query 'MetricAlarms[].{state:StateValue,reason:StateReason}'
AWS_PROFILE=<your-profile> aws cloudwatch describe-alarm-history --alarm-name migrateiq-dev-scan-threats \
  --max-records 20 --query 'AlarmHistoryItems[].[Timestamp,HistoryItemType,HistorySummary]'
```

### This also proves the alarm topic's KMS condition

The alarm topic is encrypted with a customer managed key whose policy lets
`cloudwatch.amazonaws.com` use it only with `aws:SourceAccount` equal to this account. That
condition is **unverified** (`docs/alarms.md`, "Unverified: the KMS source condition";
`infra/modules/alarms/main.tf`). The email arriving proves it.

If the alarm reached `ALARM` but **no email arrived**:

1. Check the subscription is still `Confirmed` (0.3) and the mailbox's spam folder.
2. Read the alarm history above with `--history-item-type Action`. A line like "Failed to execute
   action" naming KMS (for example `KMS.AccessDeniedException`) or SNS publish means the key policy
   refused CloudWatch.
3. Documented fallback (`docs/alarms.md`): remove the `aws:SourceAccount` condition from the
   CloudWatch statement of the alarm key policy, through a reviewed change and the pipeline.
   **Never widen the principal.** Record the result here either way.

If the alarm **never** left `OK` or `INSUFFICIENT_DATA` although the tag is `THREATS_FOUND`, the
open question from `docs/e2e-runbook-notes.md` has its answer: `TriggeredRules` is not emitted for a
rule with no target. Record it as a failure; the fix is a rule target (needs
`events:PutTargets` in bootstrap) or a different metric. A silent alarm is not evidence of health
(`docs/alarms.md`).

### Evidence

- `get-object-tagging` output showing `THREATS_FOUND`.
- Screenshot of the `REJECTED` screen and the start response body (correlation ID visible).
- The `assessment_rejected` log line.
- The denied `head-object` output.
- GuardDuty finding ID (screenshot of the finding header).
- `describe-alarm-history` output and the alarm email (headers and body, address redacted).

---

## 4. Cross-tenant attempt

User B tries to read user A's assessment through the API.

### What the code logs, and what it does not

Be precise here, because the plan text expects "404 and a `tenant_isolation_violation` log", and
the code gives a 404 **without** that log for this test:

- The repository builds every key from the caller's verified tenant
  (`backend/src/migrateiq/common/tenancy.py`). B's request for A's ID reads
  `pk = TENANT#<tenant-b-id>`, `sk = ASSESSMENT#<assessment-a-id>`. That item does not exist in B's
  partition, so DynamoDB returns nothing and every endpoint answers **404 `not_found`**, exactly
  as for an ID that never existed. The log line is `request_failed` with `error_reason`
  `assessment_not_found` (level WARNING). **No `tenant_isolation_violation` is logged, and none
  should be**: nothing foreign was ever returned to the code.
- `tenant_isolation_violation` is logged only where data that does not belong to the caller
  actually reaches the code:
  - the repository guard (`_reject_foreign` in `backend/src/migrateiq/common/tenancy.py`), when
    DynamoDB returns an item or key whose `pk` is not the caller's. The API cannot cause this;
    only a bug or a tampered table could.
  - a stored object key outside the caller's prefix: `upload_key` in `assessment_start`
    (`backend/src/migrateiq/services/starting.py`) and in the worker
    (`backend/src/migrateiq/services/processing.py`), `result_key` in `assessment_get`
    (`backend/src/migrateiq/services/results.py`), and the report keys in `report_url`
    (`backend/src/migrateiq/services/reports.py`). These answer a generic **500**, not 404.

So step 4a proves the refusal (404, indistinguishable), and step 4b proves that the violation log,
its metric filter and its alarm work, by planting a foreign key in B's **own** item.

### Getting B's ID token without storing it

The app keeps the token in memory only. Take it from the browser's Network tab:

1. In B's window, DevTools, Network, click any request to `<api-base-url>` (for example by opening
   B's upload screen and choosing a file; or reload and sign in).
2. Request Headers, `Authorization`: right-click, copy value. That is the raw ID token (no
   `Bearer` prefix); the API's authorizer takes ID tokens only.
3. In a terminal, read it into a shell variable without echo and without history:

   ```
   read -rs ID_TOKEN_B   # paste, then Enter
   ```

4. The token lives for 30 minutes (`id_token_validity_minutes`). A 401 means it expired: copy a
   fresh one. Run `unset ID_TOKEN_B` when done. Never write the token to a file, a ticket or
   evidence, and never paste it into an online JWT decoder.

Optional, to confirm it is B's ID token: in the DevTools console of B's window, decode the payload
of the copied value locally and check `token_use` is `id` and `custom:tenant_id` is
`<tenant-b-id>` (`t-` plus B's `sub`; step 1 already checked this). Do not screenshot the token.

### 4a. B reads A's assessment

`<assessment-a-id>` is from step 2. `<random-uuid>` is a fresh lowercase UUID v4 that exists
nowhere (for example from `python3 -c "import uuid; print(uuid.uuid4())"`).

```
curl -sS -i "<api-base-url>/assessments/<assessment-a-id>" -H "Authorization: $ID_TOKEN_B"
curl -sS -i "<api-base-url>/assessments/<random-uuid>" -H "Authorization: $ID_TOKEN_B"
curl -sS -i "<api-base-url>/assessments/<assessment-a-id>/report/pdf" -H "Authorization: $ID_TOKEN_B"
curl -sS -i "<api-base-url>/assessments/<assessment-a-id>/report/csv" -H "Authorization: $ID_TOKEN_B"
curl -sS -i -X POST "<api-base-url>/assessments/<assessment-a-id>/start" \
  -H "Authorization: $ID_TOKEN_B" -H "Content-Type: application/json" \
  -d '{"current_monthly_cost":"100.00","region":"ap-south-1"}'
```

Expected for **every** call: a `404` status line, body
`{"error":{"code":"not_found","message":"Resource not found","correlation_id":"<id>"}}`,
`Cache-Control: no-store`, `X-Correlation-Id` equal to the body's. The answer for A's ID and for
the random ID differ only in the correlation ID. Nothing about A's assessment changes (A still
sees it `COMPLETED`).

In the app: in B's window open `<app-url>/assessments/<assessment-a-id>`. Expected: "This
assessment was not found."

Control: the same first `curl` with A's token (`ID_TOKEN_A`, obtained the same way) answers 200.

Logs Insights over `/aws/lambda/migrateiq-dev-assessment-get`,
`/aws/lambda/migrateiq-dev-report-url` and `/aws/lambda/migrateiq-dev-assessment-start`:

```
fields @timestamp, @log, message, error_code, error_reason, correlation_id, tenant_id
| filter tenant_id = "<tenant-b-id>"
| sort @timestamp desc
| limit 50
```

Expected: one `request_failed` per call, `error_code` `not_found`, `error_reason`
`assessment_not_found`, the same for A's ID and the random ID. No `tenant_isolation_violation`.

### 4b. The violation log, metric filter and alarm *(dev-only test-data change)*

> **Dev-only test-data change.** This edits one DynamoDB item that this run creates in B's own
> partition. Never do this in production or on an item you did not create. It does not need the
> price snapshot. Expect it to raise two alarms (`-tenant-isolation-violation` and, because the
> answer is a 500, `-api-5xx`): warn whoever reads the alarm mailbox first.

1. Create a pending assessment for B, without uploading anything:

   ```
   curl -sS -i -X POST "<api-base-url>/assessments/upload-url" \
     -H "Authorization: $ID_TOKEN_B" -H "Content-Type: application/json" \
     -d '{"file_name":"runbook.csv","size":100,"content_type":"text/csv"}'
   ```

   Expected: 200 with `assessment_id` (`<assessment-b-id>`). Ignore the upload form; it expires in
   5 minutes.
2. DynamoDB console, table `<table-name>`, Explore items, query `pk` = `TENANT#<tenant-b-id>`,
   `sk` = `ASSESSMENT#<assessment-b-id>`. Write down the value of `upload_key`. Edit the item and
   set `upload_key` to `incoming/runbook-foreign-tenant/<assessment-b-id>/test` (a prefix that is
   not B's tenant; no real tenant ID is needed). Change nothing else. Save.
3. Call start as B:

   ```
   curl -sS -i -X POST "<api-base-url>/assessments/<assessment-b-id>/start" \
     -H "Authorization: $ID_TOKEN_B" -H "Content-Type: application/json" \
     -d '{"current_monthly_cost":"100.00","region":"ap-south-1"}'
   ```

   Expected: `500`, body `{"error":{"code":"internal_error","message":"Internal server error",...}}`
   with a correlation ID. Nothing in the body hints at a tenant.
4. Restore `upload_key` to the value from step 2 (or leave the item: with no upload, the expiry
   check marks it `EXPIRED` after 60 minutes).

Logs Insights over `/aws/lambda/migrateiq-dev-assessment-start` (add the other function log
groups to see that nothing else logged it):

```
fields @timestamp, @log, level, message, operation, correlation_id, tenant_id
| filter message = "tenant_isolation_violation"
| sort @timestamp desc
| limit 20
```

Expected: exactly one line, level `ERROR`, `operation` `start_assessment`, `tenant_id`
`<tenant-b-id>`, the correlation ID from step 3. No item content, no key.

Metric and alarm (T2-6, `infra/modules/alarms/main.tf`): a metric filter per function log group
(`migrateiq-dev-<function>-tenant-isolation`, pattern `{ $.message = "tenant_isolation_violation" }`)
feeds `MigrateIQ/dev` `TenantIsolationViolation`; the alarm
`migrateiq-dev-tenant-isolation-violation` (Sum over 60 s, threshold 1) goes to `ALARM` within a
few minutes and emails the topic.

```
AWS_PROFILE=<your-profile> aws logs describe-metric-filters \
  --log-group-name /aws/lambda/migrateiq-dev-assessment-start
AWS_PROFILE=<your-profile> aws cloudwatch describe-alarm-history \
  --alarm-name migrateiq-dev-tenant-isolation-violation --max-records 10 \
  --query 'AlarmHistoryItems[].[Timestamp,HistoryItemType,HistorySummary]'
```

Expected: the filter exists with that pattern; the history shows `OK` to `ALARM` and the action
sent; the email arrives (this is a second proof of the KMS condition from step 3).

### Evidence

- The five 4a responses (status line and body; the token is not in `curl -i` output, but check).
- Logs Insights results for 4a and 4b.
- The 4b 500 response, the alarm history and the alarm email (address redacted).
- A note that `upload_key` was restored, with time and initials.

---

## 5. Expired result (410), then past TTL (404)

Retention is 30 days (`retention_days` local in `infra/envs/dev/main.tf`, passed to the
functions as `RETENTION_DAYS` and to the `results/` lifecycle). The order of checks in
`assessment_get` and `report_url` (`docs/assessment-flow.md`, "Retention"; `docs/reports.md`):

1. `expires_at` (the TTL attribute, epoch seconds) at or before now: **404**, like an unknown ID.
2. `COMPLETED` and `completed_at` + `RETENTION_DAYS` has passed: **410** `result_expired`, decided
   from the item, without touching S3.

### Method: edit one test item's timestamps (chosen)

Options evaluated:

| Option | Assessment |
|---|---|
| Lower `RETENTION_DAYS` for dev and redeploy | Rejected. It is a Terraform local, not a variable, so it needs a committed change through `main` and a deploy, then another to restore. The minimum the settings accept is 1 day (`backend/src/migrateiq/common/settings.py`), so it still means waiting a day. The same value drives the S3 `results/` lifecycle, so it would expire the results of **every** dev assessment, which deletes data. |
| Edit the test item's `completed_at` in the DynamoDB console | **Chosen.** Immediate, touches one item this run created, does not touch S3 or any setting, and is undone by putting the old value back. The result object stays in S3, so restoring the value restores a normal 200. |

> **Dev-only test-data change.** Use `<assessment-a2-id>` from step 2a, created for this step.
> Never edit an item in production or one you did not create in this run. Write down every
> original value before you change it. Your console role needs `kms:Decrypt` on the table key to
> see and edit items.

### 5a. 410 Gone

1. DynamoDB console, table `<table-name>`, Explore items, query `pk` = `TENANT#<tenant-a-id>`,
   `sk` = `ASSESSMENT#<assessment-a2-id>`. Write down `completed_at` (a string such as
   `2026-01-15T10:20:30Z`) and `expires_at` (a Number).
2. Edit `completed_at` to the same format, 40 days earlier (for example `2025-12-06T10:20:30Z`).
   Keep it a String, keep the exact `YYYY-MM-DDTHH:MM:SSZ` format (a malformed value gives a 500,
   not a 410). Do **not** change `expires_at`. Save.
3. As A:

   ```
   curl -sS -i "<api-base-url>/assessments/<assessment-a2-id>" -H "Authorization: $ID_TOKEN_A"
   curl -sS -i "<api-base-url>/assessments/<assessment-a2-id>/report/pdf" -H "Authorization: $ID_TOKEN_A"
   curl -sS -i "<api-base-url>/assessments/<assessment-a2-id>/report/csv" -H "Authorization: $ID_TOKEN_A"
   ```

   Expected for all three: `410`, body
   `{"error":{"code":"result_expired","message":"The result is no longer available. Upload the file again to run a new assessment.","correlation_id":"<id>"}}`.
   In the app, `<app-url>/assessments/<assessment-a2-id>` shows "The result is no longer
   available. Upload the file again to run a new assessment."
4. Logs: `/aws/lambda/migrateiq-dev-assessment-get` and `/aws/lambda/migrateiq-dev-report-url`
   show `result_expired` (WARNING) with `reason` `retention`, then `request_failed` with
   `error_code` `result_expired`. No ERROR lines, so no 5xx alarm.
5. **Restore** `completed_at` to the value from step 1. The first `curl` answers 200 again.

### 5b. Past TTL: 404

1. Same item. Edit `expires_at` (keep it a Number) to an epoch time one hour in the past
   (`python3 -c "import time; print(int(time.time()) - 3600)"`). Save.
2. The three `curl` calls from 5a now answer **404 `not_found`**, identical to an unknown ID (reads
   filter expired items, because DynamoDB's TTL deletion is not immediate).
3. Either restore `expires_at` to the value from 5a step 1, or leave it. If you leave it, DynamoDB
   TTL deletes the item, usually within a few days, after which the answer is still 404 and the
   item is gone from the console. That deletion is of this run's own test item only; the S3 result
   objects then expire with the `results/` lifecycle. Record which you chose.

### Evidence

- Before and after values of `completed_at` and `expires_at` (screenshot of the item with `pk`
  cropped or the tenant ID visible only as your test value).
- The 410 responses, the app screen and the log lines.
- The 404 responses after the TTL edit, and a note that the values were restored (or that the item
  was left to TTL).

---

## 6. Cleanup and recording results

### Cleanup

- [ ] Every edited item restored (4b, 5a) or deliberately left to expire (4b, 5b), noted in the
      table below.
- [ ] Local `eicar-test.csv` deleted; any scratch note with a pre-signed URL deleted.
- [ ] `unset ID_TOKEN_A ID_TOKEN_B`; terminal closed; private windows closed (this drops the
      in-memory tokens).
- [ ] Alarms back in `OK` (`describe-alarms` for `migrateiq-dev-scan-threats`,
      `migrateiq-dev-tenant-isolation-violation`, `migrateiq-dev-api-5xx`). Tell the alarm mailbox
      readers the run is over.
- [ ] Uploaded objects (including the EICAR object) are left to the `incoming/` lifecycle (7
      days); results to the `results/` lifecycle. Nothing is deleted by hand.
- [ ] Test accounts: keep them for the next run, or disable them in the Cognito console. Deleting
      users is a decision for the owner, and a deleted and re-created user gets a new `sub`, so a
      new tenant (the old tenant's data is orphaned until retention removes it).
- [ ] Nothing from this run was written to the repository, except updates to the results table
      if the team keeps it here (no tokens, URLs, emails, account IDs).

### Rollback

This runbook deploys nothing. If a step fails, do not fix it in the console: record the failure
with its correlation ID, restore any edited item, and fix it through a reviewed change and the
pipeline. A failure in a precondition (0.x) means the run is not valid; start again from step 0
after the fix.

### Results

Copy this table into the FTR evidence pack for each run. One row per check; "Evidence" is a link
to the stored artefact (never the artefact itself if it holds anything sensitive).

| # | Check | Expected | Pass/Fail | Date | Operator initials | Evidence link |
|---|---|---|---|---|---|---|
| 0.1 | Bootstrap applied, latest deploy green, app on Pages loads, dev switches on | All ticked | | | | |
| 0.2 | Price snapshots committed and fresh (refreshed at most 30 days ago) | Package log shows 35 snapshots | | | | |
| 0.3 | Alarm subscription confirmed (email supplied by workflow change or console) | `Confirmed` | | | | |
| 0.4 | Two self sign-up accounts with different emails | Two `CONFIRMED` users | | | | |
| 0.6a–j | Bucket controls checklist (`infra/modules/storage/README.md`) | As listed there | | | | |
| 1.1 | Sign-up with emailed code; sign-in requires TOTP MFA; wrong code refused | MFA prompt, refusal | | | | |
| 1.3 | ID token claim `custom:tenant_id` equals `t-<sub>` for A and B, and differ | As stated | | | | |
| 1.2 | No token in browser storage | Empty storage panels | | | | |
| 2.1 | Clean CSV: PENDING, `NO_THREATS_FOUND`, QUEUED, COMPLETED; On-Demand 883.36 USD, 82.33 % saving at cost 5000 in `ap-south-1`, the Region shown, Savings Plan `Not available` | Results shown | | | | |
| 2.1h | History lists A's two assessments, each opens; B's History does not list them | As stated | | | | |
| 2.2 | PDF and CSV download in the same tab; link expires after 5 minutes | Files, no new tab; 403 after expiry | | | | |
| 2.3 | `=1+1` server name refused at input | `INVALID`, `3:name:formula_like` | | | | |
| 2.4 | Negative figures in CSV neutralised | `'-…` shown as text | | | | |
| 3.1 | EICAR tagged `THREATS_FOUND`, assessment `REJECTED` with generic message | 200 `REJECTED` | | | | |
| 3.2 | EICAR object unreadable | 403 on `head-object` | | | | |
| 3.3 | `migrateiq-dev-scan-threats` alarm and email | `ALARM`, email received | | | | |
| 3.4 | KMS `aws:SourceAccount` condition on the alarm key | Email delivered, no KMS error in history | | | | |
| 4.1 | B reads A's assessment, reports, start | 404, same as unknown ID | | | | |
| 4.2 | No violation log for 4a; `request_failed` / `assessment_not_found` | As stated | | | | |
| 4.3 | Planted foreign key: 500 and one `tenant_isolation_violation` | One ERROR line | | | | |
| 4.4 | Tenant isolation alarm and email | `ALARM`, email received | | | | |
| 5.1 | Past retention: status and both reports | 410 `result_expired` | | | | |
| 5.2 | Past TTL | 404 `not_found` | | | | |
| 6.1 | Cleanup complete, edited items restored or noted | All ticked | | | | |
