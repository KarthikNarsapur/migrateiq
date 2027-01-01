variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev. Every name must match migrateiq-dev-* because that is all the apply role may create."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,24}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase and end in -dev."
  }
}

variable "alarm_email" {
  description = "Address that receives alarm notifications. Empty (the default) creates no subscription. It is personal data: never commit it. The deploy workflow supplies it from the GitHub secret ALARM_EMAIL (TF_VAR_alarm_email). A person must confirm the subscription from the email SNS sends."
  type        = string
  default     = ""
  sensitive   = true

  validation {
    condition     = var.alarm_email == "" || can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alarm_email))
    error_message = "alarm_email must be empty or an email address."
  }
}

variable "user_pool_id" {
  description = "ID of the Cognito user pool whose sign-ups and sign-ins are watched."
  type        = string
}

variable "user_pool_client_id" {
  description = "ID of the web client of that pool."
  type        = string
}

variable "api_enabled" {
  description = "True when the API module exists. Turns on the API Gateway, queue, Lambda and tenant isolation alarms. A plain boolean so it is known at plan time."
  type        = bool
  default     = false
}

variable "api_stage_name" {
  description = "Name of the API stage. Used when api_enabled is true."
  type        = string
  default     = "v1"
}

variable "function_names" {
  description = "Lambda function names by key, from the api module. Used when api_enabled is true."
  type        = map(string)
  default     = {}
}

variable "api_access_log_group_name" {
  description = "Name of the API access log group, from the api module output. Passing the output makes Terraform create the group before the metric filter."
  type        = string
  default     = ""
}

variable "function_log_group_names" {
  description = "Function log group names by function key, from the api module output."
  type        = map(string)
  default     = {}
}

variable "enable_log_metric_filters" {
  description = "Create the CloudWatch Logs metric filters (tenant isolation violations, object version unavailable, assessment rejections, refused sign-ins to connected accounts, price snapshot expiring and refused, API 429 responses) and their alarms. They need logs:PutMetricFilter and logs:DescribeMetricFilters on the dev log groups in the apply role."
  type        = bool
  default     = true
}

variable "queue_alarm_enabled" {
  description = "Alarm on the dead-letter queue depth. Only meaningful when api_enabled is true."
  type        = bool
  default     = true
}
