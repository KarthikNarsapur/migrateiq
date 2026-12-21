output "distribution_id" {
  description = "ID of the CloudFront distribution. The deploy workflow invalidates it. Null while enable_cloudfront is false."
  value       = one(aws_cloudfront_distribution.web[*].id)
}

output "distribution_arn" {
  description = "ARN of the CloudFront distribution. Null while enable_cloudfront is false."
  value       = local.distribution_arn
}

output "distribution_domain_name" {
  description = "Default cloudfront.net domain name of the distribution. Null while enable_cloudfront is false."
  value       = local.distribution_domain_name
}

output "app_origin" {
  description = "Origin the browser loads the app from (https://<domain>) when CloudFront serves it; empty while enable_cloudfront is false. Feed this to the API CORS allowed-origin variable."
  value       = local.app_origin
}

output "web_bucket_name" {
  description = "Name of the private web bucket. The deploy workflow uploads the frontend build here. Null while enable_cloudfront is false."
  value       = one(aws_s3_bucket.site[*].id)
}

output "web_bucket_arn" {
  description = "ARN of the private web bucket. Null while enable_cloudfront is false."
  value       = one(aws_s3_bucket.site[*].arn)
}

output "kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the web bucket. The deploy role needs kms:GenerateDataKey on it. Null while enable_cloudfront is false."
  value       = one(aws_kms_key.site[*].arn)
}

output "web_acl_arn" {
  description = "ARN of the CloudFront-scope web ACL. Null while enable_cloudfront is false."
  value       = one(aws_wafv2_web_acl.site[*].arn)
}
