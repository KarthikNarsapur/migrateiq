# Permissions for the worker and alerting modules: SQS queues, Step Functions
# state machines and SNS topics, all named migrateiq-dev-*. Same conventions as
# apply_modules.tf: customer managed policies attached to the apply and plan
# roles, and listed in the apply role's DenyChangesToPipelineIdentity statement.
#
# Role creation and pass-role are unchanged: the pipeline passes a
# migrateiq-dev-* role to Step Functions through the PassDevRolesToLambdaAndApiGateway
# statement in apply_api (iam:PassedToService now also lists states.amazonaws.com).
# The apply role has no iam action on migrateiq-apigw-cloudwatch: that role's
# name does not match migrateiq-dev-*, and nothing here touches iam.
#
# No item or message actions: the pipeline creates queues and topics but cannot
# send, receive or publish. Tag conditions use the same Project and Environment
# keys as the other module policies. Tag condition keys are the author's best
# reading of the AWS reference and are unverified; a missing permission fails
# closed with an AccessDenied that names the action.

locals {
  dev_queue_arn         = "${local.arn_base}:sqs:${local.region}:${local.account_id}:${local.dev_prefix}-*"
  dev_state_machine_arn = "${local.arn_base}:states:${local.region}:${local.account_id}:stateMachine:${local.dev_prefix}-*"
  dev_topic_arn         = "${local.arn_base}:sns:${local.region}:${local.account_id}:${local.dev_prefix}-*"
}

data "aws_iam_policy_document" "apply_workflow" {
  # --- SQS ------------------------------------------------------------------

  statement {
    sid       = "CreateTaggedDevQueue"
    effect    = "Allow"
    actions   = ["sqs:CreateQueue"]
    resources = [local.dev_queue_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
  }

  statement {
    sid    = "ManageDevQueues"
    effect = "Allow"
    actions = [
      "sqs:DeleteQueue",
      "sqs:GetQueueAttributes",
      "sqs:GetQueueUrl",
      "sqs:ListQueueTags",
      "sqs:SetQueueAttributes",
      "sqs:TagQueue",
      "sqs:UntagQueue",
    ]
    resources = [local.dev_queue_arn]
  }

  # --- Step Functions -------------------------------------------------------

  statement {
    sid       = "CreateTaggedDevStateMachine"
    effect    = "Allow"
    actions   = ["states:CreateStateMachine"]
    resources = [local.dev_state_machine_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
  }

  # No states:StartExecution here: the pipeline creates the workflow, it does
  # not run it.
  statement {
    sid    = "ManageDevStateMachines"
    effect = "Allow"
    actions = [
      "states:DeleteStateMachine",
      "states:DescribeStateMachine",
      "states:ListStateMachineVersions",
      "states:ListTagsForResource",
      "states:TagResource",
      "states:UntagResource",
      "states:UpdateStateMachine",
    ]
    resources = [local.dev_state_machine_arn]
  }

  statement {
    sid       = "ValidateStateMachineDefinitions"
    effect    = "Allow"
    actions   = ["states:ValidateStateMachineDefinition"]
    resources = ["*"] # The action takes a definition, not a resource, so AWS offers no resource-level permission. It changes nothing.
  }

  # --- SNS ------------------------------------------------------------------

  statement {
    sid       = "CreateTaggedDevTopic"
    effect    = "Allow"
    actions   = ["sns:CreateTopic"]
    resources = [local.dev_topic_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Environment"
      values   = ["dev"]
    }
  }

  # Subscription ARNs begin with the topic ARN, so the topic pattern covers
  # GetSubscriptionAttributes and Unsubscribe. Subscribe is limited to the email
  # protocol: the pipeline cannot send topic messages to an HTTP endpoint,
  # Lambda function or queue. The email stays pending until a person confirms it.
  statement {
    sid    = "ManageDevTopics"
    effect = "Allow"
    actions = [
      "sns:DeleteTopic",
      "sns:GetSubscriptionAttributes",
      "sns:GetTopicAttributes",
      "sns:ListSubscriptionsByTopic",
      "sns:ListTagsForResource",
      "sns:SetSubscriptionAttributes",
      "sns:SetTopicAttributes",
      "sns:TagResource",
      "sns:Unsubscribe",
      "sns:UntagResource",
    ]
    resources = [local.dev_topic_arn]
  }

  statement {
    sid       = "SubscribeEmailToDevTopics"
    effect    = "Allow"
    actions   = ["sns:Subscribe"]
    resources = [local.dev_topic_arn]
    condition {
      test     = "StringEquals"
      variable = "sns:Protocol"
      values   = ["email"]
    }
  }

  # SNS and SQS check the caller's access to the key when a topic or queue is
  # created or updated with a customer managed key (queues use one, rule 8).
  # Limited to tagged dev keys and to requests that SNS or SQS make in this
  # region. The condition keys are unverified.
  statement {
    sid    = "UseDevKeysThroughSnsAndSqs"
    effect = "Allow"
    actions = [
      "kms:Decrypt",
      "kms:GenerateDataKey",
    ]
    resources = [local.kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_prefix]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Environment"
      values   = ["dev"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sns.${local.region}.amazonaws.com", "sqs.${local.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_policy" "apply_workflow" {
  name        = "${var.project_prefix}-gha-apply-workflow"
  description = "Apply role permissions for SQS queues, Step Functions state machines and SNS topics, dev only."
  policy      = data.aws_iam_policy_document.apply_workflow.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "apply_workflow" {
  role       = aws_iam_role.apply.name
  policy_arn = aws_iam_policy.apply_workflow.arn
}

# ---------------------------------------------------------------------------
# Plan role: read access for queues, state machines and topics
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "plan_workflow_read" {
  statement {
    sid    = "ReadDevQueues"
    effect = "Allow"
    actions = [
      "sqs:GetQueueAttributes",
      "sqs:GetQueueUrl",
      "sqs:ListQueueTags",
    ]
    resources = [local.dev_queue_arn]
  }

  statement {
    sid    = "ReadDevStateMachines"
    effect = "Allow"
    actions = [
      "states:DescribeStateMachine",
      "states:ListStateMachineVersions",
      "states:ListTagsForResource",
    ]
    resources = [local.dev_state_machine_arn]
  }

  statement {
    sid    = "ReadDevTopics"
    effect = "Allow"
    actions = [
      "sns:GetSubscriptionAttributes",
      "sns:GetTopicAttributes",
      "sns:ListSubscriptionsByTopic",
      "sns:ListTagsForResource",
    ]
    resources = [local.dev_topic_arn]
  }
}

resource "aws_iam_policy" "plan_workflow_read" {
  name        = "${var.project_prefix}-gha-plan-workflow-read"
  description = "Plan role read permissions for SQS queues, Step Functions state machines and SNS topics."
  policy      = data.aws_iam_policy_document.plan_workflow_read.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "plan_workflow_read" {
  role       = aws_iam_role.plan.name
  policy_arn = aws_iam_policy.plan_workflow_read.arn
}
