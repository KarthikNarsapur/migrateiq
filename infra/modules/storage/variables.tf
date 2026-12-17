variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase, end in -dev and be at most 20 characters so bucket names stay within 63 characters."
  }
}

variable "uploads_expiration_days" {
  description = "Days after which uploaded files expire."
  type        = number
  default     = 30
}

variable "uploads_noncurrent_expiration_days" {
  description = "Days after which noncurrent versions of uploaded files expire."
  type        = number
  default     = 7
}

variable "reports_expiration_days" {
  description = "Days after which generated reports expire."
  type        = number
  default     = 90
}

variable "reports_noncurrent_expiration_days" {
  description = "Days after which noncurrent versions of reports expire."
  type        = number
  default     = 30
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
