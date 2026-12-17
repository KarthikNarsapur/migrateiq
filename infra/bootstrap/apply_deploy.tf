# Permissions for the deploy workflow (T2-4) and the optional switches of the
# api module: Lambda package and web asset objects, CloudFront invalidation,
# Lambda event source mappings and reserved concurrency, API Gateway usage
# plans, log group encryption and WAF logging configuration. Same conventions
# as apply_modules.tf: one customer managed policy attached to the apply role
# and one to the plan role, both listed in DenyChangesToPipelineIdentity.
#
# The permissions boundary is NOT changed: its xray:PutTraceSegments and
# xray:PutTelemetryRecords statement (TracingRequiresWildcardResource) already
# exists, and the runtime roles need nothing new.
#
# The apply role uploads the Lambda package itself (one role, no stored keys),
# limited to the lambda/ prefix of the dev artifact bucket and with no delete
# action there. Object versions are protected from deletion by the missing
# s3:DeleteObjectVersion, and the apply role's explicit deny keeps it away from
# the state and log buckets. s3:ListBucket on dev buckets, which `aws s3 sync`
# needs, is already granted in apply_storage.
#
# Nothing here touches IAM and apigateway:* stays on /usageplans, /restapis and
# /tags, so there is still no path to migrateiq-apigw-cloudwatch (the
# account-level /account setting is not matched by any resource below).
#
# Condition keys and some resource forms are the author's reading of the AWS
# Service Authorization Reference and are unverified (marked below). A missing
# permission fails closed with an AccessDenied that names the action.

locals {
  # The bucket names are built in infra/envs/dev as <prefix>-dev-<purpose>-<account>-<region>.
  dev_artifact_package_arn = "${local.arn_base}:s3:::${local.dev_prefix}-artifacts-${local.account_id}-${local.region}/lambda/*"
  dev_web_bucket_objects   = "${local.arn_base}:s3:::${local.dev_prefix}-web-${local.account_id}-${local.region}/*"

  # The uploads bucket, built as in infra/envs/dev (<prefix>-dev-uploads-<account>-<region>).
  dev_uploads_bucket_arn = "${local.arn_base}:s3:::${local.dev_prefix}-uploads-${local.account_id}-${local.region}"

  lambda_event_source_mapping_arn = "${local.arn_base}:lambda:${local.region}:${local.account_id}:event-source-mapping:*"

  usage_plans_arn = "${local.arn_base}:apigateway:${local.region}::/usageplans"
  usage_plan_arn  = "${local.arn_base}:apigateway:${local.region}::/usageplans/*"
}

