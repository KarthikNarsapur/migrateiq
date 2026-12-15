# Service permissions for the GitHub roles, one customer managed policy per
# module, attached to the plan or apply role.
#
# These are managed policies, not more inline statements, because the role
# inline policy limit (10,240 characters in total) is shared by everything in
# the role's inline policy. Each managed policy has its own limit.
#
# Every policy here is also listed in the apply role's DenyChangesToPipelineIdentity
# statement, so the apply role cannot rewrite its own permissions.
#
# Cognito user pool IDs and KMS key IDs are random, so existing resources are
# scoped by the Project and Environment tags that the dev stack applies through
# provider default_tags. Buckets and aliases are scoped by name.
#
# Not widened here: the permissions boundary.

locals {
  dev_prefix = "${var.project_prefix}-dev"

  cognito_pool_arn  = "${local.arn_base}:cognito-idp:${local.region}:${local.account_id}:userpool/*"
  kms_key_arn       = "${local.arn_base}:kms:${local.region}:${local.account_id}:key/*"
  kms_dev_alias_arn = "${local.arn_base}:kms:${local.region}:${local.account_id}:alias/${local.dev_prefix}-*"
  dev_bucket_arn    = "${local.arn_base}:s3:::${local.dev_prefix}-*"
}

# ---------------------------------------------------------------------------
# Apply role: auth module (Cognito)
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "apply_auth" {
  statement {
    sid       = "CreateTaggedUserPool"
    effect    = "Allow"
    actions   = ["cognito-idp:CreateUserPool"]
    resources = ["*"] # CreateUserPool does not support resource-level permissions. Constrained by request tags.
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
  }

  # Tag-on-create. This is the author's best reading of the AWS documentation:
  # creating a user pool with tags also needs cognito-idp:TagResource. It has
  # not been verified against a real apply. If it is wrong, the apply fails
  # closed with an AccessDenied that names the missing action.
  #
  # The ResourceTag conditions use ...IfExists so that a pool carrying a
  # different Project or Environment tag cannot be re-tagged into scope.
  statement {
    sid       = "TagUserPoolOnCreate"
    effect    = "Allow"
    actions   = ["cognito-idp:TagResource"]
    resources = ["*"] # The pool does not exist yet when it is created with tags.
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:ResourceTag/Environment"
      values   = ["dev"]
    }
  }

  statement {
    sid    = "ManageTaggedUserPools"
    effect = "Allow"
    actions = [
      "cognito-idp:AddCustomAttributes",
      "cognito-idp:CreateUserPoolClient",
      "cognito-idp:DeleteUserPool",
      "cognito-idp:DeleteUserPoolClient",
      "cognito-idp:DescribeUserPool",
      "cognito-idp:DescribeUserPoolClient",
      "cognito-idp:GetLogDeliveryConfiguration",
      "cognito-idp:GetUserPoolMfaConfig",
      "cognito-idp:ListTagsForResource",
      "cognito-idp:SetUserPoolMfaConfig",
      "cognito-idp:TagResource",
      "cognito-idp:UntagResource",
      "cognito-idp:UpdateUserPool",
      "cognito-idp:UpdateUserPoolClient",
    ]
    resources = [local.cognito_pool_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Environment"
      values   = ["dev"]
    }
  }
}

resource "aws_iam_policy" "apply_auth" {
  name        = "${var.project_prefix}-gha-apply-auth"
  description = "Apply role permissions for the auth module (Cognito), dev only."
  policy      = data.aws_iam_policy_document.apply_auth.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_auth" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_auth.arn
}

