variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase, end in -dev and be at most 20 characters so bucket names stay within 63 characters."
  }
}

variable "bucket_name" {
  description = "Name of the artifact bucket. The calling stack builds it (it is also the source of the log delivery permission in the storage module's log bucket policy)."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]{2,62}$", var.bucket_name))
    error_message = "bucket_name must be a valid S3 bucket name."
  }
}

variable "log_bucket_name" {
  description = "Name of the S3 access log bucket (storage module). Server access logs for this bucket go to the artifacts/ prefix."
  type        = string
}

variable "expiration_days" {
  description = "Days after which a package object expires. Lambda copies the code when a function is created or updated, so an old object is not needed to keep a function running."
  type        = number
  default     = 90
}

variable "noncurrent_expiration_days" {
  description = "Days after which noncurrent versions of a package object expire."
  type        = number
  default     = 30
}
