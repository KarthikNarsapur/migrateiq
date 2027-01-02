variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev. Every name must match migrateiq-dev-* because that is all the apply role may create."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase, end in -dev and be at most 20 characters."
  }
}

variable "permissions_boundary_arn" {
  description = "ARN of the project permissions boundary policy. Every IAM role in this module carries it (CLAUDE.md rule 3)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:policy/[A-Za-z0-9+=,.@_-]+$", var.permissions_boundary_arn))
    error_message = "permissions_boundary_arn must be an IAM policy ARN."
  }
}

variable "account_reader_role_arn" {
  description = "ARN of the role that signs in to connected customer accounts. infra/bootstrap creates it; the apply role may pass it to Lambda and may not change it."
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/migrateiq-account-reader-[a-z0-9-]+$", var.account_reader_role_arn))
    error_message = "account_reader_role_arn must be the ARN of an account reader role."
  }
}

variable "user_pool_arn" {
  description = "ARN of the Cognito user pool the authorizer validates ID tokens against."
  type        = string
}

variable "table_name" {
  description = "Name of the application DynamoDB table."
  type        = string
}

variable "table_arn" {
  description = "ARN of the application DynamoDB table."
  type        = string
}

variable "table_kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the application table."
  type        = string
}

variable "upload_bucket_name" {
  description = "Name of the uploads bucket (incoming/ holds scanned uploads)."
  type        = string
}

variable "reports_bucket_name" {
  description = "Name of the reports bucket (results/ holds assessment results)."
  type        = string
}

variable "data_kms_key_arn" {
  description = "ARN of the customer managed key that encrypts the data buckets."
  type        = string
}

variable "allowed_origin" {
  description = "The one origin allowed by CORS, for example https://app.example.com. Empty (the default) means CORS is off: no OPTIONS methods exist and the functions get a placeholder origin that no browser can match."
  type        = string
  default     = ""

  validation {
    condition     = var.allowed_origin == "" || can(regex("^https://[a-z0-9][a-z0-9.-]*[a-z0-9](:[0-9]{1,5})?$", var.allowed_origin))
    error_message = "allowed_origin must be empty or one exact https origin: no wildcard, no path."
  }
}

# --- Lambda code ------------------------------------------------------------

variable "lambda_artifact_bucket" {
  description = "Name of the S3 bucket that holds the Lambda package. The packaging workflow (T2-4) creates and fills it; this module does not."
  type        = string
}

variable "lambda_artifact_key" {
  description = "Object key of the Lambda package zip in lambda_artifact_bucket."
  type        = string
}

variable "lambda_artifact_version" {
  description = "S3 object version ID of the package, so a deploy changes only when the package does. Null uses the latest version."
  type        = string
  default     = null
}

variable "retention_days" {
  description = "Days an assessment's data is kept (DynamoDB TTL). Passed to the functions as RETENTION_DAYS. Conservative default; the real value is a CloudThat business decision."
  type        = number
  default     = 30

  validation {
    condition     = var.retention_days >= 1 && var.retention_days <= 3650
    error_message = "retention_days must be between 1 and 3650."
  }
}

variable "pending_max_age_minutes" {
  description = "Age in minutes after which an assessment still waiting is marked EXPIRED. Passed to the functions as PENDING_MAX_AGE_MINUTES. At least 30, because reading a connected account takes up to 15."
  type        = number
  default     = 60

  validation {
    condition     = var.pending_max_age_minutes >= 30 && var.pending_max_age_minutes <= 10080
    error_message = "pending_max_age_minutes must be between 30 and 10080."
  }
}

variable "reserved_concurrency" {
  description = "Reserved concurrency per function key (upload_url, assessment_start, assessment_get, assessment_list, assessment_delete, assessment_worker, report_url, connections). Empty by default (no function reserves any). The apply role may set it on dev functions (lambda:PutFunctionConcurrency in infra/bootstrap/apply_deploy.tf). Stage throttling and the worker mapping's maximum_concurrency bound load meanwhile."
  type        = map(number)
  default     = {}
}

# --- Logging ----------------------------------------------------------------

variable "log_retention_days" {
  description = "Retention of the API access log group and the function log groups. One year, as Checkov expects."
  type        = number
  default     = 365

  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.log_retention_days)
    error_message = "log_retention_days must be a value CloudWatch Logs supports."
  }
}

