# Permissions for the web hosting module: CloudFront, CloudFront-scope WAF and
# ACM certificates. WAF and ACM for CloudFront live in us-east-1, so those ARNs
# use the edge region and not var.aws_region. Same conventions as
# apply_modules.tf.
#
# CloudFront distribution and certificate IDs are random, so they are scoped by
# the Project and Environment tags, as Cognito pools and KMS keys are. Origin
# access controls and response headers policies cannot be tagged, so they are
# scoped to the account only. That is acceptable only while the account is dev
# only; the same note as the REST API statements applies.
#
# The apply role has no iam action here and no S3 object action. The bucket
# policy that lets CloudFront read the web bucket is written with the bucket
# configuration permissions in apply_storage. DNS validation records for a
# certificate are made by a person, so there is no Route 53 permission.
#
# Tag condition keys, ARN forms and the WAF permissions that CloudFront checks
# are unverified (summary of the AWS reference, not verbatim). A missing
# permission fails closed with an AccessDenied that names the action.

locals {
  edge_region = "us-east-1"

  cloudfront_distribution_arn = "${local.arn_base}:cloudfront::${local.account_id}:distribution/*"
  cloudfront_oac_arn          = "${local.arn_base}:cloudfront::${local.account_id}:origin-access-control/*"
  cloudfront_headers_arn      = "${local.arn_base}:cloudfront::${local.account_id}:response-headers-policy/*"
  cloudfront_cache_arn        = "${local.arn_base}:cloudfront::${local.account_id}:cache-policy/*"

  dev_global_web_acl_arn = "${local.arn_base}:wafv2:${local.edge_region}:${local.account_id}:global/webacl/${local.dev_prefix}-*/*"
  # Managed rule group references for the CloudFront web ACL. As for the
  # regional one (see local.waf_managed_rule_set_arn), AWS evaluates them
  # against this ARN form in the caller's own account; the deploy was denied on:
  #   arn:aws:wafv2:us-east-1:<ACCOUNT>:global/managedruleset/*/*
  waf_global_managed_rule_set_arn = "${local.arn_base}:wafv2:${local.edge_region}:${local.account_id}:global/managedruleset/*/*"

  edge_certificate_arn = "${local.arn_base}:acm:${local.edge_region}:${local.account_id}:certificate/*"
}

