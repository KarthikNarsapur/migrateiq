output "topic_arn" {
  description = "ARN of the alarm notification topic. Pass it to modules that take an alarm_topic_arn."
  value       = aws_sns_topic.alarms.arn
}

output "kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the topic."
  value       = aws_kms_key.alarms.arn
}

output "alarm_names" {
  description = "Names of the alarms this module created."
  value = concat(
    [for a in aws_cloudwatch_metric_alarm.api_5xx : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.api_requests : a.alarm_name],
    [
      aws_cloudwatch_metric_alarm.sign_ups.alarm_name,
      aws_cloudwatch_metric_alarm.sign_in_failures.alarm_name,
      aws_cloudwatch_metric_alarm.sign_in_risk.alarm_name,
    ],
    [for a in aws_cloudwatch_metric_alarm.api_throttled : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.waf_rate_limit : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.dlq : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.lambda_errors : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.lambda_throttles : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.tenant_isolation : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.object_version_unavailable : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.assessment_rejected : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.connection_refused : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.price_snapshot_expiring : a.alarm_name],
    [for a in aws_cloudwatch_metric_alarm.price_snapshot_refused : a.alarm_name],
  )
}

output "email_subscription_pending" {
  description = "True when an email subscription was created. A person must still confirm it; until then no email is delivered."
  value       = length(aws_sns_topic_subscription.email) > 0
}
