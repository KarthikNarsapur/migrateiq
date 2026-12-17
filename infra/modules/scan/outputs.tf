output "protection_plan_id" {
  description = "ID of the GuardDuty malware protection plan."
  value       = aws_guardduty_malware_protection_plan.uploads.id
}

output "protection_plan_arn" {
  description = "ARN of the GuardDuty malware protection plan."
  value       = aws_guardduty_malware_protection_plan.uploads.arn
}

output "alarm_names" {
  description = "Names of the scan result alarms."
  value       = [for alarm in aws_cloudwatch_metric_alarm.scan : alarm.alarm_name]
}
