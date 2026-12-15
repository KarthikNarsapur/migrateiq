output "upload_bucket_name" {
  description = "Name of the upload bucket."
  value       = aws_s3_bucket.data["uploads"].id
}

output "reports_bucket_name" {
  description = "Name of the reports bucket."
  value       = aws_s3_bucket.data["reports"].id
}

output "log_bucket_name" {
  description = "Name of the S3 access log bucket."
  value       = aws_s3_bucket.logs.id
}

output "kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the data buckets."
  value       = aws_kms_key.data.arn
}
