data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
}

# ---------------------------------------------------------------------------
# KMS key for the application table
#
# The Project and Environment tags that the apply role's create permissions
# require come from the provider default_tags in the calling stack. The AWS
# provider sends them on CreateKey itself, so no explicit tags are set here.
#
# Data use is possible only through DynamoDB. The account root principal in
# the statements below delegates to IAM, so the apply role's and runtime
# roles' IAM policies must also allow the action, and the conditions here cap
# what IAM can grant. No statement allows kms:CreateGrant or the data-use
# actions outside DynamoDB, and kms:Create* and kms:Revoke* are deliberately
# absent from key administration.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "db_key" {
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
      "kms:ListGrants",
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

  # Data use only when DynamoDB makes the request in this region, for
  # principals in this account.
  statement {
    sid    = "UseKeyThroughDynamoDb"
    effect = "Allow"
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
    actions = [
      "kms:Decrypt",
      "kms:DescribeKey",
      "kms:Encrypt",
      "kms:GenerateDataKey",
      "kms:GenerateDataKeyWithoutPlaintext",
      "kms:ReEncryptFrom",
      "kms:ReEncryptTo",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:CallerAccount"
      values   = [local.account_id]
    }
  }

  # A separate statement, because kms:GrantIsForAWSResource is present only on
  # CreateGrant requests and would fail the statement above for other actions.
  # The use of this condition with DynamoDB is not mentioned in the DynamoDB
  # documentation and is unverified.
  statement {
    sid    = "CreateGrantForDynamoDb"
    effect = "Allow"
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
    actions   = ["kms:CreateGrant"]
    resources = ["*"] # In a key policy "*" means this key only.
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:CallerAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "Bool"
      variable = "kms:GrantIsForAWSResource"
      values   = ["true"]
    }
  }
}

resource "aws_kms_key" "db" {
  description             = "Encrypts the ${var.name_prefix} application DynamoDB table"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.db_key.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "db" {
  name          = "alias/${var.name_prefix}-db"
  target_key_id = aws_kms_key.db.key_id
}

# ---------------------------------------------------------------------------
# Application table
# ---------------------------------------------------------------------------

resource "aws_dynamodb_table" "app" {
  name         = "${var.name_prefix}-app"
  billing_mode = "PAY_PER_REQUEST"

  # The key attribute names are coupled to the tenant-scoped repository in
  # backend/src/migrateiq/common/tenancy.py, which reads and writes "pk" and
  # "sk". DynamoDB attribute names are case-sensitive, and the key schema
  # cannot be changed after the table is created. Change both together.
  hash_key  = "pk"
  range_key = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  # TTL deletes an item only when expires_at holds a number (a Number
  # attribute) containing a Unix epoch time in seconds. An item that stores it
  # as a string, or in milliseconds, is never expired and no error is raised.
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  deletion_protection_enabled = true

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.db.arn
  }

  # The apply role may use the key through DynamoDB only when the key carries
  # the alias alias/<prefix>-dev-db, so the alias must exist before the table.
  depends_on = [aws_kms_alias.db]

  lifecycle {
    prevent_destroy = true
  }
}
