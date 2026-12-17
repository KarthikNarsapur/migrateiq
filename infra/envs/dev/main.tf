data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name_prefix = "${var.project_prefix}-dev"

  # Created by hand in infra/bootstrap (scan_role_name local in scan_role.tf).
  scan_role_name = "${var.project_prefix}-guardduty-scan-dev"

  # Built here, not read from the web module, because the storage module's log
  # bucket policy must name the bucket and the web module needs the log bucket.
  web_bucket_name = "${local.name_prefix}-web-${data.aws_caller_identity.current.account_id}-${var.aws_region}"
}

module "auth" {
  source = "../../modules/auth"

  name_prefix = local.name_prefix
}

module "storage" {
  source = "../../modules/storage"

  name_prefix = local.name_prefix

  scan_role_name = local.scan_role_name

  extra_log_source_bucket_arns = {
    web = "arn:${data.aws_partition.current.partition}:s3:::${local.web_bucket_name}"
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

  # alarm_topic_arn is set when the SNS topic exists (T2-6).

  # Ordering: the module already depends on module.storage through
  # upload_bucket_name, so the uploads bucket policy exists before the plan.
  # Bootstrap (the scan role) must be applied by hand first; Terraform cannot
  # express that, the runbook states it.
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
