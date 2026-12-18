variable "aws_region" {
  description = "Region for the dev environment."
  type        = string
  default     = "ap-south-1"
}

variable "project_prefix" {
  description = "Prefix for every resource name and the value of the Project tag."
  type        = string
  default     = "migrateiq"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.project_prefix))
    error_message = "project_prefix must be 3-21 characters: lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "tags" {
  description = "Extra tags applied to all resources."
  type        = map(string)
  default     = {}
}

variable "allowed_origin" {
  description = "The one origin allowed by CORS for the API, for example https://app.example.com. Empty means CORS is off."
  type        = string
  default     = ""
}

variable "lambda_artifact_bucket" {
  description = "S3 bucket that holds the Lambda package. Empty means the API module is not created yet; the packaging workflow (T2-4) sets it."
  type        = string
  default     = ""
}

variable "lambda_artifact_key" {
  description = "Object key of the Lambda package zip."
  type        = string
  default     = ""
}

variable "lambda_artifact_version" {
  description = "S3 object version ID of the Lambda package. Null uses the latest version."
  type        = string
  default     = null
}

variable "alarm_email" {
  description = "Address that receives alarm notifications. Empty creates no subscription. Personal data: supply it at apply time (TF_VAR_alarm_email), never commit it. A person confirms the subscription from the email SNS sends."
  type        = string
  default     = ""
}

variable "cognito_domain_prefix" {
  description = "Override for the prefix of the Cognito managed login domain. Null (the default) derives a globally unique prefix from the name prefix and a hash of the account ID; an empty string creates no domain and leaves the app client SRP-only."
  type        = string
  default     = null
}

variable "enable_upload_cors" {
  description = "Whether to put a CORS rule on the uploads bucket that lets the app origin POST pre-signed uploads (s3:PutBucketCORS, granted in bootstrap)."
  type        = bool
  default     = true
}

variable "enable_worker_event_source_mapping" {
  description = "Connect the work queue to the worker Lambda (lambda:CreateEventSourceMapping, granted in bootstrap). Without it no assessment is ever processed."
  type        = bool
  default     = true
}
