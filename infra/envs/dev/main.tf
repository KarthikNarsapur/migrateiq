data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name_prefix = "${var.project_prefix}-dev"

  # Created by hand in infra/bootstrap (scan_role_name local in scan_role.tf).
  scan_role_name = "${var.project_prefix}-guardduty-scan-dev"
}

module "auth" {
  source = "../../modules/auth"

  name_prefix = local.name_prefix
}

module "storage" {
  source = "../../modules/storage"

  name_prefix = local.name_prefix

  scan_role_name = local.scan_role_name
}

module "data" {
  source = "../../modules/data"

  name_prefix = local.name_prefix
}

module "scan" {
  source = "../../modules/scan"

  name_prefix         = local.name_prefix
  uploads_bucket_name = module.storage.upload_bucket_name
  scan_role_arn       = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:role/${local.scan_role_name}"

  # The apply role may create a protection plan only with these tags.
  required_tags = {
    Project     = var.project_prefix
    Environment = "dev"
  }

  # alarm_topic_arn is set when the SNS topic exists (T2-6).

  # Ordering: the module already depends on module.storage through
  # upload_bucket_name, so the uploads bucket policy exists before the plan.
  # Bootstrap (the scan role) must be applied by hand first; Terraform cannot
  # express that, the runbook states it.
}
