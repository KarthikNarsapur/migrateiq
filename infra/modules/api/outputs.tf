output "api_invoke_url" {
  description = "Invoke URL of the API stage. No trailing slash."
  value       = aws_api_gateway_stage.this.invoke_url
}

output "api_id" {
  description = "ID of the REST API."
  value       = aws_api_gateway_rest_api.this.id
}

output "api_stage_name" {
  description = "Name of the API stage."
  value       = aws_api_gateway_stage.this.stage_name
}

output "usage_plan_id" {
  description = "ID of the usage plan, or null when create_usage_plan is false."
  value       = one(aws_api_gateway_usage_plan.this[*].id)
}

output "web_acl_arn" {
  description = "ARN of the regional web ACL on the API stage."
  value       = aws_wafv2_web_acl.api.arn
}

output "queue_url" {
  description = "URL of the assessment work queue."
  value       = aws_sqs_queue.work.url
}

output "queue_arn" {
  description = "ARN of the assessment work queue."
  value       = aws_sqs_queue.work.arn
}

output "dead_letter_queue_url" {
  description = "URL of the dead-letter queue."
  value       = aws_sqs_queue.dlq.url
}

output "queue_kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the queues."
  value       = aws_kms_key.queue.arn
}

output "function_names" {
  description = "Function names by key, for the deploy workflow."
  value       = merge(local.function_names, local.account_function_names)
}

output "function_role_arns" {
  description = "Execution role ARN by function key."
  value       = { for key, role in aws_iam_role.function : key => role.arn }
}

output "access_log_group_name" {
  description = "Name of the API access log group, so metric filters depend on the group."
  value       = aws_cloudwatch_log_group.api_access.name
}

output "function_log_group_names" {
  description = "Function log group names by function key, so metric filters depend on the groups."
  value       = { for k, g in merge(aws_cloudwatch_log_group.function, aws_cloudwatch_log_group.account) : k => g.name }
}
