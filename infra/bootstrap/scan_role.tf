# Role that GuardDuty Malware Protection for S3 assumes to scan objects in the
# dev uploads bucket and write the scan-result tag.
#
# This role is created here, by a person, and not by the pipeline, on purpose:
# the scan-result tag is what lets the backend trust an upload, so whoever can
# change this role can forge that tag. The name does not match migrateiq-dev-*,
# so the GitHub apply role cannot modify, delete or pass it to Lambda or API
# Gateway. It can pass it only to GuardDuty (see apply_scan.tf).
#
# The trust policy and the eight permission statements follow the role template
# in the GuardDuty documentation as read by the repository owner. The author of
# this file could not fetch that page, so compare them with it before applying.
# Differences from the template: object-level S3 actions are limited to the
# incoming/ prefix where the template allows it, and the KMS statement names
# the one data key.
#
# Terraform must not manage aws_guardduty_detector or aws_s3_bucket_notification
# for the uploads bucket. GuardDuty enables EventBridge notifications on the
# bucket itself through this role; a Terraform-managed notification
# configuration would overwrite that.

locals {
  scan_role_name = "${var.project_prefix}-guardduty-scan-dev"
  scan_role_arn  = "${local.arn_base}:iam::${local.account_id}:role/${local.scan_role_name}"

  # GuardDuty assumes the role with this session name. Policies that must
  # recognise the scan role list both this and the role ARN, because which of
  # the two aws:PrincipalArn holds for an assumed role is not settled by what
  # the author could read.
  scan_role_session_arn = "${local.arn_base}:sts::${local.account_id}:assumed-role/${local.scan_role_name}/GuardDutyMalwareProtection"

  # Coupled to the name the storage module gives the uploads bucket:
  # "<name_prefix>-uploads-<account id>-<region>" with name_prefix
  # "<project_prefix>-dev". Change both together.
  scan_uploads_bucket_arn = "${local.arn_base}:s3:::${var.project_prefix}-dev-uploads-${local.account_id}-${local.region}"
  scan_prefix_objects_arn = "${local.scan_uploads_bucket_arn}/incoming/*"
  scan_validation_key_arn = "${local.scan_uploads_bucket_arn}/malware-protection-resource-validation-object"
  scan_managed_rule_arn   = "${local.arn_base}:events:${local.region}:${local.account_id}:rule/DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3*"
}

# Exactly the AWS template: the GuardDuty service principal, no conditions.
data "aws_iam_policy_document" "scan_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["malware-protection-plan.guardduty.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scan" {
  name                 = local.scan_role_name
  description          = "GuardDuty Malware Protection for S3 scans and tags uploads for ${var.project_prefix} dev"
  assume_role_policy   = data.aws_iam_policy_document.scan_trust.json
  permissions_boundary = aws_iam_policy.boundary.arn
  max_session_duration = 3600

  lifecycle {
    prevent_destroy = true
  }
}

data "aws_iam_policy_document" "scan" {
  # 1. Let GuardDuty's managed EventBridge rule send S3 events to GuardDuty.
  statement {
    sid    = "AllowManagedRuleToSendS3EventsToGuardDuty"
    effect = "Allow"
    actions = [
      "events:DeleteRule",
      "events:PutRule",
      "events:PutTargets",
      "events:RemoveTargets",
    ]
    resources = [local.scan_managed_rule_arn]
    condition {
      test     = "StringLike"
      variable = "events:ManagedBy"
      values   = ["malware-protection-plan.guardduty.amazonaws.com"]
    }
  }

  # 2. Let GuardDuty monitor that rule.
  statement {
    sid       = "AllowGuardDutyToMonitorEventBridgeManagedRule"
    effect    = "Allow"
    actions   = ["events:DescribeRule", "events:ListTargetsByRule"]
    resources = [local.scan_managed_rule_arn]
  }

  # 3. Write the scan-result tag, on the scanned prefix only.
  statement {
    sid    = "AllowPostScanTag"
    effect = "Allow"
    actions = [
      "s3:GetObjectTagging",
      "s3:GetObjectVersionTagging",
      "s3:PutObjectTagging",
      "s3:PutObjectVersionTagging",
    ]
    resources = [local.scan_prefix_objects_arn]
  }

  # 4. Turn on EventBridge notifications for the bucket.
  statement {
    sid       = "AllowEnableS3EventBridgeEvents"
    effect    = "Allow"
    actions   = ["s3:GetBucketNotification", "s3:PutBucketNotification"]
    resources = [local.scan_uploads_bucket_arn]
  }

  # 5. Write the validation object, which sits at the bucket root.
  statement {
    sid       = "AllowPutValidationObject"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = [local.scan_validation_key_arn]
  }

  # 6. Check bucket ownership.
  statement {
    sid       = "AllowCheckBucketOwnership"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [local.scan_uploads_bucket_arn]
  }

  # 7. Read the objects to scan, on the scanned prefix only.
  statement {
    sid       = "AllowMalwareScan"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [local.scan_prefix_objects_arn]
  }

  # 8. The bucket is encrypted with the dev data key. S3 calls KMS for this
  # role, so the requests carry kms:ViaService.
  statement {
    sid       = "AllowDecryptForMalwareScan"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.uploads_kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "scan" {
  name   = "scan-uploads"
  role   = aws_iam_role.scan.id
  policy = data.aws_iam_policy_document.scan.json
}
