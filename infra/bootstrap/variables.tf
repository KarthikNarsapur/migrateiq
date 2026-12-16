variable "github_oidc_sub_prefix" {
  description = "Immutable OIDC subject prefix of the repository, in the form repo:<owner>@<owner id>/<repo>@<repo id>. Read it with: gh api repos/<owner>/<repo>/actions/oidc/customization/sub. The role trust policies append the event suffix to this value."
  type        = string

  validation {
    condition     = can(regex("^repo:[A-Za-z0-9-]+@[0-9]+/[A-Za-z0-9._-]+@[0-9]+$", var.github_oidc_sub_prefix))
    error_message = "github_oidc_sub_prefix must look like repo:<owner>@<owner id>/<repo>@<repo id>, with no wildcards."
  }
}

variable "github_owner" {
  description = "GitHub user or organisation that owns the repository. Used in role descriptions only; trust is decided by github_oidc_sub_prefix."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$", var.github_owner))
    error_message = "github_owner must be a valid GitHub user or organisation name (letters, digits and hyphens; no wildcards)."
  }
}

variable "github_repo" {
  description = "GitHub repository name, without the owner. Used in role descriptions only; trust is decided by github_oidc_sub_prefix."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]{1,100}$", var.github_repo))
    error_message = "github_repo must be a valid GitHub repository name (letters, digits, dot, underscore, hyphen; no wildcards)."
  }
}

variable "aws_region" {
  description = "Region for the state bucket, its KMS key and the log bucket."
  type        = string
  default     = "ap-south-1"
}

variable "project_prefix" {
  description = "Prefix for every resource name. IAM permissions for the GitHub roles are scoped to this prefix."
  type        = string
  default     = "migrateiq"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.project_prefix))
    error_message = "project_prefix must be 3-21 characters: lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "state_admin_principal_arns" {
  description = "IAM role or user ARNs (not assumed-role session ARNs) of the humans allowed to read and write state through the state KMS key, for example the role used for the one-time bootstrap apply."
  type        = list(string)

  validation {
    condition     = length(var.state_admin_principal_arns) > 0 && alltrue([for arn in var.state_admin_principal_arns : can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:(role|user)/.+$", arn))])
    error_message = "Provide at least one IAM role or user ARN."
  }
}

variable "uploads_kms_key_arn" {
  description = "ARN of the dev data KMS key that encrypts the uploads bucket (the kms_key_arn output of infra/envs/dev). The scan role may use only this key. Pass it with -var; do not commit it."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]{12}:key/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.uploads_kms_key_arn))
    error_message = "Provide the full ARN of a KMS key (arn:aws:kms:<region>:<account>:key/<key id>), not an alias."
  }
}

variable "tags" {
  description = "Extra tags applied to all resources."
  type        = map(string)
  default     = {}
}
