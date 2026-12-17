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

# The API stays out of the plan until the packaging workflow (T2-4) has put a
# Lambda zip in S3 and set lambda_artifact_bucket and lambda_artifact_key.
module "api" {
  count  = var.lambda_artifact_bucket == "" ? 0 : 1
  source = "../../modules/api"

  name_prefix = local.name_prefix

  # Created in infra/bootstrap (boundary_name local in boundary.tf). Built from
  # the prefix and the caller's account, never written out.
  permissions_boundary_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:policy/${var.project_prefix}-permissions-boundary"

  user_pool_arn       = module.auth.user_pool_arn
  table_name          = module.data.table_name
  table_arn           = module.data.table_arn
  table_kms_key_arn   = module.data.kms_key_arn
  upload_bucket_name  = module.storage.upload_bucket_name
  reports_bucket_name = module.storage.reports_bucket_name
  data_kms_key_arn    = module.storage.kms_key_arn

  allowed_origin          = var.allowed_origin
  lambda_artifact_bucket  = var.lambda_artifact_bucket
  lambda_artifact_key     = var.lambda_artifact_key
  lambda_artifact_version = var.lambda_artifact_version

  # Left at the module defaults until bootstrap allows them: reserved
  # concurrency, KMS on log groups, the usage plan and the worker mapping.
}
