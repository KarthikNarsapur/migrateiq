output "table_name" {
  description = "Name of the application DynamoDB table."
  value       = aws_dynamodb_table.app.name
}

output "table_arn" {
  description = "ARN of the application DynamoDB table."
  value       = aws_dynamodb_table.app.arn
}

output "kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the application table."
  value       = aws_kms_key.db.arn
}
