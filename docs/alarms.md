# Alarms (T2-6)

Module: `infra/modules/alarms`, wired in `infra/envs/dev`. Everything is named `migrateiq-dev-*`.

## What it creates

- A KMS key (rotation on, alias `alias/migrateiq-dev-alarms`) and the SNS topic `migrateiq-dev-alarms` encrypted with it. The key policy lets only `cloudwatch.amazonaws.com` use it, only with `aws:SourceAccount` set to this account. No wildcard principal, no `kms:*`.
- A topic policy: publish for CloudWatch alarms named `migrateiq-dev-*` in this account, and a deny for non-TLS requests.
- The scan module's `alarm_topic_arn` is set to this topic, so the scan alarms notify it.
- Alarms (only the API related ones exist while the API module is not created, because `lambda_artifact_bucket` is empty):

| Alarm | Meaning |
|---|---|
| `-api-5xx` | API Gateway returned a 5XX. Look at the function logs. |
| `-api-throttled` | API Gateway answered 429 (metric filter on `status` and `errorType` in the access log). The backend's own 429, `limit_reached`, is not counted. API Gateway has no throttle metric, so this is how throttling is seen. |
| `-api-requests` | The API received 20,000 or more requests in one hour, about 0.15 USD. One address can send 12,000 (the WAF rate). Look at `sourceIp` in the access log. |
| `-sign-ups` | 10 or more accounts were created in one hour (Cognito `SignUpSuccesses`). The default sender sends about 50 emails a day, so a flood of sign-ups also stops password resets. To stop it, set `enable_self_signup = false` and deploy. |
| `-sign-in-failures` | 30 or more sign-ins failed in one hour (Cognito `SignInSuccesses`, tries less successes). |
| `-sign-in-risk` | Cognito's threat protection rated 5 or more sign-ins in one hour as risky (`Risk`, operation `SignIn`). |
| `-scan-many` (scan module) | 60 or more uploads were scanned in one hour, over all tenants. An upload form can be sent many times in its 5 minutes, and each copy is scanned at our cost. Find the tenant in the keys of the S3 access log (`incoming/<tenant>/`). |
| `-dlq-depth` | A message is in the dead-letter queue: an assessment, a connection test or the reading of an account failed repeatedly and needs a person. |
| `-<function>-errors`, `-<function>-throttles` | Lambda errors or throttles for `upload-url`, `assessment-start`, `assessment-get`, `assessment-list`, `assessment-delete`, `report-url`, `connections`, `assessment-worker`, `account-reader`, `connection-test`. |
| `-tenant-isolation-violation` | A function logged `tenant_isolation_violation` (cross-tenant access refused). Treat as a security incident: find the `correlation_id` in the function logs. |
| `-object-version-unavailable` | The worker logged `object_version_unavailable`: a clean scan tag did not name a real object version, so the file was refused. Any occurrence (Sum >= 1 in 5 minutes). The upload bucket is versioned, so check versioning and the GuardDuty tagging. |
| `-assessment-rejected` | `assessment_rejected` was logged 5 or more times in one hour, summed over all functions and tenants. One rejection is a control working (an infected file, a wrong type or size), so it does not page; five in an hour means repeated malware uploads (probing) or a broken upload path. Group the log lines by `reason` (`scan_not_clean`, `object_metadata`, `object_size`). The hour is a fixed window, so a burst split across two hours (for example 4 and 4) does not alarm; accepted for dev. |
| `-connection-refused` | `connection_refused` was logged 5 or more times in one hour, over all tenants: a customer's role refused our sign-in or let us in without the external ID. A customer who is setting up the role causes a few. More can be somebody who tries account IDs, or a change on our side (the reader role, its boundary) that breaks every connection. Group the log lines by `tenant_id` and `reason`. |
| `-price-snapshot-expiring` | `price_snapshot_expiring` was logged in the last day: a committed price snapshot is refused within 7 days (`EXPIRY_WARNING_DAYS`); the line carries `region`, `days_left`, `generated_at` and `price_list_version`. Rebuild them all with `scripts/build_price_snapshot.py` and `scripts/build_service_prices.py`, commit and deploy. A one-day period, so it changes state about once a day. It has no OK notification, so it does not email again each midnight; it stops by itself once a fresh snapshot is deployed. |
| `-price-snapshot-refused` | `price_snapshot_refused` was logged (Sum >= 1 in 5 minutes): the snapshot of the Region in `region` is stale or failed its checks, or no snapshot is packaged at all (no `region`). Starts answer 503 and queued work is redelivered; if the snapshot is not refreshed before the queue's maximum receives, messages move to the dead-letter queue and the DLQ alarm fires too. For an AWS account assessment, only its savings and move are left out. Rebuild with both scripts and deploy. |

All log based alarms use one metric per event in the `MigrateIQ/dev` namespace, fed by a metric filter on every function log group (`{ $.message = "<event>" }`). The event names are constants in the backend (`VIOLATION_EVENT`, `VERSION_UNAVAILABLE_EVENT`, `REJECTED_EVENT`, `EXPIRING_EVENT`, `REFUSED_EVENT` in `pricing_source.py` and in `account_reading.py`), and `backend/tests/test_infra_alarms_static.py` fails if a filter pattern and its constant diverge.

