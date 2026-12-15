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
