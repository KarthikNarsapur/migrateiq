# One role per function, each with its own inline policy. Every role carries
# the permissions boundary, which is the ceiling; these policies are narrower.
#
# The boundary already allows logs, DynamoDB item actions, S3 object actions,
# SQS and KMS (alias/migrateiq-* keys only). Nothing below needs more than it
# allows. The pipeline can attach only customer managed migrateiq-dev-*
# policies, so these are inline policies (iam:PutRolePolicy).

data "aws_iam_policy_document" "assume" {
  statement {
    sid     = "LambdaAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "function" {
  for_each = local.functions

  name                 = "${local.function_names[each.key]}-role"
  description          = "Execution role of ${local.function_names[each.key]}"
  assume_role_policy   = data.aws_iam_policy_document.assume.json
  permissions_boundary = var.permissions_boundary_arn
}

# ---------------------------------------------------------------------------
# Statements shared by every function are written out in each policy rather
# than composed, so each policy can be read on its own.
#
# DynamoDB: the LeadingKeys condition keeps every call inside a TENANT# key
# prefix (rule 2). The tenant itself is enforced by the repository in code.
# KMS: DynamoDB and S3 use the keys on the caller's behalf, so the key actions
# are limited with kms:ViaService to those services in this region.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "upload_url" {
  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["upload_url"].arn}:*"]
  }

  statement {
    sid       = "CreateAndReadAssessmentItems"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    resources = [var.table_arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["TENANT#*"]
    }
  }

  statement {
    sid       = "UseTableKeyThroughDynamoDb"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"]
    resources = [var.table_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }

  # The role signs the pre-signed POST, so S3 checks these actions against it
  # when the browser uploads. Only incoming/ in the uploads bucket.
  statement {
    sid       = "SignUploadsToIncoming"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = [local.upload_incoming_objects_arn]
  }

  statement {
    sid       = "UseDataKeyThroughS3"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.data_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "assessment_get" {
  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_get"].arn}:*"]
  }

  statement {
    sid       = "ReadAssessmentItems"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [var.table_arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["TENANT#*"]
    }
  }

  statement {
    sid       = "UseTableKeyThroughDynamoDb"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"]
    resources = [var.table_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "ReadResults"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = [local.reports_results_objects_arn]
  }

  statement {
    sid       = "UseDataKeyThroughS3"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [var.data_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }
}

# TODO(T1-3): assessment_start currently parses the upload inline, so it also
# reads the upload and writes the result. Once T1-3 only validates and queues,
# drop ReadScannedUploads, WriteResults and the S3 key statement from this
# policy; it then needs only the table and the queue.
data "aws_iam_policy_document" "assessment_start" {
  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_start"].arn}:*"]
  }

  statement {
    sid       = "ReadAndTransitionAssessmentItems"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [var.table_arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["TENANT#*"]
    }
  }

  statement {
    sid       = "UseTableKeyThroughDynamoDb"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"]
    resources = [var.table_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }

  # The scan tag and the object version it belongs to (the flow in
  # docs/assessment-flow.md). Only incoming/ in the uploads bucket.
  statement {
    sid    = "ReadScannedUploads"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:GetObjectTagging",
      "s3:GetObjectVersion",
    ]
    resources = [local.upload_incoming_objects_arn]
  }

  statement {
    sid       = "WriteResults"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = [local.reports_results_objects_arn]
  }

  statement {
    sid       = "UseDataKeyThroughS3"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.data_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "QueueAssessments"
    effect    = "Allow"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.work.arn]
  }

  statement {
    sid       = "UseQueueKeyThroughSqs"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.queue.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sqs.${local.region}.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "assessment_worker" {
  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_worker"].arn}:*"]
  }

  statement {
    sid       = "ReadAndTransitionAssessmentItems"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [var.table_arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["TENANT#*"]
    }
  }

  statement {
    sid       = "UseTableKeyThroughDynamoDb"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"]
    resources = [var.table_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }

  statement {
    sid    = "ReadScannedUploads"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:GetObjectTagging",
      "s3:GetObjectVersion",
    ]
    resources = [local.upload_incoming_objects_arn]
  }

  statement {
    sid       = "WriteResults"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = [local.reports_results_objects_arn]
  }

  statement {
    sid       = "UseDataKeyThroughS3"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.data_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }

  # What the Lambda poller does for the worker's mapping.
  statement {
    sid    = "ConsumeQueue"
    effect = "Allow"
    actions = [
      "sqs:ChangeMessageVisibility",
      "sqs:DeleteMessage",
      "sqs:GetQueueAttributes",
      "sqs:ReceiveMessage",
    ]
    resources = [aws_sqs_queue.work.arn]
  }

  statement {
    sid       = "UseQueueKeyThroughSqs"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.queue.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sqs.${local.region}.amazonaws.com"]
    }
  }
}

locals {
  function_policies = {
    upload_url        = data.aws_iam_policy_document.upload_url.json
    assessment_start  = data.aws_iam_policy_document.assessment_start.json
    assessment_get    = data.aws_iam_policy_document.assessment_get.json
    assessment_worker = data.aws_iam_policy_document.assessment_worker.json
  }
}

resource "aws_iam_role_policy" "function" {
  for_each = local.functions

  name   = "${local.function_names[each.key]}-policy"
  role   = aws_iam_role.function[each.key].id
  policy = local.function_policies[each.key]
}