### The price snapshot alarms are log based

`price_snapshot_expiring` and `price_snapshot_refused` are logged by `get_pricing_provider`, which runs only when an assessment is started or processed, and only for the Region it is priced for: the line names it in `region`. `get_service_prices` logs the same two events for the files of AWS account assessments, `core/service_prices/`. All Regions are built together, so one line means that all of them are due. With no assessments, no line is logged and neither alarm fires, however old the snapshot is. The source of truth is `generated_at` inside the files in `backend/src/migrateiq/core/price_snapshots/`: each is refused 35 days after that (`MAX_SNAPSHOT_AGE`), and the warning starts 7 days before. Put the refresh in the calendar from that date; the alarm is a backstop, not the schedule.

### Sign-up and sign-in: to check after the deploy

The names of the Cognito metrics and their dimensions come from AWS's documentation, read through a search and
partly from memory. Not seen on our pool: that the managed login pages are counted, and whether the step with the
authenticator app counts as a try of its own. After the deploy, enter a wrong password once and look in CloudWatch,
Metrics, `AWS/Cognito` for `SignUpSuccesses`, `SignInSuccesses` and `Risk` with the dimensions in
`infra/modules/alarms/main.tf`. If one is missing, its alarm can never fire. If ordinary sign-ins count as failures,
raise the threshold.

## Cost

No alarm reads the bill itself. AWS keeps its billing metric only in us-east-1, and the pipeline may make alarms only
in our Region and has no permission for AWS Budgets. So the owner makes a budget by hand, once. Budgets that only
send emails are free, as far as we know. Signed in as an administrator, in the AWS console:

1. Open **Billing and Cost Management**, then **Budgets**, then **Create budget**.
2. Choose **Customize (advanced)**, then **Cost budget**. Period **Monthly**, **Recurring budget**, **Fixed**, 15 USD.
3. Add three alerts to your email address: **Actual** at 50%, **Actual** at 100%, and **Forecasted** at 100%.
4. Attach no action, then create it.
5. Optional, for a sudden rise: **Cost Anomaly Detection** in the same menu, a monitor for AWS services with a daily
   email from 1 USD.

The bill is hours behind (up to about a day). `-api-requests` and `-scan-many` are the early warning. None of these
stops anything. To stop an attack, set `enable_self_signup = false`, or disable the account in Cognito and wait for its
ID token to end.

These five alarms cost about 0.60 USD a month (0.10 for each metric; `-sign-in-failures` reads two).

## Email subscription

The subscription exists only when `alarm_email` is non-empty. The address is personal data and must never be committed. The deploy workflow supplies it from the GitHub Actions secret `ALARM_EMAIL` as the sensitive variable `TF_VAR_alarm_email`, so plan and apply output show `(sensitive value)`. Pull request plans get no secret and show the subscription as removed; only the deploy applies. A person confirms the subscription from the email SNS sends. SNS deletes an unconfirmed email subscription after about three days; the next deploy creates it again and sends a new confirmation email.

SNS then sends a "AWS Notification - Subscription Confirmation" email. A person must open it and click Confirm subscription. Until then the subscription is pending and nothing is delivered. Check with the SNS console (subscription status `Confirmed`) or the output `email_subscription_pending`, which only says Terraform created it. Removing the variable removes the subscription at the next apply.

## A silent alarm is not evidence of health

Every alarm sets `treat_missing_data = notBreaching`, so an idle dev environment stays quiet. The same setting means a missing metric looks healthy. No notification can mean: nothing is wrong, the email is unconfirmed, the filter pattern no longer matches the log format, a function was renamed, the alarm history shows a KMS or publish failure (the alarm changed state but SNS could not deliver), or the API module is not deployed (those alarms do not exist). After changing log fields or function names, trigger a test event and see the alarm change state.

## Unverified: the KMS source condition

The `aws:SourceAccount` condition on the key policy statement for `cloudwatch.amazonaws.com` is unverified. Prove it in T2-8 by forcing one alarm to ALARM (`aws cloudwatch set-alarm-state`) and checking the email arrives and the alarm history has no KMS or publish error. If it fails, drop that condition from the key policy. Never widen the principal.

## Notes

- `-api-waf-rate-limit` alarms on `AWS/WAFV2` `BlockedRequests` for the per-IP rate rule (`${prefix}-api-rate-limit`). The WAF blocks with 403, so the 429 alarm does not see it.

- Metric filters need `logs:PutMetricFilter`, `DeleteMetricFilter` and `DescribeMetricFilters` on the dev log groups. Set `enable_log_metric_filters = false` in the module call to drop every log based alarm (tenant isolation, object version, rejections, price snapshot, throttling) if the apply role lacks them. The apply role has them (`ManageDevLogGroups`, `DescribeDevMetricFilters` and `ManageDevAlarms` in `infra/bootstrap/apply_modules.tf`, scoped to `/aws/lambda/migrateiq-dev-*` log groups and `migrateiq-dev-*` alarms).
- No KMS key is added for these alarms: they publish to the existing topic and its key.
- API 5XX alarms use the API name `<prefix>-api` and the dead-letter queue name `<prefix>-assessments-dlq`, which the api module builds from the same prefix.
