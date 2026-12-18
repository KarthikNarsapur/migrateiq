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

output "app_table_name" {
  description = "Name of the application DynamoDB table."
  value       = module.data.table_name
}

output "app_table_arn" {
  description = "ARN of the application DynamoDB table."
  value       = module.data.table_arn
}

output "app_table_kms_key_arn" {
  description = "ARN of the customer managed key for the application DynamoDB table."
  value       = module.data.kms_key_arn
}

output "scan_protection_plan_id" {
  description = "ID of the GuardDuty malware protection plan for the uploads bucket."
  value       = module.scan.protection_plan_id
}

output "api_invoke_url" {
  description = "Invoke URL of the API stage, or null while the API module is not created."
  value       = one(module.api[*].api_invoke_url)
}

output "queue_url" {
  description = "URL of the assessment work queue, or null while the API module is not created."
  value       = one(module.api[*].queue_url)
}

output "usage_plan_id" {
  description = "ID of the API usage plan, or null when it is not created."
  value       = one(module.api[*].usage_plan_id)
}

output "api_function_names" {
  description = "Lambda function names by key, or null while the API module is not created."
  value       = one(module.api[*].function_names)
}

output "web_distribution_id" {
  description = "ID of the CloudFront distribution that serves the app."
  value       = module.web.distribution_id
}

output "web_distribution_domain_name" {
  description = "Default cloudfront.net domain of the app."
  value       = module.web.distribution_domain_name
}

output "web_app_origin" {
  description = "Origin the app is served from. Use it as the API CORS allowed origin."
  value       = module.web.app_origin
}

output "web_bucket_name" {
  description = "Name of the private web bucket the deploy workflow uploads to."
  value       = module.web.web_bucket_name
}

output "artifact_bucket_name" {
  description = "Name of the Lambda artifact bucket. The deploy workflow uploads the package here."
  value       = module.artifacts.bucket_name
}

output "artifact_kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the Lambda artifact bucket."
  value       = module.artifacts.kms_key_arn
}

# The values the last deploy passed in. terraform-plan.yml reads them from state
# so that a pull request plan keeps the API module instead of planning its
# destruction. Null (so not readable with -raw) until the first deploy.
output "lambda_artifact_bucket" {
  description = "Bucket of the Lambda package the API module was last applied with, or null before the first deploy."
  value       = var.lambda_artifact_bucket == "" ? null : var.lambda_artifact_bucket
}

output "lambda_artifact_key" {
  description = "Object key of the Lambda package the API module was last applied with, or null before the first deploy."
  value       = var.lambda_artifact_key == "" ? null : var.lambda_artifact_key
}

output "lambda_artifact_version" {
  description = "S3 object version ID of the Lambda package the API module was last applied with, or null."
  value       = var.lambda_artifact_version
}
