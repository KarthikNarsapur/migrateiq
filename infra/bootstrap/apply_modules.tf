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
# provider default_tags. Buckets, aliases and DynamoDB tables are scoped by name.
#
# Not widened here: the permissions boundary.

locals {
  dev_prefix = "${var.project_prefix}-dev"

  cognito_pool_arn  = "${local.arn_base}:cognito-idp:${local.region}:${local.account_id}:userpool/*"
  kms_key_arn       = "${local.arn_base}:kms:${local.region}:${local.account_id}:key/*"
  kms_dev_alias_arn = "${local.arn_base}:kms:${local.region}:${local.account_id}:alias/${local.dev_prefix}-*"
  dev_bucket_arn    = "${local.arn_base}:s3:::${local.dev_prefix}-*"
  dev_table_arn     = "${local.arn_base}:dynamodb:${local.region}:${local.account_id}:table/${local.dev_prefix}-*"

  dev_function_arn = "${local.arn_base}:lambda:${local.region}:${local.account_id}:function:${local.dev_prefix}-*"
  dev_log_group_arns = [
    "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:/aws/lambda/${local.dev_prefix}-*",
    "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:/aws/lambda/${local.dev_prefix}-*:*",
    "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:${local.dev_prefix}-*",
    "${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:${local.dev_prefix}-*:*",
  ]
  dev_alarm_arn = "${local.arn_base}:cloudwatch:${local.region}:${local.account_id}:alarm:${local.dev_prefix}-*"

  # REST API IDs are random and API Gateway tag conditions are unverified, so
  # these ARNs match every REST API in the account and region. See the api
  # policy below: this is acceptable only while the account is dev only.
  rest_apis_arn      = "${local.arn_base}:apigateway:${local.region}::/restapis"
  rest_api_arn       = "${local.arn_base}:apigateway:${local.region}::/restapis/*"
  rest_api_stage_arn = "${local.arn_base}:apigateway:${local.region}::/restapis/*/stages/*"
  apigw_tags_arn     = "${local.arn_base}:apigateway:${local.region}::/tags/*"

  dev_web_acl_arn = "${local.arn_base}:wafv2:${local.region}:${local.account_id}:regional/webacl/${local.dev_prefix}-*/*"
  # AWS managed rule groups. AWS evaluates a managed rule group reference in
  # CreateWebACL and UpdateWebACL against this ARN form in the caller's own
  # account, with the name and id both literally "*". The first dev deploy was
  # denied on exactly this resource:
  #   arn:aws:wafv2:ap-south-1:<ACCOUNT>:regional/managedruleset/*/*
  # A narrower pattern (another account, or a name such as AWSManagedRules*)
  # never matches it. This resource is not a resource of ours: it only lets
  # the web ACL reference managed rule groups.
  waf_managed_rule_set_arn = "${local.arn_base}:wafv2:${local.region}:${local.account_id}:regional/managedruleset/*/*"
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

  # The ManagedLoginBranding actions style the pool's own sign-in and sign-up
  # pages (aws_cognito_managed_login_branding). They are scoped by the pool's
  # tags like the rest: the AWS service reference lists aws:ResourceTag for them.
  # A live apply has not proved it yet; if it is wrong, the apply fails closed.
  # The provider reads a style by listing the pool's clients, hence
  # ListUserPoolClients.
  statement {
    sid    = "ManageTaggedUserPools"
    effect = "Allow"
    actions = [
      "cognito-idp:AddCustomAttributes",
      "cognito-idp:CreateManagedLoginBranding",
      "cognito-idp:CreateUserPoolClient",
      "cognito-idp:DeleteManagedLoginBranding",
      "cognito-idp:DeleteUserPool",
      "cognito-idp:DeleteUserPoolClient",
      "cognito-idp:DescribeManagedLoginBranding",
      "cognito-idp:DescribeManagedLoginBrandingByClient",
      "cognito-idp:DescribeUserPool",
      "cognito-idp:DescribeUserPoolClient",
      "cognito-idp:GetLogDeliveryConfiguration",
      "cognito-idp:GetUserPoolMfaConfig",
      "cognito-idp:ListTagsForResource",
      "cognito-idp:ListUserPoolClients",
      "cognito-idp:SetUserPoolMfaConfig",
      "cognito-idp:TagResource",
      "cognito-idp:UntagResource",
      "cognito-idp:UpdateManagedLoginBranding",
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
      # DeleteAlias needs permission on the key as well as on the alias
      # (ManageDevAlias); without it no dev key alias can be destroyed.
      "kms:DeleteAlias",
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
# Apply role: data module (DynamoDB)
#
# The table's KMS key and alias are created under the storage policy above
# (tagged key, alias/migrateiq-dev-*), and the storage policy already allows
# kms:DescribeKey on tagged keys, which DynamoDB uses on the caller's behalf.
# This policy therefore adds the DynamoDB actions and the KMS actions that
# DynamoDB performs on the caller's behalf, in this region only.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "apply_data" {
  statement {
    sid       = "CreateTaggedDevTable"
    effect    = "Allow"
    actions   = ["dynamodb:CreateTable"]
    resources = [local.dev_table_arn]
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
  # the Service Authorization Reference lists dynamodb:TagResource under
  # CreateTable, but the DynamoDB documentation does not say it is required.
  # It has not been verified against a real apply. The ...IfExists form lets
  # later tag changes add other tags while still blocking a wrong Project or
  # Environment value.
  statement {
    sid       = "TagDevTable"
    effect    = "Allow"
    actions   = ["dynamodb:TagResource"]
    resources = [local.dev_table_arn]
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
  }

  # Table configuration only. There are no item actions here, so the pipeline
  # cannot read or write customer data.
  statement {
    sid    = "ManageDevTables"
    effect = "Allow"
    actions = [
      "dynamodb:DeleteTable",
      "dynamodb:DescribeContinuousBackups",
      "dynamodb:DescribeTable",
      "dynamodb:DescribeTimeToLive",
      "dynamodb:ListTagsOfResource",
      "dynamodb:UntagResource",
      "dynamodb:UpdateContinuousBackups",
      "dynamodb:UpdateTable",
      "dynamodb:UpdateTimeToLive",
    ]
    resources = [local.dev_table_arn]
  }

  # The DynamoDB documentation says the principal that selects a customer
  # managed key must hold these KMS permissions, and that DynamoDB uses them
  # on its behalf. kms:ViaService limits them to requests that DynamoDB makes
  # in this region, so the apply role cannot call them directly. Whether the
  # calling principal needs all of them in practice is unverified; remove any
  # that a real apply shows are unused. The state key is not matched here
  # (it is not tagged for dev) and is also in DenyStateKeyManagement.
  # These actions are additionally limited to the key aliased
  # alias/<prefix>-dev-db. The alias must exist before the table is created, so
  # the data module needs a depends_on from the table to the alias. Whether
  # kms:ResourceAliases is evaluated for these actions when DynamoDB makes the
  # call is unverified.
  statement {
    sid    = "UseDevKeysThroughDynamoDb"
    effect = "Allow"
    actions = [
      "kms:Decrypt",
      "kms:Encrypt",
      "kms:GenerateDataKey",
      "kms:GenerateDataKeyWithoutPlaintext",
      "kms:ReEncryptFrom",
      "kms:ReEncryptTo",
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
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "kms:ResourceAliases"
      values   = ["alias/${local.dev_prefix}-db"]
    }
  }

  # DynamoDB creates a grant on the table key when a table is created or
  # updated with a customer managed key. The GrantIsForAWSResource condition
  # is not mentioned in the DynamoDB documentation and is unverified for
  # DynamoDB. If CreateTable fails with AccessDenied on kms:CreateGrant,
  # check CloudTrail before widening this.
  statement {
    sid       = "AllowDynamoDbGrantOnDevKeys"
    effect    = "Allow"
    actions   = ["kms:CreateGrant"]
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
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["dynamodb.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "Bool"
      variable = "kms:GrantIsForAWSResource"
      values   = ["true"]
    }
  }
}

resource "aws_iam_policy" "apply_data" {
  name        = "${var.project_prefix}-gha-apply-data"
  description = "Apply role permissions for the data module (DynamoDB), dev only."
  policy      = data.aws_iam_policy_document.apply_data.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_data" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_data.arn
}

# ---------------------------------------------------------------------------
# Apply role: api module (IAM pass-role, Lambda, API Gateway, WAF)
#
# Role creation and policy attachment are already limited to dev roles and
# dev policies that carry the permissions boundary (see github_oidc.tf). This
# policy adds the one permission that lets those roles be used.
#
# What a pipeline compromise could do with this policy: create a Lambda
# function that runs as a dev role and so reaches whatever the permissions
# boundary allows (dev tables, project buckets, project keys). It can
# also replace the code of the two account reader functions, and so read the AWS
# accounts of connected customers (account_reader_role.tf). The pipeline
# has no invoke permission, but an API route it creates can invoke the
# function. The boundary is the ceiling; the controls are main-branch
# protection, CODEOWNERS review and the boundary itself.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "apply_api" {
  # iam:PassRole does not list iam:PermissionsBoundary as a condition key in
  # the AWS documentation, so the role name pattern is what limits it. Only
  # boundary-carrying roles can be created under that pattern. The pipeline
  # roles (migrateiq-gha-*) do not match it. The apigateway.amazonaws.com
  # value is only used if this pipeline sets an API Gateway role; the account
  # CloudWatch role is set from the bootstrap stack, and whether API Gateway
  # checks PassRole at all is unverified.
  statement {
    sid       = "PassDevRolesToLambdaAndApiGateway"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [local.dev_role_arn_pattern]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com", "apigateway.amazonaws.com", "states.amazonaws.com"]
    }
  }

  # The role that signs in to connected customer accounts (account_reader_role.tf).
  # The pipeline can give it to any dev function, and cannot change it. The role's own
  # policy lets only its two functions sign in to customers. The pipeline can replace
  # their code, so main-branch protection and review stay the controls.
  statement {
    sid       = "PassAccountReaderRoleToLambda"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [local.account_reader_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com"]
    }
  }

  # --- Lambda ---------------------------------------------------------------

  # The AWS Service Authorization Reference maps CreateFunction to
  # lambda:TagResource and lists aws:RequestTag for it (the condition-key rows
  # were read from a summary, not verbatim; unverified).
  statement {
    sid       = "CreateTaggedDevFunction"
    effect    = "Allow"
    actions   = ["lambda:CreateFunction"]
    resources = [local.dev_function_arn]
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

  statement {
    sid       = "TagDevFunction"
    effect    = "Allow"
    actions   = ["lambda:TagResource"]
    resources = [local.dev_function_arn]
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEqualsIfExists"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
  }

  # The two actions marked here are read by the AWS provider on refresh. That
  # is the author's expectation and is unverified; a missing one fails closed
  # with an AccessDenied that names the action. No layer or concurrency
  # actions: Powertools is bundled and no reserved concurrency is set.
  statement {
    sid    = "ManageDevFunctions"
    effect = "Allow"
    actions = [
      "lambda:DeleteFunction",
      "lambda:GetFunction",
      "lambda:GetFunctionCodeSigningConfig", # unverified provider read
      "lambda:GetFunctionConfiguration",
      "lambda:GetPolicy",
      "lambda:GetRuntimeManagementConfig", # unverified provider read
      "lambda:ListTags",
      "lambda:ListVersionsByFunction",
      "lambda:UntagResource",
      "lambda:UpdateFunctionCode",
      "lambda:UpdateFunctionConfiguration",
    ]
    resources = [local.dev_function_arn]
  }

  # Lets API Gateway invoke a function. The lambda:Principal condition key is
  # listed for AddPermission in the AWS reference (summary, not verbatim).
  statement {
    sid       = "AllowApiGatewayToInvokeDevFunctions"
    effect    = "Allow"
    actions   = ["lambda:AddPermission", "lambda:RemovePermission"]
    resources = [local.dev_function_arn]
    condition {
      test     = "StringEquals"
      variable = "lambda:Principal"
      values   = ["apigateway.amazonaws.com"]
    }
  }

  # Cognito may invoke the pre-token-generation trigger and nothing else. One
  # function ARN, one principal, so this cannot grant invoke rights on the API
  # functions or let Cognito invoke any other dev function.
  statement {
    sid       = "AllowCognitoToInvokePreTokenFunction"
    effect    = "Allow"
    actions   = ["lambda:AddPermission", "lambda:RemovePermission"]
    resources = ["${local.arn_base}:lambda:${local.region}:${local.account_id}:function:${local.dev_prefix}-pre-token"]
    condition {
      test     = "StringEquals"
      variable = "lambda:Principal"
      values   = ["cognito-idp.amazonaws.com"]
    }
  }

  # --- API Gateway (REST) ---------------------------------------------------

  # Scoped by ARN only. REST API IDs are random, and the AWS documentation
  # read does not say whether API Gateway evaluates aws:RequestTag on
  # POST /restapis or authorises child resources (methods, deployments,
  # stages, authorizers) by the tag on the RestApi. This therefore allows every
  # REST API in the account and region. That is acceptable only because this
  # account is dev only: production MUST be a separate AWS account, and this
  # statement must not be reused there without tag or ARN scoping.
  statement {
    sid       = "ManageRestApisInDevAccount"
    effect    = "Allow"
    actions   = ["apigateway:DELETE", "apigateway:GET", "apigateway:PATCH", "apigateway:POST", "apigateway:PUT"]
    resources = [local.rest_apis_arn, local.rest_api_arn]
  }

  # The AWS API Gateway tagging page grants GET, PUT, POST and DELETE on
  # /tags/* for tagging. This ARN covers tags of every API Gateway resource in
  # the region; no narrower form is documented.
  statement {
    sid       = "TagApiGatewayResources"
    effect    = "Allow"
    actions   = ["apigateway:DELETE", "apigateway:GET", "apigateway:POST", "apigateway:PUT"]
    resources = [local.apigw_tags_arn]
  }

  # --- WAFv2 (regional) -----------------------------------------------------

  statement {
    sid       = "CreateTaggedDevWebAcl"
    effect    = "Allow"
    actions   = ["wafv2:CreateWebACL"]
    resources = [local.dev_web_acl_arn]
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

  # ListResourcesForWebACL is a provider read and is unverified.
  statement {
    sid    = "ManageDevWebAcls"
    effect = "Allow"
    actions = [
      "wafv2:DeleteWebACL",
      "wafv2:GetWebACL",
      "wafv2:ListResourcesForWebACL", # unverified provider read
      "wafv2:ListTagsForResource",
      "wafv2:TagResource",
      "wafv2:UntagResource",
      "wafv2:UpdateWebACL",
    ]
    resources = [local.dev_web_acl_arn]
  }

  # Associating a web ACL with the API stage. It is unverified whether WAF
  # also evaluates the protected resource (the stage) for AssociateWebACL and
  # DisassociateWebACL, so the stage ARN is listed alongside the web ACL; this
  # saves a second human apply cycle if WAF does check it. If WAF ignores the
  # stage ARN, the entry is inert. If WAF checks it, the effect is:
  # - AssociateWebACL can attach only a migrateiq-dev-* web ACL, but to any
  #   REST API stage in the account and region, replacing that stage's
  #   existing web ACL.
  # - DisassociateWebACL takes only the stage, so it could remove WAF from any
  #   REST API stage in the region.
  # Accepted for dev: the account holds only dev, and this role already has
  # apigateway:SetWebACL on every stage and DELETE/PATCH on /restapis/*.
  # Production must be a separate AWS account, or this must be scoped by API
  # ID. The stage ARN is the same one apigateway:SetWebACL uses below (REST
  # API IDs are random). The association also requires apigateway:SetWebACL.
  statement {
    sid    = "AssociateDevWebAclsWithApiStages"
    effect = "Allow"
    actions = [
      "wafv2:AssociateWebACL",
      "wafv2:DisassociateWebACL",
    ]
    resources = [local.dev_web_acl_arn, local.rest_api_stage_arn]
  }

  # The AWS reference lists managedruleset as a resource type for CreateWebACL
  # and UpdateWebACL. The ARN form is the one in the deploy error (see
  # local.waf_managed_rule_set_arn): caller's account, name and id "*".
  statement {
    sid       = "ReferenceAwsManagedRuleSets"
    effect    = "Allow"
    actions   = ["wafv2:CreateWebACL", "wafv2:UpdateWebACL"]
    resources = [local.waf_managed_rule_set_arn]
  }

  statement {
    sid       = "ListWebAcls"
    effect    = "Allow"
    actions   = ["wafv2:ListWebACLs"]
    resources = ["*"] # List actions have no resource-level permission (summary, unverified). Read only.
  }

  # The AWS WAF reference maps AssociateWebACL to apigateway:SetWebACL. The
  # stage ARN form is unverified.
  statement {
    sid       = "AttachWebAclToApiStage"
    effect    = "Allow"
    actions   = ["apigateway:SetWebACL"]
    resources = [local.rest_api_stage_arn]
  }
}

resource "aws_iam_policy" "apply_api" {
  name        = "${var.project_prefix}-gha-apply-api"
  description = "Apply role permissions for the api module (pass-role, Lambda, API Gateway, WAF), dev only."
  policy      = data.aws_iam_policy_document.apply_api.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_api" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_api.arn
}

# ---------------------------------------------------------------------------
# Apply role: observability (CloudWatch Logs and alarms), dev only.
# A separate policy because a managed policy is limited to 6,144 characters.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "apply_observability" {
  #checkov:skip=CKV_AWS_356: logs:DescribeLogGroups is a read-only list call; the AWS reference lists no resource type for it (unverified), so "*" is the only possible resource.
  # The AWS reference maps CreateLogGroup to both logs:TagLogGroup and
  # logs:TagResource, so both are listed.
  statement {
    sid    = "ManageDevLogGroups"
    effect = "Allow"
    actions = [
      "logs:CreateLogGroup",
      "logs:DeleteLogGroup",
      "logs:DeleteMetricFilter",
      "logs:ListTagsForResource",
      "logs:ListTagsLogGroup",
      "logs:PutMetricFilter",
      "logs:PutRetentionPolicy",
      "logs:TagLogGroup",
      "logs:TagResource",
      "logs:UntagLogGroup",
      "logs:UntagResource",
    ]
    resources = local.dev_log_group_arns
  }

  # Read only. The AWS reference lists log-group as a required resource type for
  # DescribeMetricFilters (read from a summary, not verbatim; unverified), so it
  # is scoped to the dev log groups. If the provider's read fails with
  # AccessDenied naming this action, this statement is the one to revisit.
  statement {
    sid       = "DescribeDevMetricFilters"
    effect    = "Allow"
    actions   = ["logs:DescribeMetricFilters"]
    resources = local.dev_log_group_arns
  }

  # Read only. The AWS reference lists no resource type for DescribeLogGroups
  # (summary, not verbatim; unverified), so it needs "*". The provider calls it
  # with a name prefix, which IAM does not evaluate. The document carries a
  # narrow Checkov skip for this statement.
  statement {
    sid       = "DescribeLogGroups"
    effect    = "Allow"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"] # No resource type is listed for it (summary, unverified). Read only.
  }

  # PutMetricAlarm, TagResource, UntagResource and ListTagsForResource rows
  # were read from a summary, not verbatim (unverified). DescribeAlarms is
  # listed with alarm* as its resource type; whether a describe call without
  # alarm names is authorised by it is unverified.
  statement {
    sid    = "ManageDevAlarms"
    effect = "Allow"
    actions = [
      "cloudwatch:DeleteAlarms",
      "cloudwatch:DescribeAlarms",
      "cloudwatch:ListTagsForResource",
      "cloudwatch:PutMetricAlarm",
      "cloudwatch:TagResource",
      "cloudwatch:UntagResource",
    ]
    resources = [local.dev_alarm_arn]
  }
}

resource "aws_iam_policy" "apply_observability" {
  name        = "${var.project_prefix}-gha-apply-observability"
  description = "Apply role permissions for CloudWatch log groups, metric filters and alarms, dev only."
  policy      = data.aws_iam_policy_document.apply_observability.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_observability" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_observability.arn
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
      "cognito-idp:DescribeManagedLoginBranding",
      "cognito-idp:DescribeManagedLoginBrandingByClient",
      "cognito-idp:DescribeUserPool",
      "cognito-idp:DescribeUserPoolClient",
      "cognito-idp:GetLogDeliveryConfiguration",
      "cognito-idp:GetUserPoolMfaConfig",
      "cognito-idp:ListTagsForResource",
      "cognito-idp:ListUserPoolClients",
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

# ---------------------------------------------------------------------------
# Plan role: read access for the data module (DynamoDB)
# Reading the table key needs no new permission: plan_dev_read above already
# covers kms:DescribeKey and kms:GetKeyPolicy on tagged keys.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "plan_data_read" {
  statement {
    sid    = "ReadDevTables"
    effect = "Allow"
    actions = [
      "dynamodb:DescribeContinuousBackups",
      "dynamodb:DescribeTable",
      "dynamodb:DescribeTimeToLive",
      "dynamodb:ListTagsOfResource",
    ]
    resources = [local.dev_table_arn]
  }
}

resource "aws_iam_policy" "plan_data_read" {
  name        = "${var.project_prefix}-gha-plan-data-read"
  description = "Plan role read permissions for the data module (DynamoDB)."
  policy      = data.aws_iam_policy_document.plan_data_read.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "plan_data_read" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.plan_data_read.arn
}

# ---------------------------------------------------------------------------
# Plan role: read access for the api module
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "plan_api_read" {
  #checkov:skip=CKV_AWS_356: logs:DescribeLogGroups is a read-only list call; the AWS reference lists no resource type for it (unverified), so "*" is the only possible resource.
  statement {
    sid    = "ReadDevFunctions"
    effect = "Allow"
    actions = [
      "lambda:GetFunction",
      "lambda:GetFunctionCodeSigningConfig", # unverified provider read
      "lambda:GetFunctionConfiguration",
      "lambda:GetPolicy",
      "lambda:GetRuntimeManagementConfig", # unverified provider read
      "lambda:ListTags",
      "lambda:ListVersionsByFunction",
    ]
    resources = [local.dev_function_arn]
  }

  # Read verbs only. Scoped by ARN, as in the apply policy; the same
  # dev-account-only restriction applies.
  statement {
    sid       = "ReadRestApisInDevAccount"
    effect    = "Allow"
    actions   = ["apigateway:GET"]
    resources = [local.rest_apis_arn, local.rest_api_arn, local.apigw_tags_arn]
  }

  statement {
    sid    = "ReadDevWebAcls"
    effect = "Allow"
    actions = [
      "wafv2:GetWebACL",
      "wafv2:ListResourcesForWebACL", # unverified provider read
      "wafv2:ListTagsForResource",
    ]
    resources = [local.dev_web_acl_arn]
  }

  statement {
    sid       = "ListWebAcls"
    effect    = "Allow"
    actions   = ["wafv2:ListWebACLs"]
    resources = ["*"] # List actions have no resource-level permission (summary, unverified). Read only.
  }

  statement {
    sid    = "ReadDevLogGroups"
    effect = "Allow"
    actions = [
      "logs:ListTagsForResource",
      "logs:ListTagsLogGroup",
    ]
    resources = local.dev_log_group_arns
  }

  # Same reasoning and same unverified status as in apply_observability.
  statement {
    sid       = "DescribeDevMetricFilters"
    effect    = "Allow"
    actions   = ["logs:DescribeMetricFilters"]
    resources = local.dev_log_group_arns
  }

  statement {
    sid       = "DescribeLogGroups"
    effect    = "Allow"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"] # No resource type is listed for it (summary, unverified). Read only.
  }

  statement {
    sid       = "ReadDevAlarms"
    effect    = "Allow"
    actions   = ["cloudwatch:DescribeAlarms", "cloudwatch:ListTagsForResource"]
    resources = [local.dev_alarm_arn]
  }
}

resource "aws_iam_policy" "plan_api_read" {
  name        = "${var.project_prefix}-gha-plan-api-read"
  description = "Plan role read permissions for the api module (Lambda, API Gateway, WAF, CloudWatch)."
  policy      = data.aws_iam_policy_document.plan_api_read.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "plan_api_read" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.plan_api_read.arn
}
