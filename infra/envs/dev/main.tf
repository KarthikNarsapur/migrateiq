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
}

module "data" {
  source = "../../modules/data"

  name_prefix = local.name_prefix
}