# ---------------------------------------------------------------------------
# Apply role: storage module (KMS and S3)
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "apply_storage" {
  statement {
    sid       = "CreateTaggedSymmetricKey"
    effect    = "Allow"
    actions   = ["kms:CreateKey"]
    resources = ["*"] # kms:CreateKey does not support resource-level permissions. Constrained by request tags, key spec and key usage.
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:KeySpec"
      values   = ["SYMMETRIC_DEFAULT"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:KeyUsage"
      values   = ["ENCRYPT_DECRYPT"]
    }
    condition {
      test     = "Bool"
      variable = "kms:BypassPolicyLockoutSafetyCheck"
      values   = ["false"]
    }
  }

  # Tag-on-create. This is the author's best reading of the AWS documentation:
  # creating a key with tags also needs kms:TagResource. It has not been
  # verified against a real apply. If it is wrong, the apply fails closed with
  # an AccessDenied that names the missing action.
  #
  # The ResourceTag conditions use ...IfExists so that a key carrying a
  # different Project or Environment tag cannot be re-tagged into scope. The
  # state key is additionally covered by DenyStateKeyManagement.
  statement {
    sid       = "TagKeyOnCreate"
    effect    = "Allow"
    actions   = ["kms:TagResource"]
    resources = ["*"] # The key does not exist yet when it is created with tags.
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:ResourceTag/Environment"
      values   = ["dev"]
    }
  }

  statement {
    sid    = "ManageTaggedKeys"
    effect = "Allow"
    actions = [
      "kms:CancelKeyDeletion",
      "kms:CreateAlias",
      "kms:DescribeKey",
      "kms:EnableKeyRotation",
      "kms:GetKeyPolicy",
      "kms:GetKeyRotationStatus",
      "kms:ListResourceTags",
      "kms:PutKeyPolicy",
      "kms:ScheduleKeyDeletion",
      "kms:TagResource",
      "kms:UntagResource",
      "kms:UpdateAlias",
    ]
    resources = [local.kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Environment"
      values   = ["dev"]
    }
  }

  statement {
    sid       = "ManageDevAlias"
    effect    = "Allow"
    actions   = ["kms:CreateAlias", "kms:DeleteAlias", "kms:UpdateAlias"]
    resources = [local.kms_dev_alias_arn]
  }

  statement {
    sid       = "ListAliases"
    effect    = "Allow"
    actions   = ["kms:ListAliases"]
    resources = ["*"] # kms:ListAliases does not support resource-level permissions. Read only.
  }

  statement {
    sid       = "CreateDevBucketsInRegion"
    effect    = "Allow"
    actions   = ["s3:CreateBucket"]
    resources = [local.dev_bucket_arn]
    condition {
      test     = "StringEquals"
      variable = "s3:LocationConstraint"
      values   = [var.aws_region]
    }
  }

  # Configuration only. There are no object actions here, so the pipeline
  # cannot read or write customer data in these buckets.
  statement {
    sid    = "ManageDevBucketConfiguration"
    effect = "Allow"
    actions = [
      "s3:DeleteBucket",
      "s3:DeleteBucketPolicy",
      "s3:GetAccelerateConfiguration",
      "s3:GetBucketAcl",
      "s3:GetBucketCORS",
      "s3:GetBucketLocation",
      "s3:GetBucketLogging",
      "s3:GetBucketObjectLockConfiguration",
      "s3:GetBucketOwnershipControls",
      "s3:GetBucketPolicy",
      "s3:GetBucketPublicAccessBlock",
      "s3:GetBucketRequestPayment",
      "s3:GetBucketTagging",
      "s3:GetBucketVersioning",
      "s3:GetBucketWebsite",
      "s3:GetEncryptionConfiguration",
      "s3:GetLifecycleConfiguration",
      "s3:GetReplicationConfiguration",
      "s3:ListBucket",
      "s3:PutBucketLogging",
      "s3:PutBucketOwnershipControls",
      "s3:PutBucketPolicy",
      "s3:PutBucketPublicAccessBlock",
      "s3:PutBucketTagging",
      "s3:PutBucketVersioning",
      "s3:PutEncryptionConfiguration",
      "s3:PutLifecycleConfiguration",
    ]
    resources = [local.dev_bucket_arn]
  }
}

resource "aws_iam_policy" "apply_storage" {
  name        = "${var.project_prefix}-gha-apply-storage"
  description = "Apply role permissions for the storage module (KMS and S3), dev only."
  policy      = data.aws_iam_policy_document.apply_storage.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_storage" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_storage.arn
}

# ---------------------------------------------------------------------------
# Plan role: read access for the dev modules (Cognito and KMS)
# S3 configuration reads for dev buckets are in the plan role inline policy.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "plan_dev_read" {
  statement {
    sid    = "ReadTaggedUserPools"
    effect = "Allow"
    actions = [
      "cognito-idp:DescribeUserPool",
      "cognito-idp:DescribeUserPoolClient",
      "cognito-idp:GetLogDeliveryConfiguration",
      "cognito-idp:GetUserPoolMfaConfig",
      "cognito-idp:ListTagsForResource",
    ]
    resources = [local.cognito_pool_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Environment"
      values   = ["dev"]
    }
  }

  statement {
    sid    = "ReadTaggedKeys"
    effect = "Allow"
    actions = [
      "kms:DescribeKey",
      "kms:GetKeyPolicy",
      "kms:GetKeyRotationStatus",
      "kms:ListResourceTags",
    ]
    resources = [local.kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Environment"
      values   = ["dev"]
    }
  }

  statement {
    sid       = "ListAliases"
    effect    = "Allow"
    actions   = ["kms:ListAliases"]
    resources = ["*"] # kms:ListAliases does not support resource-level permissions. Read only.
  }
}

resource "aws_iam_policy" "plan_dev_read" {
  name        = "${var.project_prefix}-gha-plan-dev-read"
  description = "Plan role read permissions for the dev modules (Cognito and KMS)."
  policy      = data.aws_iam_policy_document.plan_dev_read.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "plan_dev_read" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.plan_dev_read.arn
}
