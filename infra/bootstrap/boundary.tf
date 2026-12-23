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

  # results/* of the dev reports bucket (result JSON, PDF and CSV reports).
  boundary_reports_results_objects_arn = "${local.arn_base}:s3:::${var.project_prefix}-dev-reports-${local.account_id}-${local.region}/results/*"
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

  # Customer-initiated deletion of one assessment (DELETE /assessments/{id},
  # G-DATA-6). Only the two prefixes that hold assessment objects: uploads under
  # incoming/* and results and reports under results/*. No DeleteObjectVersion:
  # on the versioned buckets a delete adds a delete marker and the lifecycle
  # expires noncurrent versions after one day. The function's own role narrows
  # this further to the objects named by the caller's tenant-scoped item.
  statement {
    sid       = "DeleteAssessmentObjects"
    effect    = "Allow"
    actions   = ["s3:DeleteObject"]
    resources = [local.scan_prefix_objects_arn, local.boundary_reports_results_objects_arn]
  }

  # Lambda runtime roles read the GuardDuty scan tag and a specific object
  # version of an upload. Limited to incoming/* of the dev uploads bucket. The
  # scan role has its own, broader statement below, bound to that role only.
  # s3:GetObjectTagging on all project buckets is already in ProjectBucketObjects.
  statement {
    sid    = "ReadUploadVersionsAndTags"
    effect = "Allow"
    actions = [
      "s3:GetObjectVersion",
      "s3:GetObjectVersionTagging",
    ]
    resources = [local.scan_prefix_objects_arn]
  }

  # Queue access for runtime roles (worker consumer, dead-letter and on-failure
  # destinations). Queue management (create, delete, set attributes, purge) is
  # deliberately absent: only the pipeline creates queues.
  statement {
    sid    = "UseProjectQueues"
    effect = "Allow"
    actions = [
      "sqs:SendMessage",
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes",
      "sqs:GetQueueUrl",
    ]
    resources = ["${local.arn_base}:sqs:${local.region}:${local.account_id}:${var.project_prefix}-dev-*"]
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

  # GuardDuty Malware Protection for S3. The scan role writes the scan-result
  # tag that the backend relies on, so these actions are allowed for that one
  # role only (aws:PrincipalArn). Every other role under this boundary, including
  # any role the pipeline creates, still cannot tag objects, change bucket
  # notifications or manage GuardDuty's EventBridge rule. The role ARN is built
  # from its name in scan_role.tf and not from the role resource, which depends
  # on this policy.
  statement {
    sid    = "GuardDutyScanRoleUploadsBucket"
    effect = "Allow"
    actions = [
      "s3:GetBucketNotification",
      "s3:GetObjectVersion",
      "s3:GetObjectVersionTagging",
      "s3:ListBucket",
      "s3:PutBucketNotification",
      "s3:PutObjectTagging",
      "s3:PutObjectVersionTagging",
    ]
    resources = [
      local.scan_uploads_bucket_arn,
      local.scan_prefix_objects_arn,
    ]
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.scan_role_arn, local.scan_role_session_arn]
    }
  }

  statement {
    sid    = "GuardDutyScanRoleEventRule"
    effect = "Allow"
    actions = [
      "events:DeleteRule",
      "events:DescribeRule",
      "events:ListTargetsByRule",
      "events:PutRule",
      "events:PutTargets",
      "events:RemoveTargets",
    ]
    resources = [local.scan_managed_rule_arn]
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.scan_role_arn, local.scan_role_session_arn]
    }
  }

  # Signing in to connected customer accounts (account_reader_role.tf), for the
  # account reader role only: every other role under this boundary, including any
  # role the pipeline creates, still cannot assume a role. For an assumed role
  # aws:PrincipalArn holds the role ARN, so no session ARN is listed.
  statement {
    sid       = "AccountReaderSignsInToCustomers"
    effect    = "Allow"
    actions   = ["sts:AssumeRole"]
    resources = [local.customer_role_arn]
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.account_reader_role_arn]
    }
  }

  # No role under this boundary may assume a role of our own account, whatever a
  # trust policy says. AWS services that assume these roles are not affected: the
  # boundary limits what a role does, not who assumes it.
  statement {
    sid       = "DenyRolesOfOwnAccount"
    effect    = "Deny"
    actions   = ["sts:AssumeRole"]
    resources = [local.own_account_roles_arn]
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
