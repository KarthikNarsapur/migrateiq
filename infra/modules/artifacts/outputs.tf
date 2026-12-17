output "bucket_name" {
  description = "Name of the Lambda artifact bucket. The deploy workflow uploads the package here and passes the name to the dev stack as lambda_artifact_bucket."
  value       = aws_s3_bucket.artifacts.id
}

output "bucket_arn" {
  description = "ARN of the Lambda artifact bucket."
  value       = aws_s3_bucket.artifacts.arn
}

output "kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the artifact bucket."
  value       = aws_kms_key.artifacts.arn
}
