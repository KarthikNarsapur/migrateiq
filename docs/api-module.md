# API module (`infra/modules/api`)

REST API (Cognito ID-token authorizer, WAF, throttling), eight Lambda functions with one boundary-bound role each,
the SQS work queue with its dead-letter queue and worker, and the two functions that sign in to connected customer
accounts with their queues (`reader.tf`; they share one role that `infra/bootstrap` makes, see `docs/aws-connect-design.md`). Wired into `infra/envs/dev` behind
`lambda_artifact_bucket` (empty until the packaging workflow, T2-4, publishes a package).

## Known gaps

Each is off or reduced by default so the pipeline apply does not fail. The deploy permissions
(`infra/bootstrap/apply_deploy.tf`, T2-4) now let the apply role switch most of them on; the
"Needs" column says what is still missing.

| Gap | Effect now | Needs |
|-----|-----------|-------|
| Environment variables use the AWS-managed key, not a customer managed key | Variables hold configuration only (no secrets; a test enforces it). FTR finding to track. | Boundary and apply-role changes: `kms:Decrypt` for the function role, `kms:CreateGrant` for the applier |
| Usage plan off (`create_usage_plan`) | Stage throttling and the WAF rate rule limit load; no per-tenant quota | The apply role may manage usage plans (`ManageUsagePlansInDevAccount`: `/usageplans` and `/usageplans/*`, accepted risk G-IAM-3), so the plan itself can be created. Per-tenant keys still need `apigateway` on `/apikeys`, which is not granted, and API keys on the methods (plan section 7) |
| WAF logging off | WAF metrics and API access logs only | The apply role may manage the logging configuration of dev web ACLs (`ManageDevWebAclLogging`). Still missing: a log destination (an `aws-waf-logs-*` log group is outside the dev log group ARNs) and, for CloudWatch Logs, the account-wide `logs:CreateLogDelivery` and `logs:PutResourcePolicy`, deliberately not granted (see `waf.tf`) |
| Log groups use the CloudWatch service key (`logs_kms_key_arn` empty) | Not encrypted with a customer managed key | The apply role may associate a key with dev log groups (`EncryptDevLogGroups`: `logs:AssociateKmsKey`, `logs:DisassociateKmsKey`). Still missing: a customer managed key whose key policy allows the CloudWatch Logs service |
| No reserved concurrency (`reserved_concurrency` empty) | Load bounded by throttling and the worker mapping's maximum concurrency | The apply role may set it (`ManageDevFunctionConcurrency`: `lambda:PutFunctionConcurrency`, `DeleteFunctionConcurrency`, `GetFunctionConcurrency` on dev functions). Still missing: values passed from `infra/envs/dev` |
| `sourceIp` in API access logs | Personal data; kept for the log retention (365 days) | Drop the field if not wanted |

The worker event source mapping is no longer on this list: the apply role may create and manage it
(`CreateDevEventSourceMapping` and `ManageTaggedEventSourceMappings` in
`infra/bootstrap/apply_deploy.tf`), and `infra/envs/dev` turns it on
(`enable_worker_event_source_mapping`, default `true` there). The module's own default stays `false`.

X-Ray is no longer on this list: Lambda active tracing is on, every role allows `xray:PutTraceSegments` and `xray:PutTelemetryRecords`, and the permissions boundary allows them as well (`TracingRequiresWildcardResource` in `infra/bootstrap/boundary.tf`), so traces are recorded.
