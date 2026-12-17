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
  description = "Exact redirect URIs the web app may receive the authorization code on. Empty leaves OAuth off (SRP only)."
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
