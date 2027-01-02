# Role of the two functions that sign in to connected customer accounts: the
# reader and the connection test (stage 4, docs/aws-connect-design.md).
#
# This role is created here, by a person, and not by the pipeline, on purpose:
# every connected customer's role trusts exactly this role. The name does not
# match migrateiq-dev-*, so the GitHub apply role cannot modify or delete it. It
# can only pass it, and only to Lambda (PassAccountReaderRoleToLambda in
# apply_modules.tf).
#
# NEVER delete or replace this role. AWS stores the role's internal ID in the
# customers' trust policies, so a new role with the same name is not trusted and
# every connection stops working.
#
# The role has no inventory right of its own: without a customer's session it can
# read nothing of any account's inventory.

locals {
  account_reader_role_name = "${var.project_prefix}-account-reader-dev"
  account_reader_role_arn  = "${local.arn_base}:iam::${local.account_id}:role/${local.account_reader_role_name}"

  # The fixed name of the role that a customer makes, in any account, and every
  # role of our own account, which is always refused. Also used by the boundary.
  customer_role_arn     = "${local.arn_base}:iam::*:role/MigrateIQReadOnly"
  own_account_roles_arn = "${local.arn_base}:iam::${local.account_id}:role/*"

  # Coupled to names in infra/modules: the table and its key alias (data), the
  # uploads bucket (scan_role.tf) and its key alias (storage), the queue key alias
  # (api). The two queues and functions come with the reader and must get exactly
  # these names. Change them together.
  account_reader_table_arn       = "${local.arn_base}:dynamodb:${local.region}:${local.account_id}:table/${local.dev_prefix}-app"
  account_reader_reads_queue_arn = "${local.arn_base}:sqs:${local.region}:${local.account_id}:${local.dev_prefix}-account-reads"
  account_reader_tests_queue_arn = "${local.arn_base}:sqs:${local.region}:${local.account_id}:${local.dev_prefix}-connection-tests"
  account_reader_log_group_arn   = "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:/aws/lambda/${local.dev_prefix}-account-reader:*"
  account_tester_log_group_arn   = "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:/aws/lambda/${local.dev_prefix}-connection-test:*"

  account_reader_function_arns = [
    "${local.arn_base}:lambda:${local.region}:${local.account_id}:function:${local.dev_prefix}-account-reader",
    "${local.arn_base}:lambda:${local.region}:${local.account_id}:function:${local.dev_prefix}-connection-test",
  ]
}

# The same trust as every other function role (infra/modules/api/iam.tf).
data "aws_iam_policy_document" "account_reader_trust" {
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

resource "aws_iam_role" "account_reader" {
  name                 = local.account_reader_role_name
  description          = "Signs in to the read-only role of connected customer accounts for ${var.project_prefix} dev"
  assume_role_policy   = data.aws_iam_policy_document.account_reader_trust.json
  permissions_boundary = aws_iam_policy.boundary.arn
  max_session_duration = 3600

  lifecycle {
    prevent_destroy = true
  }
}

data "aws_iam_policy_document" "account_reader" {
  #checkov:skip=CKV_AWS_356: X-Ray write APIs have no resource-level permissions, so "*" is the only resource.

  # Any account, one role name. The external ID is checked by the customer's
  # role, and the code refuses a role that works without it.
  # Only the code of the two reader functions may do it: the pipeline can give this
  # role to another function, but Lambda puts the ARN of the calling function into
  # every request, and a request without it is refused. This does not stop a
  # pipeline that replaces the code of these two functions.
  statement {
    sid       = "SignInToCustomerRole"
    effect    = "Allow"
    actions   = ["sts:AssumeRole"]
    resources = [local.customer_role_arn]
    condition {
      test     = "ArnEquals"
      variable = "lambda:SourceFunctionArn"
      values   = local.account_reader_function_arns
    }
  }

  # The boundary holds the same deny.
  statement {
    sid       = "DenyRolesOfOwnAccount"
    effect    = "Deny"
    actions   = ["sts:AssumeRole"]
    resources = [local.own_account_roles_arn]
  }

  # LeadingKeys keeps calls inside the TENANT# key prefix (rule 2). It does not
  # isolate tenants; the repository in common/tenancy.py does.
  statement {
    sid       = "ReadAndUpdateItems"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [local.account_reader_table_arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["TENANT#*"]
    }
  }

  # What the Lambda poller does. No SendMessage: only the API queues work.
  statement {
    sid       = "ConsumeOwnQueues"
    effect    = "Allow"
    actions   = ["sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ReceiveMessage"]
    resources = [local.account_reader_reads_queue_arn, local.account_reader_tests_queue_arn]
  }

  # Write only: the role cannot read, tag or delete an upload. The bucket policy
  # denies a PutObject that does not name aws:kms and the data key in its headers.
  statement {
    sid       = "WriteInventoryToIncoming"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = [local.scan_prefix_objects_arn]
  }

  # Key use, one statement for each key and only through the service that uses it.
  # Key IDs are random, so the alias limits each statement to one key, as in the
  # boundary. The table key actions are the ones that the other functions that
  # update items have (infra/modules/api/iam.tf).
  statement {
    sid       = "UseTableKeyThroughDynamoDb"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"]
    resources = [local.kms_key_arn]
    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "kms:ResourceAliases"
      values   = ["alias/${local.dev_prefix}-db"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
  }

  # A single PutObject only needs a new data key. A multipart upload also needs
  # Decrypt, which the data key's own policy already gives to every identity in
  # this account through S3.
  statement {
    sid       = "UseUploadsKeyThroughS3"
    effect    = "Allow"
    actions   = ["kms:GenerateDataKey"]
    resources = [local.kms_key_arn]
    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "kms:ResourceAliases"
      values   = ["alias/${local.dev_prefix}-data"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }

  # Receiving needs Decrypt. GenerateDataKey is for senders.
  statement {
    sid       = "UseQueueKeyThroughSqs"
    effect    = "Allow"
    actions   = ["kms:Decrypt"]
    resources = [local.kms_key_arn]
    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "kms:ResourceAliases"
      values   = ["alias/${local.dev_prefix}-queue"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sqs.${local.region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [local.account_reader_log_group_arn, local.account_tester_log_group_arn]
  }

  # Every function has active tracing (infra/modules/api/lambda.tf). Write only.
  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }
}

resource "aws_iam_role_policy" "account_reader" {
  name   = "read-connected-accounts"
  role   = aws_iam_role.account_reader.id
  policy = data.aws_iam_policy_document.account_reader.json
}
