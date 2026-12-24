# Work queue for assessments, its dead-letter queue and the worker mapping.
#
# Both queues use SSE-KMS with a customer managed key (rule 8). The key and its
# alias are created here: the boundary lets roles use only keys aliased
# alias/migrateiq-*, and the apply role may create only keys that carry the
# Project and Environment tags (the provider default_tags send them).

data "aws_iam_policy_document" "queue_key" {
  #checkov:skip=CKV_AWS_356: In a KMS key policy "*" as the resource refers only to this key, and AWS requires it.
  #checkov:skip=CKV_AWS_109: The account-root statement is the standard key-administration delegation that prevents lockout; it includes no data-use actions.
  #checkov:skip=CKV_AWS_111: The account-root statement is the standard key-administration delegation that prevents lockout; it includes no data-use actions.

  statement {
    sid    = "KeyAdministration"
    effect = "Allow"
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
    actions = [
      "kms:CancelKeyDeletion",
      "kms:CreateAlias",
      "kms:DeleteAlias",
      "kms:DescribeKey",
      "kms:DisableKey",
      "kms:DisableKeyRotation",
      "kms:EnableKey",
      "kms:EnableKeyRotation",
      "kms:GetKeyPolicy",
      "kms:GetKeyRotationStatus",
      "kms:ListResourceTags",
      "kms:PutKeyPolicy",
      "kms:ScheduleKeyDeletion",
      "kms:TagResource",
      "kms:UntagResource",
      "kms:UpdateAlias",
      "kms:UpdateKeyDescription",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
  }

  # No wildcard principal. Data use is delegated to IAM, and only when SQS
  # makes the request in this region for an identity in this account: the
  # function roles' own policies (iam.tf) grant it, and so does the pipeline's
  # apply policy (UseDevKeysThroughSnsAndSqs), which SQS needs to create or
  # update a queue with this key. Whoever calls SQS still needs sqs permissions
  # on the queue itself.
  statement {
    sid    = "UseKeyThroughSqsViaIam"
    effect = "Allow"
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
    actions = [
      "kms:Decrypt",
      "kms:DescribeKey",
      "kms:GenerateDataKey",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sqs.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:CallerAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_kms_key" "queue" {
  description             = "Encrypts the ${var.name_prefix} work queue and its dead-letter queue"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.queue_key.json
}

resource "aws_kms_alias" "queue" {
  name          = "alias/${var.name_prefix}-queue"
  target_key_id = aws_kms_key.queue.key_id
}

resource "aws_sqs_queue" "dlq" {
  name                              = "${var.name_prefix}-assessments-dlq"
  kms_master_key_id                 = aws_kms_key.queue.arn
  kms_data_key_reuse_period_seconds = 300
  message_retention_seconds         = var.dlq_message_retention_seconds

  # The apply role reaches this key by its Project and Environment tags (the
  # provider default_tags). The alias matters to the function roles: the
  # boundary lets them use only keys aliased alias/migrateiq-*. It is created
  # first so the key is complete before anything uses it.
  depends_on = [aws_kms_alias.queue]
}

# Only the queues of this module may use this queue as their dead-letter queue.
resource "aws_sqs_queue_redrive_allow_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.url

  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    # The account queues by name and not by reference: SQS refuses to create a
    # queue with a redrive policy until this list names it, so they wait for it.
    sourceQueueArns = concat([aws_sqs_queue.work.arn], [
      for queue in local.account_queues : "arn:${local.partition}:sqs:${local.region}:${local.account_id}:${var.name_prefix}-${queue.name}"
    ])
  })
}

resource "aws_sqs_queue" "work" {
  name                              = "${var.name_prefix}-assessments"
  kms_master_key_id                 = aws_kms_key.queue.arn
  kms_data_key_reuse_period_seconds = 300
  message_retention_seconds         = var.queue_message_retention_seconds

  # Six times the worker timeout (AWS guidance for Lambda consumers), so a
  # message is never visible again while the worker still holds it.
  visibility_timeout_seconds = var.worker_timeout_seconds * 6

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = var.queue_max_receive_count
  })

  depends_on = [aws_kms_alias.queue]
}

# Deny every request that is not TLS (rule 8 applies the same standard).
data "aws_iam_policy_document" "queue_tls" {
  for_each = {
    work = aws_sqs_queue.work.arn
    dlq  = aws_sqs_queue.dlq.arn
  }

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [each.value]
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

resource "aws_sqs_queue_policy" "work" {
  queue_url = aws_sqs_queue.work.url
  policy    = data.aws_iam_policy_document.queue_tls["work"].json
}

resource "aws_sqs_queue_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.url
  policy    = data.aws_iam_policy_document.queue_tls["dlq"].json
}

# Off by default in the module; infra/envs/dev turns it on.
resource "aws_lambda_event_source_mapping" "worker" {
  count = var.enable_worker_event_source_mapping ? 1 : 0

  event_source_arn = aws_sqs_queue.work.arn
  function_name    = aws_lambda_function.function["assessment_worker"].arn

  # Small batches: each message is a whole workbook. The worker reports the
  # messages that failed so only those return to the queue.
  batch_size                         = var.worker_batch_size
  maximum_batching_window_in_seconds = 0
  function_response_types            = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = var.worker_max_concurrency
  }

  depends_on = [aws_iam_role_policy.function]
}
