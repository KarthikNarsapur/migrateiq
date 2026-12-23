# The two functions that sign in to connected customer accounts, and their
# queues (docs/aws-connect-design.md). Both run the same code with the same
# role: one tests a connection in a few seconds, the other reads an account in
# up to 12 minutes. A queue each, so a test never waits behind a reading.
#
# The role is not made here. infra/bootstrap owns it (account_reader_role.tf),
# because customers name it in the trust policy of their own role, and because
# the pipeline must not be able to change what it may do. The names below are
# the ones in that policy.

locals {
  account_functions = {
    account_reader = {
      # The collector stops at 12 minutes and needs some time to finish. The
      # session in the customer's account ends after 15.
      timeout     = 840
      memory_size = 1769
      queue_arn   = aws_sqs_queue.account["reads"].arn
    }
    connection_test = {
      timeout     = 60
      memory_size = 1769
      queue_arn   = aws_sqs_queue.account["tests"].arn
    }
  }

  account_function_names = {
    for key in keys(local.account_functions) : key => "${var.name_prefix}-${replace(key, "_", "-")}"
  }

  # Longer than the function may run. For readings also longer than the 15
  # minutes after which services/account_reading.py takes a second delivery as
  # proof that the first one was cut off.
  account_queues = {
    reads = { name = "account-reads", visibility_timeout_seconds = 960 }
    tests = { name = "connection-tests", visibility_timeout_seconds = 360 }
  }
}

resource "aws_cloudwatch_log_group" "account" {
  #checkov:skip=CKV_AWS_158: The apply role has no logs:AssociateKmsKey; var.logs_kms_key_arn turns this on once bootstrap allows it.
  for_each = local.account_functions

  name              = "/aws/lambda/${local.account_function_names[each.key]}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn == "" ? null : var.logs_kms_key_arn
}

resource "aws_lambda_function" "account" {
  #checkov:skip=CKV_AWS_117: The functions call only AWS APIs over the public endpoints; a VPC adds NAT cost and no isolation the IAM policies do not already give.
  #checkov:skip=CKV_AWS_116: Failures go to the dead-letter queue of the queue that feeds the function.
  #checkov:skip=CKV_AWS_173: Environment variables hold configuration only (no secrets), so the default service key is enough.
  #checkov:skip=CKV_AWS_272: Code signing needs a signing profile and lambda:*CodeSigningConfig permissions that the apply role does not have.
  #checkov:skip=CKV_AWS_115: The queue mapping's maximum concurrency bounds these functions.
  for_each = local.account_functions

  function_name = local.account_function_names[each.key]
  description   = "MigrateIQ ${each.key}"
  role          = var.account_reader_role_arn
  handler       = "migrateiq.handlers.account_reader.handler"
  runtime       = "python3.12"
  architectures = ["arm64"]
  memory_size   = each.value.memory_size
  timeout       = each.value.timeout

  s3_bucket         = var.lambda_artifact_bucket
  s3_key            = var.lambda_artifact_key
  s3_object_version = var.lambda_artifact_version

  # Configuration only, never secrets. No queue URL: these functions send nothing.
  # nosemgrep: terraform.aws.security.aws-lambda-environment-unencrypted.aws-lambda-environment-unencrypted
  environment {
    variables = merge(local.base_environment, { RETENTION_DAYS = tostring(var.retention_days) })
  }

  tracing_config {
    mode = "Active"
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.account[each.key].name
  }
}

resource "aws_sqs_queue" "account" {
  for_each = local.account_queues

  name                              = "${var.name_prefix}-${each.value.name}"
  kms_master_key_id                 = aws_kms_key.queue.arn
  kms_data_key_reuse_period_seconds = 300
  message_retention_seconds         = var.queue_message_retention_seconds
  visibility_timeout_seconds        = each.value.visibility_timeout_seconds

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = var.queue_max_receive_count
  })

  depends_on = [aws_kms_alias.queue, aws_sqs_queue_redrive_allow_policy.dlq]
}

data "aws_iam_policy_document" "account_queue_tls" {
  for_each = aws_sqs_queue.account

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [each.value.arn]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_sqs_queue_policy" "account" {
  for_each = aws_sqs_queue.account

  queue_url = each.value.url
  policy    = data.aws_iam_policy_document.account_queue_tls[each.key].json
}

resource "aws_lambda_event_source_mapping" "account" {
  for_each = var.enable_worker_event_source_mapping ? local.account_functions : {}

  event_source_arn = each.value.queue_arn
  function_name    = aws_lambda_function.account[each.key].arn

  # One message at a time: a reading can use the whole time of the function.
  batch_size                         = 1
  maximum_batching_window_in_seconds = 0
  function_response_types            = ["ReportBatchItemFailures"]

  # The lowest that AWS allows, and the approved limit for readings.
  scaling_config {
    maximum_concurrency = 2
  }
}
