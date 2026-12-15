output "environment" {
  description = "Name of this environment."
  value       = "dev"
}

output "user_pool_id" {
  description = "ID of the Cognito user pool."
  value       = module.auth.user_pool_id
}

output "user_pool_arn" {
  description = "ARN of the Cognito user pool."
  value       = module.auth.user_pool_arn
}

output "user_pool_client_id" {
  description = "ID of the web user pool client."
  value       = module.auth.user_pool_client_id
}

output "upload_bucket_name" {
  description = "Name of the upload bucket."
  value       = module.storage.upload_bucket_name
}

output "reports_bucket_name" {
  description = "Name of the reports bucket."
  value       = module.storage.reports_bucket_name
}

output "log_bucket_name" {
  description = "Name of the S3 access log bucket."
  value       = module.storage.log_bucket_name
}

output "kms_key_arn" {
  description = "ARN of the customer managed key for the data buckets."
  value       = module.storage.kms_key_arn
}
