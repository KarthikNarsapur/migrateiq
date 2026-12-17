output "distribution_id" {
  description = "ID of the CloudFront distribution. The deploy workflow invalidates it."
  value       = aws_cloudfront_distribution.web.id
}

output "distribution_arn" {
  description = "ARN of the CloudFront distribution."
  value       = aws_cloudfront_distribution.web.arn
}

output "distribution_domain_name" {
  description = "Default cloudfront.net domain name of the distribution."
  value       = aws_cloudfront_distribution.web.domain_name
}

output "app_origin" {
  description = "Origin the browser loads the app from (https://<domain>). Feed this to the API CORS allowed-origin variable."
  value       = local.app_origin
}

output "web_bucket_name" {
  description = "Name of the private web bucket. The deploy workflow uploads the frontend build here."
  value       = aws_s3_bucket.web.id
}

output "web_bucket_arn" {
  description = "ARN of the private web bucket."
  value       = aws_s3_bucket.web.arn
}

output "kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the web bucket. The deploy role needs kms:GenerateDataKey on it."
  value       = aws_kms_key.web.arn
}

output "web_acl_arn" {
  description = "ARN of the CloudFront-scope web ACL."
  value       = aws_wafv2_web_acl.web.arn
}
