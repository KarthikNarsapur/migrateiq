# Log groups are created here, not by Lambda or API Gateway, so retention is
# set. Names match what the apply role may create: /aws/lambda/migrateiq-dev-*
# and migrateiq-dev-*.
#
# kms_key_id stays null until logs_kms_key_arn is set: the apply role has no
# logs:AssociateKmsKey (bootstrap gap), so a key would fail the apply. Until
# then CloudWatch Logs encrypts with its own service key.

resource "aws_cloudwatch_log_group" "api_access" {
  #checkov:skip=CKV_AWS_158: The apply role has no logs:AssociateKmsKey; var.logs_kms_key_arn turns this on once bootstrap allows it.
  name              = "${var.name_prefix}-api-access"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn == "" ? null : var.logs_kms_key_arn
}

resource "aws_cloudwatch_log_group" "function" {
  #checkov:skip=CKV_AWS_158: The apply role has no logs:AssociateKmsKey; var.logs_kms_key_arn turns this on once bootstrap allows it.
  for_each = local.functions

  name              = "/aws/lambda/${local.function_names[each.key]}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn == "" ? null : var.logs_kms_key_arn
}
