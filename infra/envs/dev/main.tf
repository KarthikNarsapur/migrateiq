data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name_prefix = "${var.project_prefix}-dev"

  # Created by hand in infra/bootstrap (scan_role_name local in scan_role.tf).
  scan_role_name = "${var.project_prefix}-guardduty-scan-dev"

  # Built here, not read from the web module, because the storage module's log
  # bucket policy must name the bucket and the web module needs the log bucket.
  web_bucket_name = "${local.name_prefix}-web-${data.aws_caller_identity.current.account_id}-${var.aws_region}"

  # Built here for the same reason: the log bucket policy must name it.
  artifact_bucket_name = "${local.name_prefix}-artifacts-${data.aws_caller_identity.current.account_id}-${var.aws_region}"

  # Days an assessment is kept. Pending CloudThat confirmation (a business
  # decision). One value feeds both the application (RETENTION_DAYS, DynamoDB
  # TTL) and the results/ lifecycle backstop, so the two cannot drift.
  retention_days = 30

  # Minutes an assessment may wait (UPLOAD_PENDING, then again QUEUED) before
  # it is marked EXPIRED. The storage module's incoming/ expiry must stay at
  # least twice this; tests/test_infra_storage_static.py checks it.
  pending_max_age_minutes = 60
}

module "auth" {
  source = "../../modules/auth"

  name_prefix = local.name_prefix
}

module "storage" {
  source = "../../modules/storage"

  name_prefix = local.name_prefix

  scan_role_name = local.scan_role_name

  results_retention_days = local.retention_days

  extra_log_source_bucket_arns = {
    web       = "arn:${data.aws_partition.current.partition}:s3:::${local.web_bucket_name}"
    artifacts = "arn:${data.aws_partition.current.partition}:s3:::${local.artifact_bucket_name}"
  }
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

  alarm_topic_arn = module.alarms.topic_arn

  # Ordering: the module already depends on module.storage through
  # upload_bucket_name, so the uploads bucket policy exists before the plan.
  # Bootstrap (the scan role) must be applied by hand first; Terraform cannot
  # express that, the runbook states it.
}

# Lambda package bucket. The deploy workflow (.github/workflows/deploy-dev.yml)
# applies this module first (-target), uploads the zip, then applies the whole
# stack with lambda_artifact_bucket, lambda_artifact_key and
# lambda_artifact_version passed as -var values. They are never committed.
module "artifacts" {
  source = "../../modules/artifacts"

  name_prefix     = local.name_prefix
  bucket_name     = local.artifact_bucket_name
  log_bucket_name = module.storage.log_bucket_name

  # aws_s3_bucket_logging needs the log bucket policy, which is in the storage
  # module and is not reachable through log_bucket_name alone.
  depends_on = [module.storage]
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

  retention_days          = local.retention_days
  pending_max_age_minutes = local.pending_max_age_minutes

  # Left at the module defaults until bootstrap allows them: reserved
  # concurrency, KMS on log groups, the usage plan and the worker mapping.
}

module "alarms" {
  source = "../../modules/alarms"

  name_prefix = local.name_prefix

  # alarm_email arrives at apply time (TF_VAR_alarm_email); it is never committed.
  alarm_email = var.alarm_email

  # The API module is count-gated; these alarms exist only while it does.
  api_enabled    = length(module.api) > 0
  api_stage_name = try(module.api[0].api_stage_name, "unused")
  function_names = try(module.api[0].function_names, {})

  api_access_log_group_name = try(module.api[0].access_log_group_name, "")
  function_log_group_names  = try(module.api[0].function_log_group_names, {})
}

module "web" {
  source = "../../modules/web"

  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }

  name_prefix     = local.name_prefix
  bucket_name     = local.web_bucket_name
  log_bucket_name = module.storage.log_bucket_name

  # Browser PUTs of pre-signed uploads go to the uploads bucket's regional endpoint.
  upload_origin = "https://${module.storage.upload_bucket_name}.s3.${var.aws_region}.amazonaws.com"

  # aws_s3_bucket_logging.web needs the log bucket policy, which is in the
  # storage module and is not reachable through log_bucket_name alone.
  depends_on = [module.storage]

  # api_origin and cognito_origin are set when the API exists (T2-3) and the
  # frontend needs them (T1-5). custom_domain and acm_certificate_arn stay
  # empty: the MVP uses the default cloudfront.net domain.
}
