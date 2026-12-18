output "user_pool_id" {
  description = "ID of the Cognito user pool."
  value       = aws_cognito_user_pool.this.id
}

output "user_pool_arn" {
  description = "ARN of the Cognito user pool."
  value       = aws_cognito_user_pool.this.arn
}

output "user_pool_client_id" {
  description = "ID of the web user pool client (no secret; SRP, plus the OAuth code flow when callback URLs are set)."
  value       = aws_cognito_user_pool_client.web.id
}

output "managed_login_origin" {
  description = "Origin of the Cognito managed login (https://<prefix>.auth.<region>.amazoncognito.com), or an empty string when no domain is created."
  value       = var.domain_prefix == "" ? "" : "https://${var.domain_prefix}.auth.${data.aws_region.current.region}.amazoncognito.com"
}
