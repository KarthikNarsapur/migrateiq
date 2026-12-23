# API module: REST API with a Cognito ID-token authorizer, WAF, the Lambda
# functions behind it (one least-privilege role each), the work queue with its
# worker, and the functions that read connected customer accounts.
#
# Files: api.tf (API Gateway), waf.tf, lambda.tf, iam.tf, queue.tf, reader.tf,
# logs.tf.
#
# Hard rules for this module (CLAUDE.md and infra/bootstrap):
# - Every aws_iam_role sets permissions_boundary (rule 3). The pipeline can
#   create only roles named migrateiq-dev-* that carry it, and can attach only
#   customer managed migrateiq-dev-* policies, so permissions are inline
#   (aws_iam_role_policy), never managed-policy attachments.
# - No "*" action in an Allow statement. A "*" resource needs a comment saying
#   why AWS requires it.
# - No account ID or key ARN is written in code: they arrive as variables or
#   data sources.
# - Lambda code comes from S3. This module does not create the artifact bucket.
# - Nothing here touches the account-level API Gateway CloudWatch role: it is
#   owned by infra/bootstrap (aws_api_gateway_account).

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region

  # Without an app origin CORS is off. The backend requires a valid https
  # origin in ALLOWED_ORIGIN, so a placeholder in the reserved .invalid TLD is
  # used; no browser origin can ever match it.
  cors_enabled     = var.allowed_origin != ""
  effective_origin = local.cors_enabled ? var.allowed_origin : "https://cors-disabled.invalid"

  upload_incoming_objects_arn = "arn:${local.partition}:s3:::${var.upload_bucket_name}/incoming/*"
  reports_results_objects_arn = "arn:${local.partition}:s3:::${var.reports_bucket_name}/results/*"

  # One entry per function. Keys are the handler module names in
  # backend/src/migrateiq/handlers.
  functions = {
    upload_url = {
      handler     = "migrateiq.handlers.upload_url.handler"
      memory_size = 1769
      timeout     = 10
      api         = true
      queue       = true
    }
    assessment_start = {
      handler     = "migrateiq.handlers.assessment_start.handler"
      memory_size = 1769
      timeout     = 25
      api         = true
      queue       = true
    }
    assessment_get = {
      handler     = "migrateiq.handlers.assessment_get.handler"
      memory_size = 1769
      timeout     = 10
      api         = true
      queue       = false
    }
    # Lists the tenant's assessments of the last 7 days (at most ten queries).
    assessment_list = {
      handler     = "migrateiq.handlers.assessment_list.handler"
      memory_size = 1769
      timeout     = 10
      api         = true
      queue       = false
    }
    # Signs a short-lived download link for a report the worker already wrote.
    report_url = {
      handler     = "migrateiq.handlers.report_url.handler"
      memory_size = 1769
      timeout     = 10
      api         = true
      queue       = false
    }
    # Deletes one assessment's item and the objects it names (G-DATA-6).
    assessment_delete = {
      handler     = "migrateiq.handlers.assessment_delete.handler"
      memory_size = 1769
      timeout     = 10
      api         = true
      queue       = false
    }
    # The customer's connected AWS accounts: create, list, delete, and ask for a
    # test or a reading (reader.tf does those). One function for the five routes,
    # because each function costs two alarms a month.
    connections = {
      handler     = "migrateiq.handlers.connections.handler"
      memory_size = 1769
      timeout     = 10
      api         = true
      queue       = true
    }
    assessment_worker = {
      handler     = "migrateiq.handlers.assessment_worker.handler"
      memory_size = 1769
      timeout     = var.worker_timeout_seconds
      api         = false
      queue       = true
    }
  }

  function_names = {
    for key in keys(local.functions) : key => "${var.name_prefix}-${replace(key, "_", "-")}"
  }
}
