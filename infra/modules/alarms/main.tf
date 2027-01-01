# Alarm notifications: a KMS-encrypted SNS topic and the alarms that publish to it.
#
# - The topic uses a customer managed key (rule 8). Its key policy lets only
#   the CloudWatch service principal use it, and only for
#   requests made on behalf of this account (aws:SourceAccount).
# - The email subscription exists only when alarm_email is non-empty. The
#   address is personal data and is never committed; see docs/alarms.md.
# - A silent alarm is not evidence of health. treat_missing_data is
#   notBreaching so an idle dev environment does not page anyone, which also
#   means a missing metric (broken filter, deleted function, wrong name) looks
#   exactly like a healthy one.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region

  alarm_actions = [aws_sns_topic.alarms.arn]

  # Used only for alarm and filter names, never for access control.
  metric_namespace = "MigrateIQ/dev"

  functions          = var.api_enabled ? var.function_names : {}
  api_on             = var.api_enabled ? { api = true } : {}
  dlq_on             = var.api_enabled && var.queue_alarm_enabled ? { dlq = true } : {}
  filters            = var.api_enabled && var.enable_log_metric_filters ? { on = true } : {}
  filtered_functions = var.api_enabled && var.enable_log_metric_filters ? var.function_names : {}

  api_name = "${var.name_prefix}-api"
  dlq_name = "${var.name_prefix}-assessments-dlq"
}

# --- Key and topic ---------------------------------------------------------

data "aws_iam_policy_document" "key" {
  #checkov:skip=CKV_AWS_356: In a KMS key policy "*" as the resource refers only to this key, and AWS requires it.
  #checkov:skip=CKV_AWS_109: The account-root statement is the standard key-administration delegation that prevents lockout; it includes no data-use actions.
  #checkov:skip=CKV_AWS_111: The account-root statement is the standard key-administration delegation that prevents lockout; it includes no data-use actions.

  statement {
    sid    = "KeyAdministration"
    effect = "Allow"
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
    actions = [
      "kms:CancelKeyDeletion",
      "kms:CreateAlias",
      "kms:DeleteAlias",
      "kms:DescribeKey",
      "kms:DisableKey",
      "kms:DisableKeyRotation",
      "kms:EnableKey",
      "kms:EnableKeyRotation",
      "kms:GetKeyPolicy",
      "kms:GetKeyRotationStatus",
      "kms:ListResourceTags",
      "kms:PutKeyPolicy",
      "kms:ScheduleKeyDeletion",
      "kms:TagResource",
      "kms:UntagResource",
      "kms:UpdateAlias",
      "kms:UpdateKeyDescription",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
  }

  # SNS needs the caller's access to the key when it creates or updates the
  # topic. Delegated to IAM, and only for SNS requests in this region for an
  # identity in this account.
  statement {
    sid    = "UseKeyThroughSnsViaIam"
    effect = "Allow"
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
    actions = [
      "kms:Decrypt",
      "kms:DescribeKey",
      "kms:GenerateDataKey",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sns.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:CallerAccount"
      values   = [local.account_id]
    }
  }

  # CloudWatch alarms publish to an encrypted topic: the service principal
  # needs to generate a data key and decrypt it. The aws:SourceAccount
  # condition for cloudwatch is unverified: prove it in T2-8 by forcing an
  # alarm to ALARM. If alarm history shows a KMS failure, drop the condition;
  # never widen the principal.
  statement {
    sid    = "AlarmServicesPublishToEncryptedTopic"
    effect = "Allow"
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
    actions = [
      "kms:Decrypt",
      "kms:GenerateDataKey",
    ]
    resources = ["*"] # In a key policy "*" means this key only.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_kms_key" "alarms" {
  description             = "Encrypts the ${var.name_prefix} alarm notification topic"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.key.json
}

resource "aws_kms_alias" "alarms" {
  name          = "alias/${var.name_prefix}-alarms"
  target_key_id = aws_kms_key.alarms.key_id
}

resource "aws_sns_topic" "alarms" {
  name              = "${var.name_prefix}-alarms"
  kms_master_key_id = aws_kms_key.alarms.arn

  # The key must be complete (and its alias exist) before SNS uses it.
  depends_on = [aws_kms_alias.alarms]
}

data "aws_iam_policy_document" "topic" {
  #checkov:skip=CKV_AWS_283: The publish statement names two service principals and is limited by aws:SourceAccount and aws:SourceArn; there is no wildcard principal.

  statement {
    sid    = "AlarmsPublish"
    effect = "Allow"
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alarms.arn]
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:cloudwatch:${local.region}:${local.account_id}:alarm:${var.name_prefix}-*"]
    }
  }

  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    # An SNS topic policy accepts only the topic actions below; "sns:*" is
    # rejected by SetTopicAttributes ("Policy statement action out of service
    # scope"). This list is every action a topic policy can name, so the deny
    # still covers every request to the topic.
    actions = [
      "sns:AddPermission",
      "sns:DeleteTopic",
      "sns:GetTopicAttributes",
      "sns:ListSubscriptionsByTopic",
      "sns:Publish",
      "sns:RemovePermission",
      "sns:SetTopicAttributes",
      "sns:Subscribe",
    ]
    resources = [aws_sns_topic.alarms.arn]
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_sns_topic_policy" "alarms" {
  arn    = aws_sns_topic.alarms.arn
  policy = data.aws_iam_policy_document.topic.json
}

