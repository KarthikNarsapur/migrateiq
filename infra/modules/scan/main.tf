# GuardDuty Malware Protection for S3 on the uploads bucket, plus alarms on
# scan failures.
#
# Hard rules for this module (see CLAUDE.md and infra/bootstrap/scan_role.tf):
# - Terraform does not manage the GuardDuty detector. Malware Protection for S3
#   does not need one in the stack, and a managed detector would be adopted or
#   replaced.
# - There is no aws_s3_bucket_notification for the uploads bucket. GuardDuty
#   turns on EventBridge notifications itself through the scan role, and a
#   Terraform-managed notification would overwrite that.
# - The scan role is an input. It is created by hand, not by the pipeline,
#   because whoever can change it can forge the scan tag.

resource "aws_guardduty_malware_protection_plan" "uploads" {
  role = var.scan_role_arn

  protected_resource {
    s3_bucket {
      bucket_name = var.uploads_bucket_name
      # Only incoming/ is scanned. Anything else in the bucket is never tagged
      # and so stays unreadable under the bucket policy's NoReadUnlessClean.
      object_prefixes = ["incoming/"]
    }
  }

  actions {
    tagging {
      # The backend reads the GuardDutyMalwareScanStatus tag.
      status = "ENABLED"
    }
  }

  # The apply role may create or manage a plan only with these tags.
  tags = var.required_tags
}

# ---------------------------------------------------------------------------
# Alarms on scan results.
#
# GuardDuty sends a "GuardDuty Malware Protection Object Scan Result" event to
# the default event bus. The rules below have no target on purpose: the apply
# role has no events:PutTargets yet. CloudWatch counts a rule's matches in the
# AWS/Events TriggeredRules metric, which an alarm can watch without a target.
# Verify: that TriggeredRules is emitted for a rule with no target.
# ---------------------------------------------------------------------------

locals {
  scan_event_rules = {
    # The scan did not complete, so the object stays unreadable and the user is
    # stuck. Needs a person to look.
    failed = {
      description = "Malware scan did not complete for an upload."
      statuses    = ["UNSUPPORTED", "ACCESS_DENIED", "FAILED"]
      period      = 300
      threshold   = 1
    }
    # A real detection. Expected now and then; surfaced so it is noticed.
    threats = {
      description = "Malware scan found a threat in an upload."
      statuses    = ["THREATS_FOUND"]
      period      = 300
      threshold   = 1
    }
    # Every copy of a file is scanned, and each scan costs money. Ordinary use
    # is a few an hour; a form that is sent again and again is many.
    many = {
      description = "60 or more uploads were scanned within an hour: somebody may be sending an upload form again and again."
      statuses    = ["NO_THREATS_FOUND", "THREATS_FOUND", "UNSUPPORTED", "ACCESS_DENIED", "FAILED"]
      period      = 3600
      threshold   = 60
    }
  }
}

resource "aws_cloudwatch_event_rule" "scan" {
  for_each = local.scan_event_rules

  name        = "${var.name_prefix}-scan-${each.key}"
  description = each.value.description

  event_pattern = jsonencode({
    source        = ["aws.guardduty"]
    "detail-type" = ["GuardDuty Malware Protection Object Scan Result"]
    detail = {
      s3ObjectDetails = {
        bucketName = [var.uploads_bucket_name]
      }
      scanResultDetails = {
        scanResultStatus = each.value.statuses
      }
    }
  })
}

resource "aws_cloudwatch_metric_alarm" "scan" {
  for_each = local.scan_event_rules

  alarm_name          = "${var.name_prefix}-scan-${each.key}"
  alarm_description   = each.value.description
  namespace           = "AWS/Events"
  metric_name         = "TriggeredRules"
  statistic           = "Sum"
  period              = each.value.period
  evaluation_periods  = 1
  threshold           = each.value.threshold
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    RuleName = aws_cloudwatch_event_rule.scan[each.key].name
  }

  alarm_actions = var.alarm_topic_arn == "" ? [] : [var.alarm_topic_arn]
  ok_actions    = var.alarm_topic_arn == "" ? [] : [var.alarm_topic_arn]
}
