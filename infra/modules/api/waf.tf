# Regional web ACL for the API stage: AWS managed rule groups plus a rate-based
# rule per source IP. The name matches migrateiq-dev-*, which is all the apply
# role may create; the apply role may reference AWS managed rule groups from it.
#
# No WAF logging configuration yet. The apply role has
# wafv2:PutLoggingConfiguration on dev web ACLs, but no module owns a log
# destination. A CloudWatch Logs destination must be a log group whose name
# starts with "aws-waf-logs-" (a WAF requirement), which the apply role's dev
# log group ARNs (migrateiq-dev-*) do not cover, and it also needs the
# account-wide logs:CreateLogDelivery and logs:PutResourcePolicy, which are not
# granted. Until a reviewed bootstrap change adds that, request logs come from
# the API access log group and the WAF metrics.

resource "aws_wafv2_web_acl" "api" {
  #checkov:skip=CKV2_AWS_31: No module owns an aws-waf-logs-* destination and the apply role cannot create one yet; API access logs and WAF metrics cover this until bootstrap allows it.
  name        = "${var.name_prefix}-api"
  description = "Protects the ${var.name_prefix} REST API"
  scope       = "REGIONAL"

  default_action {
    allow {}
  }

  rule {
    name     = "rate-limit-per-ip"
    priority = 1

    action {
      block {}
    }

    statement {
      rate_based_statement {
        limit              = var.waf_rate_limit
        aggregate_key_type = "IP"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-api-rate-limit"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "aws-ip-reputation"
    priority = 10

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesAmazonIpReputationList"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-api-ip-reputation"
      sampled_requests_enabled   = true
    }
  }

  # Count only: it flags VPN, proxy and hosting-provider addresses, which real
  # customers may use. The count shows in the WAF metrics; switch it to none {}
  # (block) if abuse appears.
  rule {
    name     = "aws-anonymous-ip"
    priority = 15

    override_action {
      count {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesAnonymousIpList"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-api-anonymous-ip"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "aws-common"
    priority = 20

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesCommonRuleSet"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-api-common"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "aws-known-bad-inputs"
    priority = 30

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesKnownBadInputsRuleSet"
        vendor_name = "AWS"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name_prefix}-api-known-bad-inputs"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "${var.name_prefix}-api"
    sampled_requests_enabled   = true
  }
}

# Needs wafv2:AssociateWebACL on the ACL (and possibly on the stage, which is
# unverified) and apigateway:SetWebACL on the stage.
resource "aws_wafv2_web_acl_association" "api" {
  resource_arn = aws_api_gateway_stage.this.arn
  web_acl_arn  = aws_wafv2_web_acl.api.arn
}
