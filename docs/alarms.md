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
| `-api-throttled` | A 429 appeared in the API access log (metric filter on `status`). API Gateway has no throttle metric, so this is how throttling is seen. |
| `-dlq-depth` | A message is in the assessment dead-letter queue: an assessment failed repeatedly and needs a person. |
| `-<function>-errors`, `-<function>-throttles` | Lambda errors or throttles for `upload-url`, `assessment-start`, `assessment-get`, `assessment-worker`. |
| `-tenant-isolation-violation` | A function logged `tenant_isolation_violation` (cross-tenant access refused). Treat as a security incident: find the `correlation_id` in the function logs. |

## Email subscription

The subscription exists only when `alarm_email` is non-empty. The address is personal data and must never be committed. The deploy workflow supplies it from the GitHub Actions secret `ALARM_EMAIL` as the sensitive variable `TF_VAR_alarm_email`, so plan and apply output show `(sensitive value)`. Pull request plans get no secret and show the subscription as removed; only the deploy applies. A person confirms the subscription from the email SNS sends. SNS deletes an unconfirmed email subscription after about three days; the next deploy creates it again and sends a new confirmation email.

SNS then sends a "AWS Notification - Subscription Confirmation" email. A person must open it and click Confirm subscription. Until then the subscription is pending and nothing is delivered. Check with the SNS console (subscription status `Confirmed`) or the output `email_subscription_pending`, which only says Terraform created it. Removing the variable removes the subscription at the next apply.

## A silent alarm is not evidence of health

Every alarm sets `treat_missing_data = notBreaching`, so an idle dev environment stays quiet. The same setting means a missing metric looks healthy. No notification can mean: nothing is wrong, the email is unconfirmed, the filter pattern no longer matches the log format, a function was renamed, the alarm history shows a KMS or publish failure (the alarm changed state but SNS could not deliver), or the API module is not deployed (those alarms do not exist). After changing log fields or function names, trigger a test event and see the alarm change state.

## Unverified: the KMS source condition

The `aws:SourceAccount` condition on the key policy statement for `cloudwatch.amazonaws.com` is unverified. Prove it in T2-8 by forcing one alarm to ALARM (`aws cloudwatch set-alarm-state`) and checking the email arrives and the alarm history has no KMS or publish error. If it fails, drop that condition from the key policy. Never widen the principal.

## Notes

- `-api-waf-rate-limit` alarms on `AWS/WAFV2` `BlockedRequests` for the per-IP rate rule (`${prefix}-api-rate-limit`). The WAF blocks with 403, so the 429 alarm does not see it.

- Metric filters need `logs:PutMetricFilter`, `DeleteMetricFilter` and `DescribeMetricFilters` on the dev log groups. Set `enable_log_metric_filters = false` in the module call to drop the tenant isolation and throttle alarms if the apply role lacks them.
- API 5XX alarms use the API name `<prefix>-api` and the dead-letter queue name `<prefix>-assessments-dlq`, which the api module builds from the same prefix.
