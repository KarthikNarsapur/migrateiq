# API module (`infra/modules/api`)

REST API (Cognito ID-token authorizer, WAF, throttling), six Lambda functions with one boundary-bound role each,
and the SQS work queue with its dead-letter queue and worker. Wired into `infra/envs/dev` behind
`lambda_artifact_bucket` (empty until the packaging workflow, T2-4, publishes a package).

## Known gaps

Each is off or reduced by default so the pipeline apply does not fail. Close them in a bootstrap change first.

| Gap | Effect now | Needs |
|-----|-----------|-------|
| Environment variables use the AWS-managed key, not a customer managed key | Variables hold configuration only (no secrets; a test enforces it). FTR finding to track. | Boundary and apply-role changes: `kms:Decrypt` for the function role, `kms:CreateGrant` for the applier |
| Usage plan off (`create_usage_plan`) | Stage throttling and the WAF rate rule limit load; no per-tenant quota | `apigateway` on `/usageplans` and `/apikeys`; per-tenant keys (plan section 7) |
| WAF logging off | WAF metrics and API access logs only | `wafv2:PutLoggingConfiguration`, log delivery policy |
| Log groups use the CloudWatch service key (`logs_kms_key_arn` empty) | Not encrypted with a customer managed key | `logs:AssociateKmsKey`, key policy for CloudWatch Logs |
| No reserved concurrency (`reserved_concurrency` empty) | Load bounded by throttling and the worker mapping's maximum concurrency | `lambda:PutFunctionConcurrency` and related |
| Worker event source mapping off (`enable_worker_event_source_mapping`) | The queue is not consumed | `lambda:CreateEventSourceMapping` and related |
| `s3:DeleteObject` not in the permissions boundary | `DELETE /assessments/{id}` (`assessment_delete`) is deployed, but every object delete is denied: it answers a generic 500 and keeps the item, so a later call can finish | A boundary statement allowing `s3:DeleteObject` on `incoming/*` of the dev uploads bucket and `results/*` of the dev reports bucket (`infra/bootstrap/boundary.tf`, separate bootstrap change); then remove `KNOWN_BOUNDARY_GAPS` in `backend/tests/test_infra_api_static.py` |
| `sourceIp` in API access logs | Personal data; kept for the log retention (365 days) | Drop the field if not wanted |

X-Ray is no longer on this list: Lambda active tracing is on, every role allows `xray:PutTraceSegments` and `xray:PutTelemetryRecords`, and the permissions boundary allows them as well (`TracingRequiresWildcardResource` in `infra/bootstrap/boundary.tf`), so traces are recorded.
