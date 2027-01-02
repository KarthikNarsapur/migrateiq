data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name_prefix = "${var.project_prefix}-dev"

  # Created by hand in infra/bootstrap (scan_role_name local in scan_role.tf).
  scan_role_name = "${var.project_prefix}-guardduty-scan-dev"

  # Also created there (account_reader_role.tf).
  account_reader_role_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_prefix}-account-reader-dev"

  # Built here, not read from the web module, because the storage module's log
  # bucket policy must name the bucket and the web module needs the log bucket.
  web_bucket_name = "${local.name_prefix}-web-${data.aws_caller_identity.current.account_id}-${var.aws_region}"

  # Browser-facing origins for the web app's CSP connect-src (T1-5). Built from
  # variables and the API module, never from module.auth or module.web, so the
  # web module does not depend on modules that depend on it.
  #
  # The managed login prefix is global across AWS, so it carries a short hash of
  # the account ID: unique per account, and the account ID itself is never in
  # code. Hex digits cannot spell "aws", "amazon" or "cognito", which Cognito
  # forbids in a prefix; the auth module validates the whole prefix.
  # (coalesce() would also skip "", so the off switch is an explicit null test.)
  cognito_domain_prefix = var.cognito_domain_prefix == null ? "${local.name_prefix}-${substr(sha256(data.aws_caller_identity.current.account_id), 0, 8)}" : var.cognito_domain_prefix
  managed_login_enabled = local.cognito_domain_prefix != ""
  cognito_origin        = local.managed_login_enabled ? "https://${local.cognito_domain_prefix}.auth.${var.aws_region}.amazoncognito.com" : ""
  api_origin            = try(regex("^https://[a-z0-9.-]+", module.api[0].api_invoke_url), "")
  upload_origin         = "https://${module.storage.upload_bucket_name}.s3.${var.aws_region}.amazonaws.com"

  # Where the app is served from. An explicit web_app_origin (Cloudflare Pages)
  # wins; otherwise the CloudFront origin, which is "" while enable_cloudfront
  # is false. Both conditions below are known at plan time, so the gated
  # resources never wait on an unknown value.
  web_origin_known = var.web_app_origin != "" || var.enable_cloudfront
  web_app_origin   = var.web_app_origin != "" ? var.web_app_origin : module.web.app_origin

  # The API cannot take module.web.app_origin: the web CSP takes the API
  # origin, and the API's gateway responses take this value. An explicit
  # origin has no such cycle; the CloudFront path falls back to the value the
  # workflow read from state.
  api_allowed_origin = var.web_app_origin != "" ? var.web_app_origin : var.allowed_origin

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

  # Managed login for the web app (T1-5): authorization code flow with PKCE,
  # on by default (bootstrap grants cognito-idp:*UserPoolDomain). The callback
  # and logout URLs come from the app origin (web_app_origin, or the web
  # module's CloudFront origin). With no origin yet, OAuth stays off. No cycle: the
  # web module takes nothing from this module (its cognito_origin is built from
  # local.cognito_domain_prefix), and the API module takes only the pool ARN,
  # not the client, so the client can wait for the distribution.
  domain_prefix = local.cognito_domain_prefix
  callback_urls = local.managed_login_enabled && local.web_origin_known ? ["${local.web_app_origin}/auth/callback"] : []
  logout_urls   = local.managed_login_enabled && local.web_origin_known ? ["${local.web_app_origin}/"] : []

  # Self sign-up (docs/self-signup.md): each sign-up becomes its own tenant,
  # assigned by the Pre Token Generation trigger. It needs the Lambda package,
  # so without lambda_artifact_bucket (first bootstrap, before the packaging
  # workflow has run) the pool stays admin-create-only, the safe state.
  enable_self_signup       = var.enable_self_signup && var.lambda_artifact_bucket != ""
  permissions_boundary_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:policy/${var.project_prefix}-permissions-boundary"
  lambda_artifact_bucket   = var.lambda_artifact_bucket
  lambda_artifact_key      = var.lambda_artifact_key
  lambda_artifact_version  = var.lambda_artifact_version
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

  # A string and not a data source, because the pipeline may not read the role.
  account_reader_role_arn = local.account_reader_role_arn

  user_pool_arn       = module.auth.user_pool_arn
  table_name          = module.data.table_name
  table_arn           = module.data.table_arn
  table_kms_key_arn   = module.data.kms_key_arn
  upload_bucket_name  = module.storage.upload_bucket_name
  reports_bucket_name = module.storage.reports_bucket_name
  data_kms_key_arn    = module.storage.kms_key_arn

  allowed_origin          = local.api_allowed_origin
  lambda_artifact_bucket  = var.lambda_artifact_bucket
  lambda_artifact_key     = var.lambda_artifact_key
  lambda_artifact_version = var.lambda_artifact_version

  retention_days          = local.retention_days
  pending_max_age_minutes = local.pending_max_age_minutes

  # The queue is consumed only with the event source mapping (batch size 1,
  # ReportBatchItemFailures, maximum concurrency and the queue's 6x visibility
  # timeout and redrive come from the module defaults).
  enable_worker_event_source_mapping = var.enable_worker_event_source_mapping

  # Still at the module defaults: reserved concurrency (a reservation can fail
  # on an account whose concurrency quota is low, and the mapping's maximum
  # concurrency already bounds the worker), KMS on log groups and the usage plan.
}

module "alarms" {
  source = "../../modules/alarms"

  name_prefix = local.name_prefix

  # alarm_email comes from the ALARM_EMAIL secret in the deploy's plan step
  # (TF_VAR_alarm_email, sensitive); it is never committed or printed.
  alarm_email = var.alarm_email

  user_pool_id        = module.auth.user_pool_id
  user_pool_client_id = module.auth.user_pool_client_id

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

  # Off until AWS verifies the account. It also gates the web bucket, its KMS
  # key and the CloudFront web ACL, which cost money and protect nothing while
  # the app is on Cloudflare Pages.
  enable_cloudfront = var.enable_cloudfront

  # The browser posts pre-signed uploads to the uploads bucket's regional
  # endpoint, calls the API, and exchanges the sign-in code at the Cognito
  # managed login domain. Each is added to connect-src only when it exists.
  upload_origin  = local.upload_origin
  api_origin     = local.api_origin
  cognito_origin = local.cognito_origin

  # aws_s3_bucket_logging.site needs the log bucket policy, which is in the
  # storage module and is not reachable through log_bucket_name alone.
  depends_on = [module.storage]

  # custom_domain and acm_certificate_arn stay empty: the MVP uses the default
  # cloudfront.net domain (or Cloudflare Pages on pages.dev, see web_app_origin).
}

# CORS on the uploads bucket so the app can post the pre-signed form and read
# S3's answer. Only the app origin, only POST, no credentials. Declared here
# rather than in the storage module because it needs the web module's origin
# and the web module already depends on the storage module.
# On by default; the apply role holds s3:PutBucketCORS on the uploads bucket.
resource "aws_s3_bucket_cors_configuration" "uploads" {
  count = var.enable_upload_cors && local.web_origin_known ? 1 : 0

  bucket = module.storage.upload_bucket_name

  # No allowed_headers: a fetch of a FormData POST with no custom headers is a
  # CORS "simple request", so the browser sends no preflight and no header
  # needs allowing. No expose_headers: the app reads only the status code.
  cors_rule {
    allowed_methods = ["POST"]
    allowed_origins = [local.web_app_origin]
    max_age_seconds = 600
  }
}
