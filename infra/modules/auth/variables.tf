variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase, end in -dev and be at most 20 characters."
  }
}

variable "access_token_validity_minutes" {
  description = "Lifetime of access tokens, in minutes."
  type        = number
  default     = 30

  validation {
    condition     = var.access_token_validity_minutes >= 5 && var.access_token_validity_minutes <= 60
    error_message = "access_token_validity_minutes must be between 5 and 60."
  }
}

variable "id_token_validity_minutes" {
  description = "Lifetime of ID tokens, in minutes."
  type        = number
  default     = 30

  validation {
    condition     = var.id_token_validity_minutes >= 5 && var.id_token_validity_minutes <= 60
    error_message = "id_token_validity_minutes must be between 5 and 60."
  }
}

variable "refresh_token_validity_days" {
  description = "Lifetime of refresh tokens, in days."
  type        = number
  default     = 1

  validation {
    condition     = var.refresh_token_validity_days >= 1 && var.refresh_token_validity_days <= 30
    error_message = "refresh_token_validity_days must be between 1 and 30."
  }
}

variable "password_minimum_length" {
  description = "Minimum password length."
  type        = number
  default     = 14

  validation {
    condition     = var.password_minimum_length >= 12 && var.password_minimum_length <= 99
    error_message = "password_minimum_length must be between 12 and 99."
  }
}

variable "password_history_size" {
  description = "Number of previous passwords a user cannot reuse. Requires the Plus tier."
  type        = number
  default     = 5

  validation {
    condition     = var.password_history_size >= 0 && var.password_history_size <= 24
    error_message = "password_history_size must be between 0 and 24."
  }
}

variable "domain_prefix" {
  description = "Prefix of the Cognito managed login domain (<prefix>.auth.<region>.amazoncognito.com). Empty creates no domain."
  type        = string
  default     = ""

  validation {
    condition     = var.domain_prefix == "" || (can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", var.domain_prefix)) && !can(regex("aws|amazon|cognito", var.domain_prefix)))
    error_message = "domain_prefix must be empty or 1-63 lowercase letters, digits and hyphens, and must not contain aws, amazon or cognito."
  }
}

variable "callback_urls" {
  description = "Exact redirect URIs the web app may receive the authorization code on. Empty leaves OAuth off, and then nobody can sign in."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for u in var.callback_urls : can(regex("^(https://[a-z0-9.-]+(:[0-9]+)?|http://localhost(:[0-9]+)?)/[A-Za-z0-9/_-]*$", u))])
    error_message = "callback_urls must be exact https URLs (http only for localhost) with no wildcard, query or fragment."
  }
}

variable "logout_urls" {
  description = "Exact URLs Cognito may send the browser to after sign-out."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for u in var.logout_urls : can(regex("^(https://[a-z0-9.-]+(:[0-9]+)?|http://localhost(:[0-9]+)?)/[A-Za-z0-9/_-]*$", u))])
    error_message = "logout_urls must be exact https URLs (http only for localhost) with no wildcard, query or fragment."
  }
}

# --- Self sign-up -------------------------------------------------------------

variable "enable_self_signup" {
  description = "Let customers create their own account. Each sign-up becomes its own tenant: a Pre Token Generation Lambda sets custom:tenant_id from the verified sub (never from anything the client sends). False keeps the pool admin-create-only, exactly as before. True requires the trigger Lambda inputs below, and the pool refuses to plan without them."
  type        = bool
  default     = false
}

variable "permissions_boundary_arn" {
  description = "ARN of the project permissions boundary policy, carried by the trigger Lambda's role (CLAUDE.md rule 3). Needed only with enable_self_signup."
  type        = string
  default     = ""

  validation {
    condition     = var.permissions_boundary_arn == "" || can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:policy/[A-Za-z0-9+=,.@_-]+$", var.permissions_boundary_arn))
    error_message = "permissions_boundary_arn must be empty or an IAM policy ARN."
  }
}

variable "lambda_artifact_bucket" {
  description = "S3 bucket that holds the Lambda package (the same zip the API functions use). Needed only with enable_self_signup."
  type        = string
  default     = ""
}

variable "lambda_artifact_key" {
  description = "Object key of the Lambda package zip. Needed only with enable_self_signup."
  type        = string
  default     = ""
}

variable "lambda_artifact_version" {
  description = "S3 object version ID of the package. Null uses the latest version."
  type        = string
  default     = null
}

variable "log_retention_days" {
  description = "Retention of the trigger Lambda's log group, in days. One year, as Checkov expects and as the API log groups."
  type        = number
  default     = 365

  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.log_retention_days)
    error_message = "log_retention_days must be a value CloudWatch Logs supports."
  }
}

variable "logs_kms_key_arn" {
  description = "ARN of a customer managed key for the trigger's log group. Empty by default: the log group is then encrypted with the CloudWatch Logs service key. The apply role may associate a key with dev log groups (logs:AssociateKmsKey in infra/bootstrap/apply_deploy.tf); the key's own policy must also allow the CloudWatch Logs service."
  type        = string
  default     = ""
}
