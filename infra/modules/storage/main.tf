data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region

  log_bucket_name = "${var.name_prefix}-logs-${local.account_id}-${local.region}"

  # The role GuardDuty assumes to scan uploads. It is created by hand in
  # infra/bootstrap, so this module refers to it by name only; its ARN is built
  # as a string and not read from the role, which keeps the bucket policy free
  # of any ordering dependency on it. The session name is the one GuardDuty
  # uses. Both ARNs are listed because which one aws:PrincipalArn holds for an
  # assumed role is not settled.
  scan_role_arn          = "arn:${local.partition}:iam::${local.account_id}:role/${var.scan_role_name}"
  scan_role_session_arn  = "arn:${local.partition}:sts::${local.account_id}:assumed-role/${var.scan_role_name}/GuardDutyMalwareProtection"
  scan_exempt_principals = [local.scan_role_arn, local.scan_role_session_arn]

  scan_status_tag_key = "GuardDutyMalwareScanStatus"
  scan_clean_value    = "NO_THREATS_FOUND"

  # Lifecycle per data bucket. expiration_days is a bucket-wide backstop for
  # objects outside the prefix the application writes. The prefix rule is the
  # one that normally removes data: where two expiration rules overlap, S3
  # honours the shorter one. See "Lifecycle" in README.md for the numbers.
  data_buckets = {
    uploads = {
      expiration_days            = var.uploads_expiration_days
      noncurrent_expiration_days = var.uploads_noncurrent_expiration_days
      prefix_rule_id             = "expire-abandoned-uploads"
      prefix                     = "incoming/"
      prefix_expiration_days     = var.uploads_incoming_expiration_days
    }
    reports = {
      expiration_days            = var.reports_expiration_days
      noncurrent_expiration_days = var.reports_noncurrent_expiration_days
      prefix_rule_id             = "expire-orphaned-results"
      prefix                     = "results/"
      prefix_expiration_days     = var.results_retention_days + var.results_expiry_margin_days
    }
  }
}

