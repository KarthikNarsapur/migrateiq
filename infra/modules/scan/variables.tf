variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,24}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase and end in -dev."
  }
}

variable "uploads_bucket_name" {
  description = "Name of the uploads bucket that GuardDuty Malware Protection scans."
  type        = string
}

variable "scan_role_arn" {
  description = "ARN of the existing role GuardDuty assumes to scan (created by hand in infra/bootstrap). This module never creates it."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]+$", var.scan_role_arn))
    error_message = "scan_role_arn must be an IAM role ARN."
  }
}

variable "required_tags" {
  description = "Tags set on the protection plan. The apply role allows creating and managing a plan only when it carries Project=<prefix> and Environment=dev."
  type        = map(string)

  validation {
    condition     = contains(keys(var.required_tags), "Project") && lookup(var.required_tags, "Environment", "") == "dev"
    error_message = "required_tags must include Project and Environment=dev, which the apply role's scan policy requires."
  }
}

variable "alarm_topic_arn" {
  description = "SNS topic ARN notified when a scan alarm changes state. Empty until the alerting module exists; the alarms are still created and visible in CloudWatch."
  type        = string
  default     = ""
}
