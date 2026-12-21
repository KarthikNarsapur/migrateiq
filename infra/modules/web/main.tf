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

  # Everything that costs money and is used only by the distribution (the web
  # bucket and its settings, its KMS key and the CloudFront-scope web ACL)
  # exists only while var.enable_cloudfront is true. While the app is served
  # from Cloudflare Pages they would protect nothing (docs/web-hosting.md).
  # The free CloudFront configuration objects (origin access control, response
  # headers policy) are not gated.
  cloudfront_count = var.enable_cloudfront ? 1 : 0
}

check "custom_domain_has_certificate" {
  assert {
    condition     = (var.custom_domain == "") == (var.acm_certificate_arn == "")
    error_message = "custom_domain and acm_certificate_arn must be set together or both left empty."
  }
}

# ---------------------------------------------------------------------------
# KMS key for the web bucket (only while enable_cloudfront is true)
#
# The Project and Environment tags that the apply role's create permissions
# require come from the provider default_tags in the calling stack.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "site_key" {
  #checkov:skip=CKV_AWS_33: The wildcard-principal statement is limited to this account by kms:CallerAccount and to requests made through S3 by kms:ViaService; it is the same shape as the storage module key.
  #checkov:skip=CKV_AWS_356: In a KMS key policy "*" as the resource refers only to this key, and AWS requires it.
  #checkov:skip=CKV_AWS_109: The account-root statement is the standard key-administration delegation that prevents lockout; it includes no data-use actions.
  #checkov:skip=CKV_AWS_111: The account-root statement is the standard key-administration delegation that prevents lockout; it includes no data-use actions.
  count = local.cloudfront_count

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
  # only. The key exists only with the distribution, so the principal is always
  # there.
  statement {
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

data "aws_region" "current" {}

# No prevent_destroy: the key must be destroyable when CloudFront is switched
# off (it then encrypts nothing). The 30-day deletion window still allows a
# CancelKeyDeletion.
resource "aws_kms_key" "site" {
  count = local.cloudfront_count

  description             = "Encrypts the ${var.name_prefix} web bucket"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.site_key[0].json
}

resource "aws_kms_alias" "site" {
  count = local.cloudfront_count

  name          = "alias/${var.name_prefix}-web"
  target_key_id = aws_kms_key.site[0].key_id
}

# ---------------------------------------------------------------------------
# Web bucket: private, reachable only through CloudFront. It and every setting
# on it exist only while enable_cloudfront is true.
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "site" {
  #checkov:skip=CKV_AWS_144: Cross-region replication is not required in dev; the build is versioned and rebuilt by the deploy workflow.
  #checkov:skip=CKV2_AWS_62: Event notifications are not needed for static assets.
  count = local.cloudfront_count

  bucket = var.bucket_name
}

resource "aws_s3_bucket_public_access_block" "site" {
  count = local.cloudfront_count

  bucket                  = aws_s3_bucket.site[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "site" {
  count = local.cloudfront_count

  bucket = aws_s3_bucket.site[0].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "site" {
  count = local.cloudfront_count

  bucket = aws_s3_bucket.site[0].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "site" {
  count = local.cloudfront_count

  bucket = aws_s3_bucket.site[0].id
  rule {
    bucket_key_enabled = true
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.site[0].arn
    }
  }
}

resource "aws_s3_bucket_logging" "site" {
  count = local.cloudfront_count

  bucket        = aws_s3_bucket.site[0].id
  target_bucket = var.log_bucket_name
  target_prefix = "web/"
}

resource "aws_s3_bucket_lifecycle_configuration" "site" {
  count = local.cloudfront_count

  bucket = aws_s3_bucket.site[0].id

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

  depends_on = [aws_s3_bucket_versioning.site]
}

data "aws_iam_policy_document" "site_bucket" {
  count = local.cloudfront_count

  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.site[0].arn, "${aws_s3_bucket.site[0].arn}/*"]
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  # Read access for CloudFront (OAC), for this distribution only.
  statement {
    sid    = "AllowCloudFrontReadOnly"
    effect = "Allow"
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.site[0].arn}/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:SourceArn"
      values   = [local.distribution_arn]
    }
  }
}

resource "aws_s3_bucket_policy" "site" {
  count = local.cloudfront_count

  bucket = aws_s3_bucket.site[0].id
  policy = data.aws_iam_policy_document.site_bucket[0].json

  depends_on = [aws_s3_bucket_public_access_block.site]
}
