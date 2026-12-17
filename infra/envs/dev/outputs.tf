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

output "managed_login_origin" {
  description = "Origin of the Cognito managed login, or an empty string while no domain is created."
  value       = module.auth.managed_login_origin
}

# Build-time configuration for the frontend (frontend/.env.example). None of
# these is a secret. Null entries mean the piece does not exist yet.
output "frontend_build_env" {
  description = "VITE_* values for building the frontend against this environment."
  value = {
    VITE_API_BASE_URL         = one(module.api[*].api_invoke_url)
    VITE_COGNITO_DOMAIN       = local.cognito_origin == "" ? null : local.cognito_origin
    VITE_COGNITO_CLIENT_ID    = module.auth.user_pool_client_id
    VITE_COGNITO_USER_POOL_ID = module.auth.user_pool_id
    VITE_AWS_REGION           = var.aws_region
    VITE_REDIRECT_URI         = "${module.web.app_origin}/auth/callback"
    VITE_UPLOAD_ORIGIN        = local.upload_origin
  }
}