data "aws_iam_policy_document" "apply_edge" {
  # --- CloudFront distributions ---------------------------------------------

  statement {
    sid       = "CreateTaggedDistribution"
    effect    = "Allow"
    actions   = ["cloudfront:CreateDistribution"]
    resources = [local.cloudfront_distribution_arn]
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

  # Tag-on-create only. The Null condition requires that the distribution has
  # no Project tag yet, so a distribution that already carries another
  # project's tag cannot be re-tagged into scope of ManageTaggedDistributions.
  # Residual risk, accepted for dev (see the README): an existing distribution
  # with no Project tag at all satisfies the same condition, because IAM cannot
  # tell creation from tagging an untagged distribution. Unverified whether
  # CloudFront evaluates aws:ResourceTag for TagResource.
  statement {
    sid       = "TagNewDistribution"
    effect    = "Allow"
    actions   = ["cloudfront:TagResource"]
    resources = [local.cloudfront_distribution_arn]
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
      test     = "Null"
      variable = "aws:ResourceTag/Project"
      values   = ["true"]
    }
  }

  statement {
    sid    = "ManageTaggedDistributions"
    effect = "Allow"
    actions = [
      "cloudfront:DeleteDistribution",
      "cloudfront:GetDistribution",
      "cloudfront:ListTagsForResource",
      "cloudfront:TagResource",
      "cloudfront:UntagResource",
      "cloudfront:UpdateDistribution",
    ]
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

  # Origin access controls, response headers policies and cache policies cannot
  # be tagged, so these are account scoped, not project scoped.
  statement {
    sid    = "ManageAccessControlsAndPolicies"
    effect = "Allow"
    actions = [
      "cloudfront:CreateCachePolicy",
      "cloudfront:CreateOriginAccessControl",
      "cloudfront:CreateResponseHeadersPolicy",
      "cloudfront:DeleteCachePolicy",
      "cloudfront:DeleteOriginAccessControl",
      "cloudfront:DeleteResponseHeadersPolicy",
      "cloudfront:GetCachePolicy",
      "cloudfront:GetOriginAccessControl",
      "cloudfront:GetResponseHeadersPolicy",
      "cloudfront:UpdateCachePolicy",
      "cloudfront:UpdateOriginAccessControl",
      "cloudfront:UpdateResponseHeadersPolicy",
    ]
    resources = [local.cloudfront_oac_arn, local.cloudfront_headers_arn, local.cloudfront_cache_arn]
  }

  # --- WAF (CLOUDFRONT scope, us-east-1) ------------------------------------

  statement {
    sid       = "CreateTaggedDevGlobalWebAcl"
    effect    = "Allow"
    actions   = ["wafv2:CreateWebACL"]
    resources = [local.dev_global_web_acl_arn]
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

  # A CloudFront web ACL is attached through the distribution configuration, so
  # there is no AssociateWebACL here. GetWebACL is what CloudFront checks.
  statement {
    sid    = "ManageDevGlobalWebAcls"
    effect = "Allow"
    actions = [
      "wafv2:DeleteWebACL",
      "wafv2:GetWebACL",
      "wafv2:ListTagsForResource",
      "wafv2:TagResource",
      "wafv2:UntagResource",
      "wafv2:UpdateWebACL",
    ]
    resources = [local.dev_global_web_acl_arn]
  }

  statement {
    sid       = "ReferenceGlobalAwsManagedRuleSets"
    effect    = "Allow"
    actions   = ["wafv2:CreateWebACL", "wafv2:UpdateWebACL"]
    resources = [local.waf_global_managed_rule_set_arn]
  }

  # --- ACM (us-east-1, for CloudFront) --------------------------------------

  statement {
    sid       = "RequestTaggedCertificate"
    effect    = "Allow"
    actions   = ["acm:RequestCertificate"]
    resources = ["*"] # RequestCertificate has no resource-level permission: the certificate does not exist yet. Constrained by request tags.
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
      variable = "aws:RequestedRegion"
      values   = [local.edge_region]
    }
  }

  # Plain StringEquals on the resource tags: an untagged or differently tagged
  # certificate is out of scope. Tag-on-create is covered by the request tags
  # on RequestTaggedCertificate above.
  statement {
    sid    = "ManageTaggedCertificates"
    effect = "Allow"
    actions = [
      "acm:AddTagsToCertificate",
      "acm:DeleteCertificate",
      "acm:DescribeCertificate",
      "acm:ListTagsForCertificate",
      "acm:RemoveTagsFromCertificate",
    ]
    resources = [local.edge_certificate_arn]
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

resource "aws_iam_policy" "apply_edge" {
  name        = "${var.project_prefix}-gha-apply-edge"
  description = "Apply role permissions for CloudFront, CloudFront-scope WAF and ACM in us-east-1, dev only."
  policy      = data.aws_iam_policy_document.apply_edge.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_edge" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_edge.arn
}

# ---------------------------------------------------------------------------
# Plan role: read access for CloudFront, CloudFront-scope WAF and ACM
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "plan_edge_read" {
  statement {
    sid    = "ReadTaggedDistributions"
    effect = "Allow"
    actions = [
      "cloudfront:GetDistribution",
      "cloudfront:ListTagsForResource",
    ]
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

  statement {
    sid    = "ReadAccessControlsAndPolicies"
    effect = "Allow"
    actions = [
      "cloudfront:GetCachePolicy",
      "cloudfront:GetOriginAccessControl",
      "cloudfront:GetResponseHeadersPolicy",
    ]
    resources = [local.cloudfront_oac_arn, local.cloudfront_headers_arn, local.cloudfront_cache_arn]
  }

  statement {
    sid       = "ReadDevGlobalWebAcls"
    effect    = "Allow"
    actions   = ["wafv2:GetWebACL", "wafv2:ListTagsForResource"]
    resources = [local.dev_global_web_acl_arn]
  }

  statement {
    sid    = "ReadTaggedCertificates"
    effect = "Allow"
    actions = [
      "acm:DescribeCertificate",
      "acm:ListTagsForCertificate",
    ]
    resources = [local.edge_certificate_arn]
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

resource "aws_iam_policy" "plan_edge_read" {
  name        = "${var.project_prefix}-gha-plan-edge-read"
  description = "Plan role read permissions for CloudFront, CloudFront-scope WAF and ACM."
  policy      = data.aws_iam_policy_document.plan_edge_read.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "plan_edge_read" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.plan_edge_read.arn
}
