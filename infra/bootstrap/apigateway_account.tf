# Account-level API Gateway setting: the role that API Gateway assumes to write
# CloudWatch Logs for stage access logging.
#
# This setting exists once per account and region and is shared by every API,
# so it lives in the bootstrap stack and is applied by a person. The GitHub
# apply role has no permission on API Gateway account settings. The role name
# does not match migrateiq-dev-*, so the apply role also cannot modify or pass
# it.
#
# The role carries the permissions boundary like every other non-pipeline role.
# The boundary already limits logs access to CreateLogStream and PutLogEvents
# on log groups named <prefix>-*, so this policy asks for exactly that and no
# more.

data "aws_iam_policy_document" "apigw_cloudwatch_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["apigateway.amazonaws.com"]
    }
    # Confused deputy protection. Whether API Gateway sets aws:SourceAccount
    # when it assumes this role is unverified. If it does not, setting the
    # account role fails at apply time and this condition must be removed.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "apigw_cloudwatch" {
  name                 = "${var.project_prefix}-apigw-cloudwatch"
  description          = "API Gateway writes stage access logs to CloudWatch Logs for ${var.project_prefix}"
  assume_role_policy   = data.aws_iam_policy_document.apigw_cloudwatch_trust.json
  permissions_boundary = aws_iam_policy.boundary.arn
  max_session_duration = 3600

  lifecycle {
    prevent_destroy = true
  }
}

# The AWS managed policy AmazonAPIGatewayPushToCloudWatchLogs grants more
# (CreateLogGroup, DescribeLogGroups, DescribeLogStreams, GetLogEvents,
# FilterLogEvents) on all log groups. Whether API Gateway needs any of those
# when the log group already exists is unverified. The boundary would remove
# them anyway, so they are not requested. If stage logging fails with an
# access error, check CloudTrail for the missing action before widening this.
data "aws_iam_policy_document" "apigw_cloudwatch" {
  statement {
    sid    = "WriteApiAccessLogs"
    effect = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = ["${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:${var.project_prefix}-*:*"]
  }
}

resource "aws_iam_role_policy" "apigw_cloudwatch" {
  name   = "write-api-access-logs"
  role   = aws_iam_role.apigw_cloudwatch.id
  policy = data.aws_iam_policy_document.apigw_cloudwatch.json
}

# Check the current account setting before the first apply: this resource
# replaces any CloudWatch role that is already set for the region.
resource "aws_api_gateway_account" "this" {
  cloudwatch_role_arn = aws_iam_role.apigw_cloudwatch.arn

  depends_on = [aws_iam_role_policy.apigw_cloudwatch]
}
