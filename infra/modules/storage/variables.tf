variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase, end in -dev and be at most 20 characters so bucket names stay within 63 characters."
  }
}

# Retention values below are pending CloudThat confirmation (a business
# decision). The defaults match what the application uses today.

variable "uploads_incoming_expiration_days" {
  description = "Days after which an upload under incoming/ expires, processed or abandoned. Pending CloudThat confirmation. The worker needs an upload only while its assessment is pending (PENDING_MAX_AGE_MINUTES, 60 by default, or a day after a connected account was read), so any whole number of days is far above that; the lower bound of 5 also keeps uploads past the work queue's 4-day message retention."
  type        = number
  default     = 7

  validation {
    condition     = var.uploads_incoming_expiration_days >= 5 && var.uploads_incoming_expiration_days <= var.uploads_expiration_days
    error_message = "uploads_incoming_expiration_days must be at least 5 and at most uploads_expiration_days."
  }
}

variable "uploads_expiration_days" {
  description = "Days after which any object in the uploads bucket expires. A backstop for objects outside incoming/, such as GuardDuty's validation object; uploads under incoming/ expire sooner through uploads_incoming_expiration_days."
  type        = number
  default     = 30
}

variable "uploads_noncurrent_expiration_days" {
  description = "Days after which noncurrent versions of uploaded files expire. Pending CloudThat confirmation. A noncurrent upload version exists only after the lifecycle expires an upload or a client posts the same key again inside the 5-minute pre-signed window; the worker reads a pinned version within PENDING_MAX_AGE_MINUTES, so nothing needs one for longer than a day."
  type        = number
  default     = 1

  validation {
    condition     = var.uploads_noncurrent_expiration_days >= 1 && var.uploads_noncurrent_expiration_days <= 30
    error_message = "uploads_noncurrent_expiration_days must be between 1 and 30."
  }
}

variable "results_retention_days" {
  description = "Days the application keeps an assessment. Pending CloudThat confirmation. Must equal the api module's retention_days (RETENTION_DAYS, DynamoDB TTL); the dev stack passes one value to both."
  type        = number
  default     = 30

  validation {
    condition     = var.results_retention_days >= 1 && var.results_retention_days <= 3650
    error_message = "results_retention_days must be between 1 and 3650, the range the api module accepts."
  }
}

variable "results_expiry_margin_days" {
  description = "Days added to results_retention_days before results/ objects expire, so that DynamoDB TTL, which can take a few days to delete an expired item, normally removes the assessment first. The lifecycle rule then removes the orphaned result."
  type        = number
  default     = 7

  validation {
    condition     = var.results_expiry_margin_days >= 1 && var.results_retention_days + var.results_expiry_margin_days <= var.reports_expiration_days
    error_message = "results_expiry_margin_days must be at least 1, and results_retention_days plus the margin must not exceed reports_expiration_days."
  }
}

variable "reports_expiration_days" {
  description = "Days after which any object in the reports bucket expires. A backstop for objects outside results/; results expire sooner through results_retention_days plus results_expiry_margin_days."
  type        = number
  default     = 90
}

variable "reports_noncurrent_expiration_days" {
  description = "Days after which noncurrent versions of reports expire. Pending CloudThat confirmation. Relies on the write-once rule for results/: each attempt writes <uuid>.json, <uuid>.pdf and <uuid>.csv under a fresh random name and nothing overwrites them, so a noncurrent version only ever comes from lifecycle expiry and keeping it longer would only extend retention. Revisit if anything starts overwriting objects there."
  type        = number
  default     = 1

  validation {
    condition     = var.reports_noncurrent_expiration_days >= 1 && var.reports_noncurrent_expiration_days <= 30
    error_message = "reports_noncurrent_expiration_days must be between 1 and 30."
  }
}

variable "logs_expiration_days" {
  description = "Days after which access logs expire."
  type        = number
  default     = 365
}

variable "logs_noncurrent_expiration_days" {
  description = "Days after which noncurrent versions of access logs expire."
  type        = number
  default     = 30
}

variable "scan_role_name" {
  description = "Name of the IAM role that GuardDuty Malware Protection for S3 assumes to scan the uploads bucket. It is created by hand in infra/bootstrap (the scan_role_name local there) and must match it. The uploads bucket policy exempts this role, and its GuardDutyMalwareProtection session, from the encryption denies and lets only it write the scan-result tag."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9+=,.@_-]{1,64}$", var.scan_role_name))
    error_message = "scan_role_name must be a plain IAM role name of 1 to 64 characters, without a path."
  }
}

variable "extra_log_source_bucket_arns" {
  description = "Other buckets that may write access logs here, as a map of log prefix to bucket ARN, for example { web = \"arn:aws:s3:::name\" }. The bucket is built by another module, so its ARN is passed as a computed string and the bucket need not exist yet."
  type        = map(string)
  default     = {}
}
