data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition

  use_custom_domain = var.custom_domain != "" && var.acm_certificate_arn != ""

  # The distribution exists only while var.enable_cloudfront is true (AWS has to
  # verify the account before it allows a first distribution). one() gives
  # null for the empty splat, so nothing indexes a missing instance.
  distribution_arn         = one(aws_cloudfront_distribution.web[*].arn)
  distribution_domain_name = one(aws_cloudfront_distribution.web[*].domain_name)

  # Empty while CloudFront is off: the app is then served from elsewhere
  # (docs/web-hosting.md) and the calling stack supplies that origin.
  app_origin = var.enable_cloudfront ? (local.use_custom_domain ? "https://${var.custom_domain}" : "https://${local.distribution_domain_name}") : ""

  origin_id = "${var.name_prefix}-web-s3"
}

check "custom_domain_has_certificate" {
  assert {
    condition     = (var.custom_domain == "") == (var.acm_certificate_arn == "")
    error_message = "custom_domain and acm_certificate_arn must be set together or both left empty."
  }
}

# ---------------------------------------------------------------------------
# KMS key for the web bucket
#
# The Project and Environment tags that the apply role's create permissions
# require come from the provider default_tags in the calling stack.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "web_key" {
  #checkov:skip=CKV_AWS_33: The wildcard-principal statement is limited to this account by kms:CallerAccount and to requests made through S3 by kms:ViaService; it is the same shape as the storage module key.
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

  # Writes (the deploy workflow) go through S3 for identities in this account.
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
      values   = ["s3.${data.aws_region.current.region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:CallerAccount"
      values   = [local.account_id]
    }
  }

  # CloudFront decrypts objects it reads from the bucket, for this distribution
  # only. Present only while the distribution exists, so the key policy never
  # names a principal that cannot be there yet.
  dynamic "statement" {
    for_each = var.enable_cloudfront ? [1] : []

    content {
      sid    = "AllowCloudFrontToDecrypt"
      effect = "Allow"
      principals {
        type        = "Service"
        identifiers = ["cloudfront.amazonaws.com"]
      }
      actions   = ["kms:Decrypt", "kms:DescribeKey"]
      resources = ["*"] # In a key policy "*" means this key only.
      condition {
        test     = "StringEquals"
        variable = "aws:SourceArn"
        values   = [local.distribution_arn]
      }
    }
  }
}

data "aws_region" "current" {}

resource "aws_kms_key" "web" {
  description             = "Encrypts the ${var.name_prefix} web bucket"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.web_key.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "web" {
  name          = "alias/${var.name_prefix}-web"
  target_key_id = aws_kms_key.web.key_id
}

# ---------------------------------------------------------------------------
# Web bucket: private, reachable only through CloudFront (when it is enabled)
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "web" {
  #checkov:skip=CKV_AWS_144: Cross-region replication is not required in dev; the build is versioned and rebuilt by the deploy workflow.
  #checkov:skip=CKV2_AWS_62: Event notifications are not needed for static assets.
  bucket = var.bucket_name
}

resource "aws_s3_bucket_public_access_block" "web" {
  bucket                  = aws_s3_bucket.web.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "web" {
  bucket = aws_s3_bucket.web.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "web" {
  bucket = aws_s3_bucket.web.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "web" {
  bucket = aws_s3_bucket.web.id
  rule {
    bucket_key_enabled = true
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.web.arn
    }
  }
}

resource "aws_s3_bucket_logging" "web" {
  bucket        = aws_s3_bucket.web.id
  target_bucket = var.log_bucket_name
  target_prefix = "web/"
}

resource "aws_s3_bucket_lifecycle_configuration" "web" {
  bucket = aws_s3_bucket.web.id

  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"
    filter {}

    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_expiration_days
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

  depends_on = [aws_s3_bucket_versioning.web]
}

data "aws_iam_policy_document" "web_bucket" {
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.web.arn, "${aws_s3_bucket.web.arn}/*"]
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  # Read access for CloudFront (OAC), for this distribution only, and only
  # while it exists. Without it the bucket has no reader at all.
  dynamic "statement" {
    for_each = var.enable_cloudfront ? [1] : []

    content {
      sid    = "AllowCloudFrontReadOnly"
      effect = "Allow"
      principals {
        type        = "Service"
        identifiers = ["cloudfront.amazonaws.com"]
      }
      actions   = ["s3:GetObject"]
      resources = ["${aws_s3_bucket.web.arn}/*"]
      condition {
        test     = "StringEquals"
        variable = "aws:SourceArn"
        values   = [local.distribution_arn]
      }
    }
  }
}

resource "aws_s3_bucket_policy" "web" {
  bucket = aws_s3_bucket.web.id
  policy = data.aws_iam_policy_document.web_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.web]
}
