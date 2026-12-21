# These resources had no count before they were gated on enable_cloudfront.
# Each moved block maps the existing object to instance [0], so:
#   - with enable_cloudfront = false (dev today) Terraform plans to destroy
#     the [0] instance, which is the intent (they cost money and protect
#     nothing while the app is on Cloudflare Pages);
#   - in a state where CloudFront is on, nothing is renamed or replaced.
# Terraform would infer the same move by itself; the blocks make it explicit
# and reviewable. They can be removed once every state has been applied past
# them.

moved {
  from = aws_kms_key.web
  to   = aws_kms_key.web[0]
}

moved {
  from = aws_kms_alias.web
  to   = aws_kms_alias.web[0]
}

moved {
  from = aws_s3_bucket.web
  to   = aws_s3_bucket.web[0]
}

moved {
  from = aws_s3_bucket_public_access_block.web
  to   = aws_s3_bucket_public_access_block.web[0]
}

moved {
  from = aws_s3_bucket_ownership_controls.web
  to   = aws_s3_bucket_ownership_controls.web[0]
}

moved {
  from = aws_s3_bucket_versioning.web
  to   = aws_s3_bucket_versioning.web[0]
}

moved {
  from = aws_s3_bucket_server_side_encryption_configuration.web
  to   = aws_s3_bucket_server_side_encryption_configuration.web[0]
}

moved {
  from = aws_s3_bucket_logging.web
  to   = aws_s3_bucket_logging.web[0]
}

moved {
  from = aws_s3_bucket_lifecycle_configuration.web
  to   = aws_s3_bucket_lifecycle_configuration.web[0]
}

moved {
  from = aws_s3_bucket_policy.web
  to   = aws_s3_bucket_policy.web[0]
}

moved {
  from = aws_wafv2_web_acl.web
  to   = aws_wafv2_web_acl.web[0]
}
