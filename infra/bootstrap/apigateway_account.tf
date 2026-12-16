# Account-level API Gateway setting: the role that API Gateway assumes to write
# CloudWatch Logs for stage access logging.
#
# This setting exists once per account and region and is shared by every API,
# so it lives in the bootstrap stack and is applied by a person. The GitHub
# apply role has no permission on API Gateway account settings. The role name
# does not match migrateiq-dev-*, so the apply role also cannot modify or pass
# it.
#
# This role deliberately does not carry the permissions boundary. The boundary
# is the ceiling for roles that the pipeline creates, and the pipeline cannot
# create, modify, pass or attach policies to this role: its name does not match
# migrateiq-dev-*, and no policy attached to the apply role allows an iam action
# on it or an apigateway action on the account setting. That was checked against
# the rendered apply policies when this change was made. Recheck it whenever a
# policy is added to the apply role. The boundary also limits log access to log
# groups named <prefix>-*, which is narrower than what API Gateway's own check
# of the role may need (unverified).

data "aws_iam_policy_document" "apigw_cloudwatch_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["apigateway.amazonaws.com"]
    }
    # Confused deputy protection. Whether API Gateway sets aws:SourceAccount
    # when it assumes this role is unverified. The first apply failed with "The
    # role ARN does not have required permissions configured" and the cause is
    # not established. If the apply fails with the same error again after the
    # permission and boundary changes, this condition is the next thing to
    # remove.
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
  max_session_duration = 3600

  lifecycle {
    prevent_destroy = true
  }
}

# Seven CloudWatch Logs actions, on every log group in this account and region.
# They are the actions of the AWS managed policy AmazonAPIGatewayPushToCloudWatchLogs.
# The list and its scoping come from a community answer on AWS re:Post, not from
# AWS documentation. The documented fallback is to attach the managed policy
# arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs to
# this role, which grants the same actions on all resources.
#
# The first apply, with only CreateLogStream and PutLogEvents on log groups named
# <prefix>-* and the boundary attached, failed with "The role ARN does not have
# required permissions configured". Whether the narrow scope, the boundary or the
# trust condition caused that is not established. API Gateway's stage log group
# names are not chosen here (unverified), so a name prefix is not used. The role
# can be assumed only by API Gateway, but it can read and write every log group
# in the account and region; this is accepted for dev (see the README).
data "aws_iam_policy_document" "apigw_cloudwatch" {
  statement {
    sid    = "ApiGatewayLogGroups"
    effect = "Allow"
    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:DescribeLogGroups",
      "logs:DescribeLogStreams",
      "logs:FilterLogEvents",
    ]
    resources = ["${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:*"]
  }

  statement {
    sid    = "ApiGatewayLogEvents"
    effect = "Allow"
    actions = [
      "logs:GetLogEvents",
      "logs:PutLogEvents",
    ]
    resources = ["${local.arn_base}:logs:${local.region}:${local.account_id}:log-group:*:log-stream:*"]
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
