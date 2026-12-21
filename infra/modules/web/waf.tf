# CloudFront web ACLs must be created in us-east-1 with scope CLOUDFRONT, so
# every resource here uses the aws.us_east_1 provider alias. The alias carries
# the Project and Environment default tags the apply role requires.
#
# The web ACL exists only while enable_cloudfront is true: a CloudFront-scope
# ACL costs a monthly fee per ACL and per rule, and with no distribution it is
# attached to nothing.

locals {
  managed_rule_groups = {
    common = {
      name     = "AWSManagedRulesCommonRuleSet"
      priority = 10
    }
    known_bad_inputs = {
      name     = "AWSManagedRulesKnownBadInputsRuleSet"
      priority = 20
    }
    ip_reputation = {
      name     = "AWSManagedRulesAmazonIpReputationList"
      priority = 30
    }
  }
}

resource "aws_wafv2_web_acl" "site" {
  #checkov:skip=CKV2_AWS_31: WAF logging needs a Firehose or log group in us-east-1 that no module owns yet; sampled requests and metrics are enabled meanwhile.
  #checkov:skip=CKV_AWS_192: The Log4j rule is in AWSManagedRulesKnownBadInputsRuleSet, which is attached below.
  provider = aws.us_east_1
  count    = local.cloudfront_count

  name        = "${var.name_prefix}-web"
  description = "Web ACL for the ${var.name_prefix} CloudFront distribution"
  scope       = "CLOUDFRONT"

  default_action {
    allow {}
  }

  dynamic "rule" {
    for_each = local.managed_rule_groups

    content {
      name     = rule.value.name
      priority = rule.value.priority

      override_action {
        none {}
      }

      statement {
        managed_rule_group_statement {
          name        = rule.value.name
          vendor_name = "AWS"
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "${var.name_prefix}-web-${rule.key}"
        sampled_requests_enabled   = true
      }
    }
  }

  rule {
    name     = "RateLimitPerIp"
    priority = 40

    action {
      block {}
    }

    statement {
      rate_based_statement {
        limit              = var.rate_limit
        aggregate_key_type = "IP"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-web-rate-limit"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "${var.name_prefix}-web"
    sampled_requests_enabled   = true
  }
}
