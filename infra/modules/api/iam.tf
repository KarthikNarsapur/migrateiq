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
# DynamoDB: the LeadingKeys condition keeps every call inside the TENANT# key
# prefix (rule 2). It does not isolate tenants: every tenant's partition key
# starts with TENANT#, so this is pk-prefix discipline only. Tenant isolation is
# the repository's job (common/tenancy.py). ForAllValues is also vacuous if a
# request carries no leading key at all, so it is a guard rail, not a boundary.
# KMS: DynamoDB and S3 use the keys on the caller's behalf, so the key actions
# are limited with kms:ViaService to those services in this region.
# Functions that only read items (assessment_get, assessment_list, report_url)
# get kms:Decrypt and kms:DescribeKey on the table key; GenerateDataKey is for
# writers.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "upload_url" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["upload_url"].arn}:*"]
  }

  # GetItem reads the last slot of the daily upload limit (services/limits.py).
  statement {
    sid       = "CreateAssessmentItems"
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

data "aws_iam_policy_document" "assessment_get" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_get"].arn}:*"]
  }

  statement {
    sid       = "ReadAssessmentItem"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem"]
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
    actions   = ["kms:Decrypt", "kms:DescribeKey"]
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

# assessment_list queries the tenant's assessment items and nothing else: no
# single-item read, no write, no index, no S3 and no queue.
data "aws_iam_policy_document" "assessment_list" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_list"].arn}:*"]
  }

  statement {
    sid       = "QueryAssessmentItems"
    effect    = "Allow"
    actions   = ["dynamodb:Query"]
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
    actions   = ["kms:Decrypt", "kms:DescribeKey"]
    resources = [var.table_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }
}

# report_url signs a pre-signed GET for one report object the worker wrote. A
# pre-signed URL is authorised as the signer, so this role needs s3:GetObject
# on results/* (also what HeadObject checks) and kms:Decrypt through S3 for the
# download itself. It reads one item and never writes anything.
data "aws_iam_policy_document" "report_url" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["report_url"].arn}:*"]
  }

  statement {
    sid       = "ReadAssessmentItem"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem"]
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
    actions   = ["kms:Decrypt", "kms:DescribeKey"]
    resources = [var.table_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "SignReportDownloads"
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

# assessment_start validates the request, checks the scan tag and queues the
# work; the worker does the parse. So it reads the tag only (no object read, no
# result write, no data key) and never creates items.
data "aws_iam_policy_document" "assessment_start" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_start"].arn}:*"]
  }

  statement {
    sid       = "ReadAndTransitionAssessmentItems"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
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

  # The scan tag only, on incoming/ of the uploads bucket. Reading tags is not
  # an S3 data read, so no data key is needed.
  statement {
    sid       = "ReadScanTag"
    effect    = "Allow"
    actions   = ["s3:GetObjectTagging"]
    resources = [local.upload_incoming_objects_arn]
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

# assessment_delete reads one item, deletes the objects the item names and then
# the item itself (conditional on its status). It never reads object content,
# never lists a bucket and never writes. DeleteObject on a versioned bucket
# without a version adds a delete marker and needs no KMS key; the conditional
# DeleteItem reads the encrypted item, so the table key is used to decrypt only.
#
# The boundary allows s3:DeleteObject on the same two prefixes
# (infra/bootstrap/boundary.tf, DeleteAssessmentObjects).
data "aws_iam_policy_document" "assessment_delete" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_delete"].arn}:*"]
  }

  statement {
    sid       = "ReadAndDeleteAssessmentItem"
    effect    = "Allow"
    actions   = ["dynamodb:DeleteItem", "dynamodb:GetItem"]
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
    actions   = ["kms:Decrypt", "kms:DescribeKey"]
    resources = [var.table_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }

  # Only the two prefixes the application writes. Which tenant's keys are
  # deleted is decided by the service (keys from the item, checked against the
  # tenant and assessment prefix), not by IAM.
  statement {
    sid       = "DeleteAssessmentObjects"
    effect    = "Allow"
    actions   = ["s3:DeleteObject"]
    resources = [local.upload_incoming_objects_arn, local.reports_results_objects_arn]
  }
}

# connections works on the caller's connection records only. It has no way to
# sign in to a customer's account: that is the reader's role alone.
data "aws_iam_policy_document" "connections" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["connections"].arn}:*"]
  }

  statement {
    sid    = "ManageConnectionItems"
    effect = "Allow"
    actions = [
      "dynamodb:DeleteItem",
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:Query",
      "dynamodb:UpdateItem",
    ]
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

  # A test or a reading goes to its own queue. The work queue gets the message
  # that ends an assessment that waits too long.
  statement {
    sid       = "QueueTestsReadingsAndExpiryChecks"
    effect    = "Allow"
    actions   = ["sqs:SendMessage"]
    resources = concat([aws_sqs_queue.work.arn], values(aws_sqs_queue.account)[*].arn)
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
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # X-Ray write APIs do not support resource-level permissions, so "*" is the
  # only possible resource. Write only: no read or sampling-rule actions.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function["assessment_worker"].arn}:*"]
  }

  statement {
    sid       = "ReadAndTransitionAssessmentItems"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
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

  # The worker deletes the file of an ended AWS account assessment. On the
  # versioned bucket this adds a delete marker; the lifecycle removes the bytes.
  # The boundary allows no s3:DeleteObjectVersion.
  statement {
    sid       = "DeleteFinishedUploads"
    effect    = "Allow"
    actions   = ["s3:DeleteObject"]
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

  # Expiry re-sends a message, so the worker sends as well as consumes.
  statement {
    sid       = "ResendMessages"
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

locals {
  function_policies = {
    upload_url        = data.aws_iam_policy_document.upload_url.json
    assessment_start  = data.aws_iam_policy_document.assessment_start.json
    assessment_get    = data.aws_iam_policy_document.assessment_get.json
    assessment_list   = data.aws_iam_policy_document.assessment_list.json
    assessment_worker = data.aws_iam_policy_document.assessment_worker.json
    report_url        = data.aws_iam_policy_document.report_url.json
    assessment_delete = data.aws_iam_policy_document.assessment_delete.json
    connections       = data.aws_iam_policy_document.connections.json
  }
}

resource "aws_iam_role_policy" "function" {
  for_each = local.functions

  name   = "${local.function_names[each.key]}-policy"
  role   = aws_iam_role.function[each.key].id
  policy = local.function_policies[each.key]
}