data "aws_iam_policy_document" "apply_deploy" {
  #checkov:skip=CKV_AWS_356: lambda:ListEventSourceMappings and wafv2:GetWebACLForResource are read-only calls with no usable resource-level permission (unverified), so "*" is the only possible resource.
  # --- Lambda package bucket ---------------------------------------------------

  # The deploy step puts the zip under lambda/<git sha>/ and reads the new
  # object version ID from the response. No delete, no other prefix.
  statement {
    sid       = "UploadLambdaPackages"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = [local.dev_artifact_package_arn]
  }

  # FIRST-APPLY BLOCKER: lambda:CreateFunction and UpdateFunctionCode with an
  # S3 source read the object with the caller's credentials, by version.
  statement {
    sid       = "ReadLambdaPackages"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [local.dev_artifact_package_arn]
  }

  # --- Web bucket (frontend sync) ----------------------------------------------

  # `aws s3 sync --delete` of frontend/dist. No read action: sync lists the
  # bucket and compares sizes and times.
  statement {
    sid       = "SyncWebBucketObjects"
    effect    = "Allow"
    actions   = ["s3:AbortMultipartUpload", "s3:DeleteObject", "s3:PutObject"]
    resources = [local.dev_web_bucket_objects]
  }

  # Key use for the two bucket actions above and for the package read. The
  # artifact and web keys are tagged with Project and Environment through the
  # provider default_tags. Only requests that S3 makes in this region match.
  statement {
    sid    = "UseDevKeysThroughS3"
    effect = "Allow"
    actions = [
      "kms:Decrypt",
      "kms:DescribeKey",
      "kms:GenerateDataKey",
    ]
    resources = [local.kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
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

  # --- CloudFront --------------------------------------------------------------

  # Whether CloudFront evaluates aws:ResourceTag for CreateInvalidation is
  # unverified.
  statement {
    sid       = "InvalidateTaggedDistributions"
    effect    = "Allow"
    actions   = ["cloudfront:CreateInvalidation"]
    resources = [local.cloudfront_distribution_arn]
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

  # --- Lambda: event source mappings and reserved concurrency -------------------

  # lambda:FunctionArn is listed for the event source mapping actions in the
  # AWS reference (summary, unverified): it limits the mapping to a dev function.
  statement {
    sid       = "CreateDevEventSourceMapping"
    effect    = "Allow"
    actions   = ["lambda:CreateEventSourceMapping"]
    resources = [local.lambda_event_source_mapping_arn]
    condition {
      test     = "ArnLike"
      variable = "lambda:FunctionArn"
      values   = [local.dev_function_arn]
    }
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

  # The provider tags the mapping (default tags). Tagging is limited to
  # requests that carry the project tags.
  statement {
    sid       = "TagDevEventSourceMapping"
    effect    = "Allow"
    actions   = ["lambda:TagResource"]
    resources = [local.lambda_event_source_mapping_arn]
    # Same shape as TagUserPoolOnCreate: a mapping that already carries another
    # Project or Environment tag cannot be re-tagged into scope.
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
    sid    = "ManageTaggedEventSourceMappings"
    effect = "Allow"
    actions = [
      "lambda:DeleteEventSourceMapping",
      "lambda:GetEventSourceMapping",
      "lambda:ListTags",
      "lambda:UntagResource",
      "lambda:UpdateEventSourceMapping",
    ]
    resources = [local.lambda_event_source_mapping_arn]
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
    sid       = "ListEventSourceMappings"
    effect    = "Allow"
    actions   = ["lambda:ListEventSourceMappings"]
    resources = ["*"] # List actions have no resource-level permission. Read only.
  }

  statement {
    sid    = "ManageDevFunctionConcurrency"
    effect = "Allow"
    actions = [
      "lambda:DeleteFunctionConcurrency",
      "lambda:GetFunctionConcurrency",
      "lambda:PutFunctionConcurrency",
    ]
    resources = [local.dev_function_arn]
  }

  # --- API Gateway usage plans -------------------------------------------------

  # Usage plans are account-level objects with random IDs, so this covers every
  # usage plan in the account and region; acceptable only while the account is
  # dev only, as for the REST API statements. ACCEPTED RISK: before production
  # or any shared account, scope this by tag or by plan ID (see the README). /usageplans/* includes the plan's
  # keys. No /apikeys and no /account: the CloudWatch role setting stays out
  # of reach.
  statement {
    sid       = "ManageUsagePlansInDevAccount"
    effect    = "Allow"
    actions   = ["apigateway:DELETE", "apigateway:GET", "apigateway:PATCH", "apigateway:POST", "apigateway:PUT"]
    resources = [local.usage_plans_arn, local.usage_plan_arn]
  }

  # --- CloudWatch Logs encryption ----------------------------------------------

  # Associating a key also needs the key policy to allow the logs service; that
  # is the key's own policy, not this role. The key itself is not created here.
  statement {
    sid       = "EncryptDevLogGroups"
    effect    = "Allow"
    actions   = ["logs:AssociateKmsKey", "logs:DisassociateKmsKey"]
    resources = local.dev_log_group_arns
  }

  # --- Frontend (T1-5): Hosted UI domain and browser uploads ---------------------

  # The Cognito Hosted UI domain of the dev pool. The domain is not a taggable
  # resource, so the pool's tags scope it, as for ManageTaggedUserPools. Whether
  # Cognito evaluates aws:ResourceTag for the domain actions is unverified.
  statement {
    sid    = "ManageTaggedUserPoolDomains"
    effect = "Allow"
    actions = [
      "cognito-idp:CreateUserPoolDomain",
      "cognito-idp:DeleteUserPoolDomain",
      "cognito-idp:UpdateUserPoolDomain",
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

  # DescribeUserPoolDomain takes a domain name, not a pool, and the AWS reference
  # lists no resource type for it (unverified), so it needs "*". Read only.
  statement {
    sid       = "DescribeUserPoolDomains"
    effect    = "Allow"
    actions   = ["cognito-idp:DescribeUserPoolDomain"]
    resources = ["*"] # No resource type is listed for it (unverified); it is addressed by domain name. Read only.
  }

  # CORS of the uploads bucket, for browser PUTs of pre-signed uploads. There is
  # no DeleteBucketCORS in the IAM names used here: removing CORS goes through
  # PutBucketCORS. s3:GetBucketCORS is already granted on dev buckets in
  # apply_storage. The bucket name is exact.
  statement {
    sid       = "ManageUploadsBucketCors"
    effect    = "Allow"
    actions   = ["s3:PutBucketCORS"]
    resources = [local.dev_uploads_bucket_arn]
  }

  # --- WAF ----------------------------------------------------------------------

  # The AWS reference lists no resource-level permission for GetWebACLForResource
  # that matches the protected resource's ARN (unverified), so "*" is the only
  # safe resource. Read only.
  statement {
    sid       = "ReadWebAclForResource"
    effect    = "Allow"
    actions   = ["wafv2:GetWebACLForResource"]
    resources = ["*"] # Unverified: the call names the protected resource, not the web ACL. Read only.
  }

  # Logging configuration of dev web ACLs, regional and CloudFront scope. A
  # CloudWatch Logs destination also needs logs:CreateLogDelivery and
  # logs:PutResourcePolicy, which are deliberately not granted here: they are
  # account-wide. Use a destination that does not need them, or add them in a
  # separate reviewed change.
  statement {
    sid    = "ManageDevWebAclLogging"
    effect = "Allow"
    actions = [
      "wafv2:DeleteLoggingConfiguration",
      "wafv2:GetLoggingConfiguration",
      "wafv2:PutLoggingConfiguration",
    ]
    resources = [local.dev_web_acl_arn, local.dev_global_web_acl_arn]
  }
}

resource "aws_iam_policy" "apply_deploy" {
  name        = "${var.project_prefix}-gha-apply-deploy"
  description = "Apply role permissions for the deploy workflow (package and web objects, invalidation) and the api module switches, dev only."
  policy      = data.aws_iam_policy_document.apply_deploy.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_deploy" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_deploy.arn
}

# ---------------------------------------------------------------------------
# Plan role: read access for the same resources. No object access: the plan
# role never reads packages or web assets.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "plan_deploy_read" {
  #checkov:skip=CKV_AWS_356: lambda:ListEventSourceMappings and wafv2:GetWebACLForResource are read-only calls with no usable resource-level permission (unverified), so "*" is the only possible resource.
  statement {
    sid    = "ReadTaggedEventSourceMappings"
    effect = "Allow"
    actions = [
      "lambda:GetEventSourceMapping",
      "lambda:ListTags",
    ]
    resources = [local.lambda_event_source_mapping_arn]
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
    sid       = "ListEventSourceMappings"
    effect    = "Allow"
    actions   = ["lambda:ListEventSourceMappings"]
    resources = ["*"] # List actions have no resource-level permission. Read only.
  }

  statement {
    sid       = "ReadDevFunctionConcurrency"
    effect    = "Allow"
    actions   = ["lambda:GetFunctionConcurrency"]
    resources = [local.dev_function_arn]
  }

  statement {
    sid       = "ReadUsagePlansInDevAccount"
    effect    = "Allow"
    actions   = ["apigateway:GET"]
    resources = [local.usage_plans_arn, local.usage_plan_arn]
  }

  statement {
    sid       = "ReadWebAclForResource"
    effect    = "Allow"
    actions   = ["wafv2:GetWebACLForResource"]
    resources = ["*"] # Unverified: the call names the protected resource, not the web ACL. Read only.
  }

  # Read only: the domain of a pool is addressed by name, so "*" (unverified, see
  # the apply policy). S3 CORS and pool reads are already granted to the plan role.
  statement {
    sid       = "DescribeUserPoolDomains"
    effect    = "Allow"
    actions   = ["cognito-idp:DescribeUserPoolDomain"]
    resources = ["*"] # No resource type is listed for it (unverified); it is addressed by domain name. Read only.
  }

  statement {
    sid       = "ReadDevWebAclLogging"
    effect    = "Allow"
    actions   = ["wafv2:GetLoggingConfiguration"]
    resources = [local.dev_web_acl_arn, local.dev_global_web_acl_arn]
  }
}

resource "aws_iam_policy" "plan_deploy_read" {
  name        = "${var.project_prefix}-gha-plan-deploy-read"
  description = "Plan role read permissions for event source mappings, concurrency, usage plans and WAF logging."
  policy      = data.aws_iam_policy_document.plan_deploy_read.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "plan_deploy_read" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.plan_deploy_read.arn
}