variable "logs_kms_key_arn" {
  description = "ARN of a customer managed key for the log groups. Empty by default: log groups are then encrypted with the CloudWatch Logs service key. The apply role may associate a key with dev log groups (logs:AssociateKmsKey in infra/bootstrap/apply_deploy.tf); the key's own policy must also allow the CloudWatch Logs service."
  type        = string
  default     = ""
}

# --- API --------------------------------------------------------------------

variable "stage_name" {
  description = "Name of the API stage."
  type        = string
  default     = "v1"

  validation {
    condition     = can(regex("^[a-z][a-z0-9_]{0,15}$", var.stage_name))
    error_message = "stage_name must be 1-16 lowercase letters, digits or underscores."
  }
}

variable "api_throttle_rate_limit" {
  description = "Steady-state requests per second allowed on each method of the stage, for all customers together. 50 is the full WAF rate of 15 addresses, and about 150 customers polling every 3 seconds. Higher costs more in an attack and can fill the account's Lambda concurrency."
  type        = number
  default     = 50
}

variable "api_throttle_burst_limit" {
  description = "Burst requests allowed on each method of the stage."
  type        = number
  default     = 100
}

variable "waf_rate_limit" {
  description = "Requests allowed per source IP in any 5 minute window before the WAF blocks it. A customer who waits for a result sends about 60, so 1000 is an office of about 15 such people behind one address. AWS requires at least 10."
  type        = number
  default     = 1000

  validation {
    condition     = var.waf_rate_limit >= 10
    error_message = "waf_rate_limit must be at least 10."
  }
}

variable "create_usage_plan" {
  description = "Create the usage plan. Off by default. The apply role may manage usage plans (/usageplans in infra/bootstrap/apply_deploy.tf) but not /apikeys. Methods carry no API key, so the plan does not limit requests until per-tenant keys exist (docs/product-plan.md section 7)."
  type        = bool
  default     = false
}

variable "usage_plan_throttle_rate_limit" {
  description = "Requests per second in the usage plan."
  type        = number
  default     = 10
}

variable "usage_plan_throttle_burst_limit" {
  description = "Burst requests in the usage plan."
  type        = number
  default     = 20
}

variable "usage_plan_quota_limit" {
  description = "Requests per day in the usage plan."
  type        = number
  default     = 5000
}

# --- Queue and worker -------------------------------------------------------

variable "worker_timeout_seconds" {
  description = "Timeout of the queue worker function. The queue visibility timeout is six times this (AWS guidance for Lambda consumers), so it is always larger."
  type        = number
  default     = 300

  validation {
    condition     = var.worker_timeout_seconds >= 30 && var.worker_timeout_seconds <= 900
    error_message = "worker_timeout_seconds must be between 30 and 900."
  }
}

variable "worker_batch_size" {
  description = "Messages per worker invocation. Small, because each message is a whole workbook."
  type        = number
  default     = 1

  validation {
    condition     = var.worker_batch_size >= 1 && var.worker_batch_size <= 10
    error_message = "worker_batch_size must be between 1 and 10."
  }
}

variable "worker_max_concurrency" {
  description = "Maximum concurrent worker invocations from the queue (event source mapping scaling). AWS requires at least 2."
  type        = number
  default     = 5

  validation {
    condition     = var.worker_max_concurrency >= 2 && var.worker_max_concurrency <= 1000
    error_message = "worker_max_concurrency must be between 2 and 1000."
  }
}

variable "enable_worker_event_source_mapping" {
  description = "Connect the queues to the worker and to the two functions in reader.tf. Off by default in the module; infra/envs/dev turns it on. The apply role may create it (lambda:CreateEventSourceMapping in infra/bootstrap/apply_deploy.tf). Without it the queue is not consumed."
  type        = bool
  default     = false
}

variable "queue_max_receive_count" {
  description = "Receives of one message before it moves to the dead-letter queue. Also passed to the functions as QUEUE_MAX_RECEIVES: the worker marks an assessment FAILED on its last delivery, so the two must be equal."
  type        = number
  default     = 3

  validation {
    condition     = var.queue_max_receive_count >= 1 && var.queue_max_receive_count <= 10
    error_message = "queue_max_receive_count must be between 1 and 10."
  }
}

variable "queue_message_retention_seconds" {
  description = "How long the work queue keeps a message (4 days)."
  type        = number
  default     = 345600
}

variable "dlq_message_retention_seconds" {
  description = "How long the dead-letter queue keeps a message (14 days)."
  type        = number
  default     = 1209600
}
