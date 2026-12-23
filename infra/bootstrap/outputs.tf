output "state_bucket_name" {
  description = "Name of the Terraform state bucket."
  value       = aws_s3_bucket.state.id
}

output "state_kms_key_arn" {
  description = "ARN of the KMS key that encrypts Terraform state."
  value       = aws_kms_key.state.arn
}

output "log_bucket_name" {
  description = "Name of the S3 access log bucket."
  value       = aws_s3_bucket.logs.id
}

output "oidc_provider_arn" {
  description = "ARN of the GitHub OIDC identity provider."
  value       = aws_iam_openid_connect_provider.github.arn
}

output "plan_role_arn" {
  description = "Role assumed by pull request plan jobs."
  value       = aws_iam_role.plan.arn
}

output "apply_role_arn" {
  description = "Role assumed by apply jobs on the main branch."
  value       = aws_iam_role.apply.arn
}

output "permissions_boundary_arn" {
  description = "Permissions boundary required on every role the apply role creates."
  value       = aws_iam_policy.boundary.arn
}

output "account_reader_role_arn" {
  description = "Role of the functions that sign in to connected customer accounts. Customers' roles trust exactly this ARN."
  value       = aws_iam_role.account_reader.arn
}
