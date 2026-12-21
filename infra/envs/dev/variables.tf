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
  description = "Fallback for the API CORS origin when web_app_origin is empty: the deploy workflow passes the CloudFront origin it read from state (the module output cannot be wired in without a dependency cycle). Empty means CORS is off. Prefer web_app_origin."
  type        = string
  default     = ""
}

variable "enable_cloudfront" {
  description = "Create the CloudFront distribution for the web app and everything only it uses (module.web: the web bucket, its KMS key and the CloudFront-scope web ACL). Off until AWS has verified the account; the app is then served from the origin in web_app_origin (Cloudflare Pages, docs/web-hosting.md) and those resources do not exist. Only the free origin access control and response headers policy exist either way."
  type        = bool
  default     = false
}

variable "web_app_origin" {
  description = "Origin the browser loads the app from, for example https://<project>.pages.dev. Empty or exactly https://<lowercase host>, no path, port, wildcard or trailing slash. When set it feeds the Cognito callback and logout URLs, the API CORS allowed origin, the uploads bucket CORS rule and frontend_build_env. When empty and enable_cloudfront is true the CloudFront origin is used for all of them except the API CORS origin (allowed_origin, a dependency cycle otherwise)."
  type        = string
  default     = ""

  validation {
    condition     = var.web_app_origin == "" || can(regex("^https://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", var.web_app_origin))
    error_message = "web_app_origin must be empty or an https origin on a lowercase host name: no path, port, wildcard or trailing slash."
  }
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
  description = "Address that receives alarm notifications. Empty creates no subscription. Personal data: the deploy workflow supplies it from the GitHub secret ALARM_EMAIL (TF_VAR_alarm_email), never commit it. A person confirms the subscription from the email SNS sends."
  type        = string
  default     = ""
  sensitive   = true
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

variable "enable_self_signup" {
  description = "Let customers sign themselves up; each becomes its own tenant (Cognito Pre Token Generation trigger, docs/self-signup.md). Takes effect only once the Lambda package exists (lambda_artifact_bucket is set); until then the pool stays admin-create-only."
  type        = bool
  default     = true
}
