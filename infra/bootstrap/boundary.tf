# Permissions boundary attached to every IAM role that the GitHub apply role
# creates. It is a ceiling, not a grant: a role created by the pipeline can
# never exceed these permissions, whatever policies are attached to it.
#
# The boundary starts small. Widen it one module at a time, in the same
# change that adds the module, and keep every resource scoped to the project
# prefix unless the AWS API requires "*".

locals {
  boundary_name = "${var.project_prefix}-permissions-boundary"
  arn_base      = "arn:${local.partition}"
  region        = var.aws_region
}

data "aws_iam_policy_document" "boundary" {
  statement {
    sid    = "WriteOwnLogs"
    effect = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = [
      "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:/aws/lambda/${var.project_prefix}-*:*",
      "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:${var.project_prefix}-*:*",
    ]
  }

  statement {
    sid    = "TenantTableAccess"
    effect = "Allow"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:BatchGetItem",
      "dynamodb:BatchWriteItem",
    ]
    resources = [
      "${local.arn_base}:dynamodb:${local.region}:${local.account_id}:table/${var.project_prefix}-*",
      "${local.arn_base}:dynamodb:${local.region}:${local.account_id}:table/${var.project_prefix}-*/index/*",
    ]
  }

  statement {
    sid    = "ProjectBucketObjects"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:GetObjectTagging",
    ]
    resources = ["${local.arn_base}:s3:::${var.project_prefix}-*/*"]
  }

  statement {
    sid    = "UseProjectKeys"
    effect = "Allow"
    actions = [
      "kms:Decrypt",
      "kms:GenerateDataKey",
      "kms:DescribeKey",
    ]
    resources = ["${local.arn_base}:kms:${local.region}:${local.account_id}:key/*"] # Key IDs are not predictable; the alias condition below limits use to project keys.
    condition {
      test     = "ForAnyValue:StringLike"
      variable = "kms:ResourceAliases"
      values   = ["alias/${var.project_prefix}-*"]
    }
  }

  statement {
    sid    = "RunProjectWorkflows"
    effect = "Allow"
    actions = [
      "states:StartExecution",
      "states:DescribeExecution",
    ]
    resources = [
      "${local.arn_base}:states:${local.region}:${local.account_id}:stateMachine:${var.project_prefix}-*",
      "${local.arn_base}:states:${local.region}:${local.account_id}:execution:${var.project_prefix}-*:*",
    ]
  }

  statement {
    sid       = "InvokeProjectFunctions"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = ["${local.arn_base}:lambda:${local.region}:${local.account_id}:function:${var.project_prefix}-*"]
  }

  statement {
    sid    = "ReadProjectConfig"
    effect = "Allow"
    actions = [
      "ssm:GetParameter",
      "ssm:GetParameters",
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.arn_base}:ssm:${local.region}:${local.account_id}:parameter/${var.project_prefix}/*",
      "${local.arn_base}:secretsmanager:${local.region}:${local.account_id}:secret:${var.project_prefix}/*",
    ]
  }

  statement {
    sid       = "TracingRequiresWildcardResource"
    effect    = "Allow"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"] # The X-Ray API does not support resource-level permissions.
  }

  # Roles under this boundary can never touch the Terraform state or access
  # log buckets, or use the state key, whatever else is allowed above.
  statement {
    sid     = "DenyStateAndLogBuckets"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.state.arn,
      "${aws_s3_bucket.state.arn}/*",
      aws_s3_bucket.logs.arn,
      "${aws_s3_bucket.logs.arn}/*",
    ]
  }

  statement {
    sid       = "DenyStateKeyUse"
    effect    = "Deny"
    actions   = ["kms:*"]
    resources = ["*"]
    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "kms:ResourceAliases"
      values   = [aws_kms_alias.state.name]
    }
  }

  # Belt and braces: even if a broader policy is attached later, a role under
  # this boundary can never manage IAM, the organisation or the account.
  statement {
    sid       = "DenyPrivilegeManagement"
    effect    = "Deny"
    actions   = ["iam:*", "organizations:*", "account:*"]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "boundary" {
  name        = local.boundary_name
  description = "Permissions boundary for roles created by the ${var.project_prefix} deployment pipeline."
  policy      = data.aws_iam_policy_document.boundary.json

  lifecycle {
    prevent_destroy = true
  }
}
