# Pre Token Generation trigger for self sign-up (docs/self-signup.md).
#
# Cognito calls this function every time it builds tokens (sign-in, refresh).
# It sets the ID token claim custom:tenant_id from the verified sub, or keeps
# the attribute an administrator set. The client can never choose it: the web
# client's write_attributes is only email, and the attribute is immutable.
# If the function fails, Cognito issues no token, so a token without the claim
# cannot exist. Everything here exists only while enable_self_signup is true.
#
# Cycle check: the pool references the function ARN; the function, its role and
# its log group reference nothing in the pool. Only the invoke permission
# references the pool (source_arn), and nothing in the pool references it.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  self_signup_count = var.enable_self_signup ? 1 : 0

  # Everything the trigger needs. The pool's precondition refuses to plan
  # self sign-up without all of it, so self sign-up cannot exist untriggered.
  trigger_configured = var.lambda_artifact_bucket != "" && var.lambda_artifact_key != "" && var.permissions_boundary_arn != ""

  pre_token_name = "${var.name_prefix}-pre-token"
}

data "aws_iam_policy_document" "pre_token_assume" {
  count = local.self_signup_count

  statement {
    sid     = "LambdaAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "pre_token" {
  count = local.self_signup_count

  name                 = "${local.pre_token_name}-role"
  description          = "Execution role of ${local.pre_token_name}"
  assume_role_policy   = data.aws_iam_policy_document.pre_token_assume[0].json
  permissions_boundary = var.permissions_boundary_arn
}

# Logging only: the function reads the event and returns it. No data, key,
# queue or X-Ray access.
data "aws_iam_policy_document" "pre_token" {
  count = local.self_signup_count

  statement {
    sid       = "WriteXRayTraces"
    effect    = "Allow"
    actions   = ["xray:PutTelemetryRecords", "xray:PutTraceSegments"]
    resources = ["*"] # AWS X-Ray write APIs have no resource-level permissions.
  }

  statement {
    sid       = "WriteOwnLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.pre_token[0].arn}:*"]
  }
}

resource "aws_iam_role_policy" "pre_token" {
  count = local.self_signup_count

  name   = "${local.pre_token_name}-policy"
  role   = aws_iam_role.pre_token[0].id
  policy = data.aws_iam_policy_document.pre_token[0].json
}

resource "aws_cloudwatch_log_group" "pre_token" {
  #checkov:skip=CKV_AWS_158: The apply role has no logs:AssociateKmsKey (bootstrap gap, as for the API log groups); CloudWatch Logs encrypts with its own service key until then.
  count = local.self_signup_count

  name              = "/aws/lambda/${local.pre_token_name}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn == "" ? null : var.logs_kms_key_arn
}

resource "aws_lambda_function" "pre_token" {
  #checkov:skip=CKV_AWS_117: The function calls no AWS API; a VPC adds cost and no isolation.
  #checkov:skip=CKV_AWS_116: Cognito invokes it synchronously, so a dead-letter queue does not apply.
  #checkov:skip=CKV_AWS_173: There are no environment variables.
  #checkov:skip=CKV_AWS_272: Code signing needs permissions the apply role does not have.
  #checkov:skip=CKV_AWS_115: Reserved concurrency needs lambda:PutFunctionConcurrency, which the apply role does not have; Cognito's own sign-in rate limits bound the load.
  count = local.self_signup_count

  function_name = local.pre_token_name
  description   = "MigrateIQ Cognito Pre Token Generation: server-assigned tenant claim"
  role          = aws_iam_role.pre_token[0].arn
  handler       = "migrateiq.handlers.pre_token_generation.handler"
  runtime       = "python3.12"
  architectures = ["arm64"]
  memory_size   = 256
  timeout       = 5 # Cognito allows a trigger at most 5 seconds.

  tracing_config {
    mode = "Active"
  }

  s3_bucket         = var.lambda_artifact_bucket
  s3_key            = var.lambda_artifact_key
  s3_object_version = var.lambda_artifact_version

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.pre_token[0].name
  }

  lifecycle {
    precondition {
      condition     = local.trigger_configured
      error_message = "enable_self_signup needs lambda_artifact_bucket, lambda_artifact_key and permissions_boundary_arn."
    }
  }

  depends_on = [aws_iam_role_policy.pre_token]
}

# Cognito may invoke the function, from this pool only, in this account only.
resource "aws_lambda_permission" "pre_token" {
  count = local.self_signup_count

  statement_id   = "AllowCognitoPreTokenGeneration"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.pre_token[0].function_name
  principal      = "cognito-idp.amazonaws.com"
  source_arn     = aws_cognito_user_pool.this.arn
  source_account = data.aws_caller_identity.current.account_id
}
