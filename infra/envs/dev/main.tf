locals {
  name_prefix = "${var.project_prefix}-dev"
}

module "auth" {
  source = "../../modules/auth"

  name_prefix = local.name_prefix
}

module "storage" {
  source = "../../modules/storage"

  name_prefix = local.name_prefix

  # Created by hand in infra/bootstrap (scan_role_name local in scan_role.tf).
  # Change both together.
  scan_role_name = "${var.project_prefix}-guardduty-scan-dev"
}

module "data" {
  source = "../../modules/data"

  name_prefix = local.name_prefix
}
