# The functions that have a role of their own (reader.tf has the other two).
# Code comes from S3 (the packaging workflow, T2-4, builds the zip and uploads
# it); environment variables carry configuration only.
#
# Not set, and why:
# - Tracing: Lambda active tracing is on and each role has the two X-Ray write
#   actions (iam.tf); the permissions boundary allows them too
#   (TracingRequiresWildcardResource), so traces are recorded.
# - Reserved concurrency: only when var.reserved_concurrency names the function,
#   because the apply role has no lambda:PutFunctionConcurrency yet.
# - Dead-letter config, VPC, code signing, environment-variable CMK: not needed
#   for the MVP; see the Checkov skips.

locals {
  # Configuration every function reads (backend/src/migrateiq/common/settings.py).
  base_environment = {
    TABLE_NAME       = var.table_name
    UPLOAD_BUCKET    = var.upload_bucket_name
    REPORTS_BUCKET   = var.reports_bucket_name
    DATA_KMS_KEY_ARN = var.data_kms_key_arn
    ALLOWED_ORIGIN   = local.effective_origin
  }

  # Only the functions that produce or consume queue messages. The names are
  # the ones backend/src/migrateiq/common/settings.py reads; a test compares
  # the two. QUEUE_MAX_RECEIVES must equal the redrive maxReceiveCount.
  queue_environment = {
    QUEUE_URL               = aws_sqs_queue.work.url
    RETENTION_DAYS          = tostring(var.retention_days)
    PENDING_MAX_AGE_MINUTES = tostring(var.pending_max_age_minutes)
    QUEUE_MAX_RECEIVES      = tostring(var.queue_max_receive_count)
  }

  # Only for the function that asks for tests and readings.
  account_queue_environment = {
    READS_QUEUE_URL = aws_sqs_queue.account["reads"].url
    TESTS_QUEUE_URL = aws_sqs_queue.account["tests"].url
  }
}

resource "aws_lambda_function" "function" {
  #checkov:skip=CKV_AWS_117: The functions call only AWS APIs over the public endpoints; a VPC adds NAT cost and no isolation the IAM policies do not already give.
  #checkov:skip=CKV_AWS_116: API-facing functions are invoked synchronously, so a dead-letter queue does not apply; the worker's failures go to the queue's own DLQ.
  #checkov:skip=CKV_AWS_173: Environment variables hold configuration only (no secrets), so the default service key is enough.
  #checkov:skip=CKV_AWS_272: Code signing needs a signing profile and lambda:*CodeSigningConfig permissions that the apply role does not have.
  #checkov:skip=CKV_AWS_115: Reserved concurrency is optional here (var.reserved_concurrency) until the apply role may set it.
  for_each = local.functions

  function_name = local.function_names[each.key]
  description   = "MigrateIQ ${each.key}"
  role          = aws_iam_role.function[each.key].arn
  handler       = each.value.handler
  runtime       = "python3.12"
  architectures = ["arm64"]
  memory_size   = each.value.memory_size
  timeout       = each.value.timeout

  s3_bucket         = var.lambda_artifact_bucket
  s3_key            = var.lambda_artifact_key
  s3_object_version = var.lambda_artifact_version

  reserved_concurrent_executions = lookup(var.reserved_concurrency, each.key, null)

  # Environment variables hold configuration only, never secrets (CLAUDE.md
  # rule 4; test_function_environment_holds_configuration_only enforces it), so
  # the default AWS-managed key is enough. A customer managed key for them is a
  # tracked FTR gap (docs/api-module.md): it needs boundary and apply-role
  # changes (kms:Decrypt for the function role, kms:CreateGrant for the applier).
  # nosemgrep: terraform.aws.security.aws-lambda-environment-unencrypted.aws-lambda-environment-unencrypted
  environment {
    variables = merge(
      local.base_environment,
      { for name, value in local.queue_environment : name => value if each.value.queue },
      { for name, value in local.account_queue_environment : name => value if each.key == "connections" },
    )
  }

  tracing_config {
    mode = "Active"
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.function[each.key].name
  }

  depends_on = [aws_iam_role_policy.function]
}

# API Gateway may invoke the API functions, from this API only.
resource "aws_lambda_permission" "api" {
  for_each = local.api_routes

  statement_id  = "AllowApiGateway-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.function[each.value.function].function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.this.execution_arn}/*/${each.value.method}${each.value.path}"
}