# ---------------------------------------------------------------------------
# KMS key for the data buckets
#
# The Project and Environment tags that the apply role's create permissions
# require come from the provider default_tags in the calling stack. The AWS
# provider sends them on CreateKey itself, so no explicit tags are set here.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "data_key" {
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
      "kms:Create*",
      "kms:Describe*",
      "kms:Enable*",
      "kms:List*",
      "kms:Put*",
      "kms:Update*",
      "kms:Revoke*",
      "kms:Disable*",
      "kms:Get*",
      "kms:Delete*",
      "kms:TagResource",
      "kms:UntagResource",
      "kms:ScheduleKeyDeletion",
      "kms:CancelKeyDeletion",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
  }

  # Data use is allowed only through S3 and only for identities in this
  # account. The "*" principal with the kms:CallerAccount condition grants
  # these actions to every identity in this account on its own, so an IAM
  # policy does not also have to allow them. kms:ViaService limits the grant
  # to requests that S3 makes on the caller's behalf.
  statement {
    sid    = "UseKeyThroughS3InThisAccount"
    effect = "Allow"
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    actions = [
      "kms:Decrypt",
      "kms:DescribeKey",
      "kms:Encrypt",
      "kms:GenerateDataKey*",
      "kms:ReEncrypt*",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:CallerAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_kms_key" "data" {
  description             = "Encrypts ${var.name_prefix} upload and report data"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.data_key.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "data" {
  name          = "alias/${var.name_prefix}-data"
  target_key_id = aws_kms_key.data.key_id
}

# ---------------------------------------------------------------------------
# Access log bucket
# ---------------------------------------------------------------------------

# S3 server access logging cannot deliver to a bucket encrypted with SSE-KMS,
# so this bucket uses SSE-S3. This is a documented exception to the
# "SSE-KMS with customer-managed keys" rule; it holds access logs only.
resource "aws_s3_bucket" "logs" {
  #checkov:skip=CKV_AWS_145: S3 access log delivery does not support SSE-KMS targets.
  #checkov:skip=CKV_AWS_18: This is the access log target; logging it to itself would recurse.
  #checkov:skip=CKV_AWS_144: Cross-region replication is not required for dev access logs.
  #checkov:skip=CKV2_AWS_62: Event notifications are not required for access logs.
  bucket = local.log_bucket_name
}

resource "aws_s3_bucket_public_access_block" "logs" {
  bucket                  = aws_s3_bucket.logs.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "logs" {
  bucket = aws_s3_bucket.logs.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "logs" {
  bucket = aws_s3_bucket.logs.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "logs" {
  bucket = aws_s3_bucket.logs.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "logs" {
  bucket = aws_s3_bucket.logs.id

  rule {
    id     = "expire-access-logs"
    status = "Enabled"
    filter {}

    expiration {
      days = var.logs_expiration_days
    }
    noncurrent_version_expiration {
      noncurrent_days = var.logs_noncurrent_expiration_days
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  rule {
    id     = "remove-expired-delete-markers"
    status = "Enabled"
    filter {}

    expiration {
      expired_object_delete_marker = true
    }
  }

  depends_on = [aws_s3_bucket_versioning.logs]
}

data "aws_iam_policy_document" "logs_bucket" {
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.logs.arn, "${aws_s3_bucket.logs.arn}/*"]
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  statement {
    sid    = "AllowS3LogDeliveryFromDataBuckets"
    effect = "Allow"
    principals {
      type        = "Service"
      identifiers = ["logging.s3.amazonaws.com"]
    }
    actions = ["s3:PutObject"]
    resources = concat(
      [for purpose in keys(local.data_buckets) : "${aws_s3_bucket.logs.arn}/${purpose}/*"],
      [for purpose in keys(var.extra_log_source_bucket_arns) : "${aws_s3_bucket.logs.arn}/${purpose}/*"],
    )
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values = concat(
        [for purpose in keys(local.data_buckets) : aws_s3_bucket.data[purpose].arn],
        values(var.extra_log_source_bucket_arns),
      )
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_s3_bucket_policy" "logs" {
  bucket = aws_s3_bucket.logs.id
  policy = data.aws_iam_policy_document.logs_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.logs]
}

# ---------------------------------------------------------------------------
# Upload and reports buckets
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "data" {
  #checkov:skip=CKV_AWS_144: Cross-region replication is not required in dev; objects are versioned and expire on a schedule.
  #checkov:skip=CKV2_AWS_62: Event notifications are added with the malware-scan module.
  for_each = local.data_buckets

  bucket = "${var.name_prefix}-${each.key}-${local.account_id}-${local.region}"
}

resource "aws_s3_bucket_public_access_block" "data" {
  for_each = local.data_buckets

  bucket                  = aws_s3_bucket.data[each.key].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "data" {
  for_each = local.data_buckets

  bucket = aws_s3_bucket.data[each.key].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "data" {
  for_each = local.data_buckets

  bucket = aws_s3_bucket.data[each.key].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  for_each = local.data_buckets

  bucket = aws_s3_bucket.data[each.key].id
  rule {
    bucket_key_enabled = true
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.data.arn
    }
  }
}

resource "aws_s3_bucket_logging" "data" {
  for_each = local.data_buckets

  bucket        = aws_s3_bucket.data[each.key].id
  target_bucket = aws_s3_bucket.logs.id
  target_prefix = "${each.key}/"

  depends_on = [aws_s3_bucket_policy.logs]
}

resource "aws_s3_bucket_lifecycle_configuration" "data" {
  for_each = local.data_buckets

  bucket = aws_s3_bucket.data[each.key].id

  # Uploads: incoming/ holds every upload. The worker reads one only while its
  # assessment is pending (PENDING_MAX_AGE_MINUTES, 60 by default, or a day after a connected account was
  # read), and nothing
  # deletes it afterwards, so this rule removes processed and abandoned uploads
  # alike. Reports: results/<tenant>/ holds the results. The application keeps
  # an assessment for RETENTION_DAYS through DynamoDB TTL; this rule is the
  # backstop that removes a result whose item is gone.
  rule {
    id     = each.value.prefix_rule_id
    status = "Enabled"
    filter {
      prefix = each.value.prefix
    }

    expiration {
      days = each.value.prefix_expiration_days
    }
  }

  rule {
    id     = "expire-objects"
    status = "Enabled"
    filter {}

    expiration {
      days = each.value.expiration_days
    }
    noncurrent_version_expiration {
      noncurrent_days = each.value.noncurrent_expiration_days
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  rule {
    id     = "remove-expired-delete-markers"
    status = "Enabled"
    filter {}

    expiration {
      expired_object_delete_marker = true
    }
  }

  depends_on = [aws_s3_bucket_versioning.data]
}

data "aws_iam_policy_document" "data_bucket" {
  for_each = local.data_buckets

  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.data[each.key].arn, "${aws_s3_bucket.data[each.key].arn}/*"]
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  statement {
    sid    = "DenyOldTlsVersions"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.data[each.key].arn, "${aws_s3_bucket.data[each.key].arn}/*"]
    condition {
      test     = "NumericLessThan"
      variable = "s3:TlsVersion"
      values   = ["1.2"]
    }
  }

  statement {
    sid    = "DenyUploadsNotUsingKmsEncryption"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.data[each.key].arn}/*"]
    condition {
      test     = "StringNotEqualsIfExists"
      variable = "s3:x-amz-server-side-encryption"
      values   = ["aws:kms"]
    }

    # The scan role writes GuardDuty's validation object, which carries no
    # encryption header, so it is exempt. Its IAM permissions allow that one
    # object key only.
    dynamic "condition" {
      for_each = each.key == "uploads" ? [1] : []
      content {
        test     = "ArnNotEquals"
        variable = "aws:PrincipalArn"
        values   = local.scan_exempt_principals
      }
    }
  }

  statement {
    sid    = "DenyUploadsUsingOtherKmsKeys"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.data[each.key].arn}/*"]
    condition {
      test     = "StringNotEqualsIfExists"
      variable = "s3:x-amz-server-side-encryption-aws-kms-key-id"
      values   = [aws_kms_key.data.arn]
    }

    # The scan role writes GuardDuty's validation object, which carries no
    # encryption header, so it is exempt. Its IAM permissions allow that one
    # object key only.
    dynamic "condition" {
      for_each = each.key == "uploads" ? [1] : []
      content {
        test     = "ArnNotEquals"
        variable = "aws:PrincipalArn"
        values   = local.scan_exempt_principals
      }
    }
  }

  # Scan-result protection, uploads bucket only. These follow the tag-based
  # access control pattern in the GuardDuty documentation. Each one exempts the
  # scan role and its session, so only GuardDuty reads unscanned objects and
  # writes the scan status.

  # An object is readable only once GuardDuty has tagged it clean. This covers
  # the whole bucket, not only incoming/: an object that is not under the scanned
  # prefix has no tag and so cannot be read either. HeadObject needs
  # s3:GetObject, so it is denied as well; read the tags with GetObjectTagging.
  dynamic "statement" {
    for_each = each.key == "uploads" ? [1] : []
    content {
      sid    = "NoReadUnlessClean"
      effect = "Deny"
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      actions   = ["s3:GetObject", "s3:GetObjectVersion"]
      resources = ["${aws_s3_bucket.data[each.key].arn}/*"]
      condition {
        test     = "StringNotEquals"
        variable = "s3:ExistingObjectTag/${local.scan_status_tag_key}"
        values   = [local.scan_clean_value]
      }
      condition {
        test     = "ArnNotEquals"
        variable = "aws:PrincipalArn"
        values   = local.scan_exempt_principals
      }
    }
  }

  # Only GuardDuty may set the scan status tag on an existing object.
  dynamic "statement" {
    for_each = each.key == "uploads" ? [1] : []
    content {
      sid    = "OnlyGuardDutyCanTagScanStatus"
      effect = "Deny"
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      actions   = ["s3:PutObjectTagging", "s3:PutObjectVersionTagging"]
      resources = ["${aws_s3_bucket.data[each.key].arn}/*"]
      condition {
        test     = "ForAnyValue:StringEquals"
        variable = "s3:RequestObjectTagKeys"
        values   = [local.scan_status_tag_key]
      }
      condition {
        test     = "ArnNotEquals"
        variable = "aws:PrincipalArn"
        values   = local.scan_exempt_principals
      }
    }
  }

  # Nobody can upload an object that already carries a scan status tag.
  dynamic "statement" {
    for_each = each.key == "uploads" ? [1] : []
    content {
      sid    = "DenyScanTagOnUpload"
      effect = "Deny"
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      actions   = ["s3:PutObject"]
      resources = ["${aws_s3_bucket.data[each.key].arn}/*"]
      condition {
        test     = "ForAnyValue:StringEquals"
        variable = "s3:RequestObjectTagKeys"
        values   = [local.scan_status_tag_key]
      }
      condition {
        test     = "ArnNotEquals"
        variable = "aws:PrincipalArn"
        values   = local.scan_exempt_principals
      }
    }
  }
}

resource "aws_s3_bucket_policy" "data" {
  for_each = local.data_buckets

  bucket = aws_s3_bucket.data[each.key].id
  policy = data.aws_iam_policy_document.data_bucket[each.key].json

  depends_on = [aws_s3_bucket_public_access_block.data]
}
