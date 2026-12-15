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