# Created only when an address is supplied. The subscription stays "pending
# confirmation" and delivers nothing until a person clicks the link in the
# email SNS sends. The apply role may subscribe only the email protocol.
resource "aws_sns_topic_subscription" "email" {
  count = nonsensitive(var.alarm_email != "") ? 1 : 0

  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

# --- API Gateway -------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "api_5xx" {
  for_each = local.api_on

  alarm_name          = "${var.name_prefix}-api-5xx"
  alarm_description   = "API Gateway returned server errors (5XX). Check the function logs. Silence does not prove health: missing data is treated as not breaching."
  namespace           = "AWS/ApiGateway"
  metric_name         = "5XXError"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    ApiName = local.api_name
    Stage   = var.api_stage_name
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# Requests cost money also when nothing fails. One address can send 12,000 an
# hour (the WAF rate), and ten customers who wait for results about 7,000.
resource "aws_cloudwatch_metric_alarm" "api_requests" {
  for_each = local.api_on

  alarm_name          = "${var.name_prefix}-api-requests"
  alarm_description   = "The API received 20,000 or more requests within an hour: many addresses at once, or a page that asks too often. Each request costs money. Silence does not prove health."
  namespace           = "AWS/ApiGateway"
  metric_name         = "Count"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 20000
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    ApiName = local.api_name
    Stage   = var.api_stage_name
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# API Gateway has no throttle metric. A throttled request is a 429, which the
# JSON access log records in "status", so a metric filter counts them. A 429
# from the backend (limit_reached: the tenant used up its tests or readings)
# has no gateway error type, which the log writes as "-", and is not counted.
resource "aws_cloudwatch_log_metric_filter" "api_throttled" {
  for_each = local.filters

  name           = "${var.name_prefix}-api-throttled"
  log_group_name = var.api_access_log_group_name
  pattern        = "{ ($.status = \"429\") && ($.errorType != \"-\") }"

  metric_transformation {
    name          = "ApiThrottled"
    namespace     = local.metric_namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "api_throttled" {
  for_each = local.filters

  alarm_name          = "${var.name_prefix}-api-throttled"
  alarm_description   = "API Gateway answered 429 (throttled). Silence does not prove health."
  namespace           = local.metric_namespace
  metric_name         = "ApiThrottled"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions

  depends_on = [aws_cloudwatch_log_metric_filter.api_throttled]
}

# The WAF rate-based rule blocks with the default action (403), not 429, so
# the access log filter above does not see it. BlockedRequests for the rule
# does. The rule metric name comes from infra/modules/api/waf.tf.
resource "aws_cloudwatch_metric_alarm" "waf_rate_limit" {
  for_each = local.api_on

  alarm_name          = "${var.name_prefix}-api-waf-rate-limit"
  alarm_description   = "The WAF per-IP rate limit blocked requests. Silence does not prove health."
  namespace           = "AWS/WAFV2"
  metric_name         = "BlockedRequests"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    WebACL = local.api_name
    Rule   = "${var.name_prefix}-api-rate-limit"
    Region = local.region
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# --- Sign-up and sign-in -------------------------------------------------------

# Cognito's own metrics, so no log and no permission is needed. Not seen on our
# pool yet: that the managed login pages are counted in them, and how the steps
# of a sign-in with an authenticator app are counted (docs/alarms.md).
resource "aws_cloudwatch_metric_alarm" "sign_ups" {
  alarm_name          = "${var.name_prefix}-sign-ups"
  alarm_description   = "Ten or more accounts were created within an hour. Each is a tenant with limits of its own, and uses up the emails that Cognito sends in a day. Silence does not prove health."
  namespace           = "AWS/Cognito"
  metric_name         = "SignUpSuccesses"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    UserPool       = var.user_pool_id
    UserPoolClient = var.user_pool_client_id
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# SignInSuccesses is 1 or 0 for each try: the count less the sum is what failed.
resource "aws_cloudwatch_metric_alarm" "sign_in_failures" {
  alarm_name          = "${var.name_prefix}-sign-in-failures"
  alarm_description   = "Thirty or more sign-ins failed within an hour: somebody may be trying passwords. Look at the user's sign-in history in Cognito. Silence does not prove health."
  evaluation_periods  = 1
  threshold           = 30
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "failed"
    expression  = "tries - good"
    label       = "Failed sign-ins"
    return_data = true
  }

  dynamic "metric_query" {
    for_each = { tries = "SampleCount", good = "Sum" }
    content {
      id = metric_query.key
      metric {
        namespace   = "AWS/Cognito"
        metric_name = "SignInSuccesses"
        stat        = metric_query.value
        period      = 3600
        dimensions = {
          UserPool       = var.user_pool_id
          UserPoolClient = var.user_pool_client_id
        }
      }
    }
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# The pool's threat protection rates each sign-in (advanced_security_mode).
resource "aws_cloudwatch_metric_alarm" "sign_in_risk" {
  alarm_name          = "${var.name_prefix}-sign-in-risk"
  alarm_description   = "Cognito rated five or more sign-ins as risky within an hour (stolen password, or an unusual device or place). Silence does not prove health."
  namespace           = "AWS/Cognito"
  metric_name         = "Risk"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    Operation  = "SignIn"
    UserPoolId = var.user_pool_id
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# --- Work queue --------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "dlq" {
  for_each = local.dlq_on

  alarm_name          = "${var.name_prefix}-dlq-depth"
  alarm_description   = "A message reached the assessment dead-letter queue: an assessment, a connection test or the reading of an account failed repeatedly and needs a person. Silence does not prove health."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    QueueName = local.dlq_name
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# --- Lambda ------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "lambda_errors" {
  for_each = local.functions

  alarm_name          = "${var.name_prefix}-${replace(each.key, "_", "-")}-errors"
  alarm_description   = "Lambda function ${each.value} reported errors. Silence does not prove health."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    FunctionName = each.value
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "lambda_throttles" {
  for_each = local.functions

  alarm_name          = "${var.name_prefix}-${replace(each.key, "_", "-")}-throttles"
  alarm_description   = "Lambda function ${each.value} was throttled. Silence does not prove health."
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    FunctionName = each.value
  }

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions
}

# --- Tenant isolation --------------------------------------------------------

# The backend logs a JSON line whose "message" is exactly
# tenant_isolation_violation (VIOLATION_EVENT in common/tenancy.py) before it
# raises. Any occurrence is a security event, so the threshold is 1.
resource "aws_cloudwatch_log_metric_filter" "tenant_isolation" {
  for_each = local.filtered_functions

  name           = "${var.name_prefix}-${replace(each.key, "_", "-")}-tenant-isolation"
  log_group_name = var.function_log_group_names[each.key]
  pattern        = "{ $.message = \"tenant_isolation_violation\" }"

  metric_transformation {
    name          = "TenantIsolationViolation"
    namespace     = local.metric_namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "tenant_isolation" {
  for_each = local.filters

  alarm_name          = "${var.name_prefix}-tenant-isolation-violation"
  alarm_description   = "The backend refused a cross-tenant data access (tenant_isolation_violation). Treat as a security incident. Silence does not prove health: it also appears when the filter is broken."
  namespace           = local.metric_namespace
  metric_name         = "TenantIsolationViolation"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions

  depends_on = [aws_cloudwatch_log_metric_filter.tenant_isolation]
}

# --- Assessment processing events (FTR gap G-LOG-6) --------------------------

# The worker logs object_version_unavailable (VERSION_UNAVAILABLE_EVENT in
# services/models.py) when a clean scan tag does not name a real object
# version, so it cannot prove the tag describes the bytes it would read. The
# bucket is versioned, so this should never happen: any occurrence means the
# bucket configuration or the scan tagging changed. Threshold 1.
resource "aws_cloudwatch_log_metric_filter" "object_version_unavailable" {
  for_each = local.filtered_functions

  name           = "${var.name_prefix}-${replace(each.key, "_", "-")}-object-version-unavailable"
  log_group_name = var.function_log_group_names[each.key]
  pattern        = "{ $.message = \"object_version_unavailable\" }"

  metric_transformation {
    name          = "ObjectVersionUnavailable"
    namespace     = local.metric_namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "object_version_unavailable" {
  for_each = local.filters

  alarm_name          = "${var.name_prefix}-object-version-unavailable"
  alarm_description   = "The worker could not tie a clean scan tag to an object version (object_version_unavailable) and refused the file. Check upload bucket versioning and the GuardDuty scan tagging. Silence does not prove health: it also appears when the filter is broken."
  namespace           = local.metric_namespace
  metric_name         = "ObjectVersionUnavailable"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions

  depends_on = [aws_cloudwatch_log_metric_filter.object_version_unavailable]
}

# The start and worker functions log assessment_rejected (REJECTED_EVENT in
# services/models.py) with a reason (scan_not_clean, object_metadata,
# object_size). One rejection is a customer's file doing what the controls
# expect, so a single event does not page. Five or more in an hour, summed over
# all tenants, is an anomaly: repeated malware uploads (probing), or a broken
# pipeline (a frontend or pre-signed URL change sending the wrong type or size).
resource "aws_cloudwatch_log_metric_filter" "assessment_rejected" {
  for_each = local.filtered_functions

  name           = "${var.name_prefix}-${replace(each.key, "_", "-")}-assessment-rejected"
  log_group_name = var.function_log_group_names[each.key]
  pattern        = "{ $.message = \"assessment_rejected\" }"

  metric_transformation {
    name          = "AssessmentRejected"
    namespace     = local.metric_namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "assessment_rejected" {
  for_each = local.filters

  alarm_name          = "${var.name_prefix}-assessment-rejected"
  alarm_description   = "Five or more uploads were rejected (assessment_rejected) within an hour: repeated malware uploads or a broken upload pipeline. Group the log lines by reason. Silence does not prove health: it also appears when the filter is broken."
  namespace           = local.metric_namespace
  metric_name         = "AssessmentRejected"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions

  depends_on = [aws_cloudwatch_log_metric_filter.assessment_rejected]
}

# --- Connected accounts --------------------------------------------------------

# The functions that sign in to customers' accounts log connection_refused
# (REFUSED_EVENT in services/account_reading.py) when a customer's role refuses
# us or lets others in. A customer who is still setting up the role causes a
# few. Five or more in an hour, summed over all tenants, can be somebody who
# tries account IDs, or a change on our side that breaks every connection.
resource "aws_cloudwatch_log_metric_filter" "connection_refused" {
  for_each = local.filtered_functions

  name           = "${var.name_prefix}-${replace(each.key, "_", "-")}-connection-refused"
  log_group_name = var.function_log_group_names[each.key]
  pattern        = "{ $.message = \"connection_refused\" }"

  metric_transformation {
    name          = "ConnectionRefused"
    namespace     = local.metric_namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "connection_refused" {
  for_each = local.filters

  alarm_name          = "${var.name_prefix}-connection-refused"
  alarm_description   = "Five or more sign-ins to customers' AWS accounts were refused (connection_refused) within an hour: somebody may be trying account IDs, or our reader role changed. Group the log lines by tenant_id and reason. Silence does not prove health: it also appears when the filter is broken."
  namespace           = local.metric_namespace
  metric_name         = "ConnectionRefused"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions

  depends_on = [aws_cloudwatch_log_metric_filter.connection_refused]
}

# --- Price snapshot age (FTR gap G-PRC-3) ------------------------------------

# get_pricing_provider (services/pricing_source.py) logs price_snapshot_expiring
# on every call while the committed snapshot is within EXPIRY_WARNING_DAYS (7)
# of MAX_SNAPSHOT_AGE (35 days), and price_snapshot_refused when it refuses the
# snapshot (stale, missing, tampered). Both are log based: they appear only
# when an assessment is started or processed. The snapshot's generated_at is
# the source of truth for its age.
resource "aws_cloudwatch_log_metric_filter" "price_snapshot_expiring" {
  for_each = local.filtered_functions

  name           = "${var.name_prefix}-${replace(each.key, "_", "-")}-price-snapshot-expiring"
  log_group_name = var.function_log_group_names[each.key]
  pattern        = "{ $.message = \"price_snapshot_expiring\" }"

  metric_transformation {
    name          = "PriceSnapshotExpiring"
    namespace     = local.metric_namespace
    value         = "1"
    default_value = "0"
  }
}

# A one-day period so the warning changes state at most about once a day while
# assessments run, instead of every few minutes for a week.
resource "aws_cloudwatch_metric_alarm" "price_snapshot_expiring" {
  for_each = local.filters

  alarm_name          = "${var.name_prefix}-price-snapshot-expiring"
  alarm_description   = "The committed AWS price snapshot is refused within 7 days (price_snapshot_expiring, days_left in the log line). Rebuild it with scripts/build_price_snapshot.py and deploy. Silence does not prove health: the event is logged only when assessments run."
  namespace           = local.metric_namespace
  metric_name         = "PriceSnapshotExpiring"
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  # No ok_actions: the daily period can drop back to OK at midnight UTC and
  # re-alarm at the next assessment, which would email twice a day all week.
  alarm_actions = local.alarm_actions

  depends_on = [aws_cloudwatch_log_metric_filter.price_snapshot_expiring]
}

resource "aws_cloudwatch_log_metric_filter" "price_snapshot_refused" {
  for_each = local.filtered_functions

  name           = "${var.name_prefix}-${replace(each.key, "_", "-")}-price-snapshot-refused"
  log_group_name = var.function_log_group_names[each.key]
  pattern        = "{ $.message = \"price_snapshot_refused\" }"

  metric_transformation {
    name          = "PriceSnapshotRefused"
    namespace     = local.metric_namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "price_snapshot_refused" {
  for_each = local.filters

  alarm_name          = "${var.name_prefix}-price-snapshot-refused"
  alarm_description   = "The price snapshot was refused (price_snapshot_refused): assessments answer 503 and queued work waits. Rebuild the snapshot and deploy. Silence does not prove health: the event is logged only when assessments run."
  namespace           = local.metric_namespace
  metric_name         = "PriceSnapshotRefused"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = local.alarm_actions
  ok_actions    = local.alarm_actions

  depends_on = [aws_cloudwatch_log_metric_filter.price_snapshot_refused]
}
