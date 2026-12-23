# Permissions for the scan module (GuardDuty Malware Protection for S3 and an
# EventBridge rule for scan results). Same conventions as apply_modules.tf:
# customer managed policies attached to the plan and apply roles, and listed in
# the apply role's DenyChangesToPipelineIdentity statement.
#
# The role that GuardDuty assumes (scan_role.tf) is deliberately not managed by
# the pipeline. The apply role can only pass it to GuardDuty.

locals {
  guardduty_plan_arn = "${local.arn_base}:guardduty:${local.region}:${local.account_id}:malware-protection-plan/*"
  dev_event_rule_arn = "${local.arn_base}:events:${local.region}:${local.account_id}:rule/${local.dev_prefix}-*"
}

data "aws_iam_policy_document" "apply_scan" {
  # The AWS reference lists no resource type for CreateMalwareProtectionPlan
  # (verbatim), so it needs "*". aws:RequestTag is listed for it (verbatim).
  statement {
    sid       = "CreateTaggedMalwareProtectionPlan"
    effect    = "Allow"
    actions   = ["guardduty:CreateMalwareProtectionPlan"]
    resources = ["*"] # No resource type is listed for it (verbatim). Constrained by request tags.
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

  # The AWS reference maps CreateMalwareProtectionPlan to guardduty:TagResource
  # (verbatim). The plan ARN format below comes from a summary of the reference
  # and is unverified.
  #
  # This statement requires the existing plan to carry the Project and
  # Environment tags, so the pipeline cannot bring an untagged plan into scope
  # by tagging it. Unverified: tag-on-create may need guardduty:TagResource on a
  # plan that does not exist yet, where aws:ResourceTag cannot match. If the scan
  # module's first apply fails on tagging, this is the statement to revisit.
  # Creation itself is allowed by CreateTaggedMalwareProtectionPlan above.
  statement {
    sid       = "TagMalwareProtectionPlan"
    effect    = "Allow"
    actions   = ["guardduty:TagResource"]
    resources = [local.guardduty_plan_arn]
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

  # Get, Update, List tags and Untag rows were read from a summary (unverified);
  # DeleteMalwareProtectionPlan with aws:ResourceTag is verbatim.
  statement {
    sid    = "ManageTaggedMalwareProtectionPlans"
    effect = "Allow"
    actions = [
      "guardduty:DeleteMalwareProtectionPlan",
      "guardduty:GetMalwareProtectionPlan",
      "guardduty:ListTagsForResource",
      "guardduty:UntagResource",
      "guardduty:UpdateMalwareProtectionPlan",
    ]
    resources = [local.guardduty_plan_arn]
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
    sid       = "ListMalwareProtectionPlans"
    effect    = "Allow"
    actions   = ["guardduty:ListMalwareProtectionPlans"]
    resources = ["*"] # No resource type is listed for it (summary, unverified). Read only.
  }

  # Verified in the AWS reference: CreateMalwareProtectionPlan and
  # UpdateMalwareProtectionPlan map to iam:PassRole with iam:PassedToService
  # malware-protection-plan.guardduty.amazonaws.com. This role is outside the
  # migrateiq-dev-* pattern and can be passed only to GuardDuty. The only other
  # such role is the account reader, to Lambda only (apply_modules.tf).
  statement {
    sid       = "PassScanRoleToGuardDuty"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [local.scan_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["malware-protection-plan.guardduty.amazonaws.com"]
    }
  }

  # Rules for scan results on the default event bus. The GuardDuty managed rule
  # is named DO-NOT-DELETE-..., which does not match this pattern. No target
  # actions: the first rule has no target. Add events:PutTargets and
  # events:RemoveTargets together with the module that adds a target.
  statement {
    sid    = "ManageDevEventRules"
    effect = "Allow"
    actions = [
      "events:DeleteRule",
      "events:DescribeRule",
      "events:ListTagsForResource",
      "events:PutRule",
      "events:TagResource",
      "events:UntagResource",
    ]
    resources = [local.dev_event_rule_arn]
  }
}

resource "aws_iam_policy" "apply_scan" {
  name        = "${var.project_prefix}-gha-apply-scan"
  description = "Apply role permissions for the scan module (GuardDuty Malware Protection for S3, EventBridge rules), dev only."
  policy      = data.aws_iam_policy_document.apply_scan.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_scan" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_scan.arn
}

data "aws_iam_policy_document" "plan_scan_read" {
  # The AWS reference lists the malware protection plan as the resource type for
  # Get and ListTagsForResource (read from a summary, not verbatim; unverified).
  # Plan IDs are random, so the ARN matches every plan in the account and region.
  # If a plan read fails with AccessDenied, check the plan ARN form first; it is
  # the same one the apply policy uses.
  statement {
    sid    = "ReadMalwareProtectionPlans"
    effect = "Allow"
    actions = [
      "guardduty:GetMalwareProtectionPlan",
      "guardduty:ListTagsForResource",
    ]
    resources = [local.guardduty_plan_arn]
  }

  statement {
    sid       = "ListMalwareProtectionPlans"
    effect    = "Allow"
    actions   = ["guardduty:ListMalwareProtectionPlans"]
    resources = ["*"] # No resource type is listed for it (summary, unverified). Read only.
  }

  statement {
    sid       = "ReadDevEventRules"
    effect    = "Allow"
    actions   = ["events:DescribeRule", "events:ListTagsForResource"]
    resources = [local.dev_event_rule_arn]
  }
}

resource "aws_iam_policy" "plan_scan_read" {
  name        = "${var.project_prefix}-gha-plan-scan-read"
  description = "Plan role read permissions for the scan module (GuardDuty, EventBridge rules)."
  policy      = data.aws_iam_policy_document.plan_scan_read.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "plan_scan_read" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.plan_scan_read.arn
}
