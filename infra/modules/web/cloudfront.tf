locals {
  # The headers shared by every web host (CLAUDE.md rule 10) live in one file,
  # also read by scripts/render_pages_headers.py and the tests. The CSP has no
  # unsafe-inline or unsafe-eval: the Vite build emits external scripts and
  # stylesheets only. The API, upload and Cognito origins are added to
  # connect-src only when set.
  security_headers = jsondecode(file("${path.module}/security_headers.json"))

  csp_connect_src = join(" ", compact(["'self'", var.api_origin, var.upload_origin, var.cognito_origin]))

  content_security_policy = replace(join("; ", local.security_headers.content_security_policy), "{connect_src}", local.csp_connect_src)

  # AWS managed cache policy CachingOptimized. The ID is a public constant.
  managed_caching_optimized_policy_id = "658327ea-f89d-4fab-a63d-7e88639e58f6"
}

resource "aws_cloudfront_origin_access_control" "web" {
  name                              = "${var.name_prefix}-web"
  description                       = "Signs requests from the ${var.name_prefix} distribution to the private web bucket"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_response_headers_policy" "web" {
  #checkov:skip=CKV_AWS_259: The check also demands preload = true. Preload is a one-way commitment for a custom domain and meaningless on cloudfront.net, so it is deliberately off (variable hsts_preload, default false). Max age (2 years), includeSubDomains and override are enforced.
  name    = "${var.name_prefix}-web-security-headers"
  comment = "Security headers for the ${var.name_prefix} app (CLAUDE.md rule 10)"

  security_headers_config {
    content_security_policy {
      content_security_policy = local.content_security_policy
      override                = true
    }

    content_type_options {
      override = true
    }

    frame_options {
      frame_option = "DENY"
      override     = true
    }

    referrer_policy {
      # The app needs no Referer anywhere; no-referrer also keeps the sign-in
      # callback URL out of every request (index.html sets the same).
      referrer_policy = "no-referrer"
      override        = true
    }

    strict_transport_security {
      access_control_max_age_sec = 63072000
      include_subdomains         = true
      preload                    = var.hsts_preload
      override                   = true
    }
  }

  custom_headers_config {
    items {
      header   = "Permissions-Policy"
      value    = local.security_headers.permissions_policy
      override = true
    }
  }

  # CORS allows only the app domain. With the default cloudfront.net domain
  # the app domain is the distribution itself, which this policy cannot name
  # without a dependency cycle. The app is same-origin, so it needs no CORS
  # headers, and with none a browser lets no other origin read the responses.
  dynamic "cors_config" {
    for_each = local.use_custom_domain ? [1] : []

    content {
      access_control_allow_credentials = false
      origin_override                  = true

      access_control_allow_headers {
        items = ["*"]
      }
      access_control_allow_methods {
        items = ["GET", "HEAD", "OPTIONS"]
      }
      access_control_allow_origins {
        items = ["https://${var.custom_domain}"]
      }
      access_control_max_age_sec = 600
    }
  }
}

# Count-gated: AWS blocks a first distribution until the account is verified.
# The bucket, its key and the web ACL share the same switch (local.cloudfront_count
# in main.tf); the origin access control and the response headers policy above
# are free and are not gated.
resource "aws_cloudfront_distribution" "web" {
  #checkov:skip=CKV_AWS_174: With the default cloudfront.net certificate CloudFront ignores minimum_protocol_version, so TLS 1.2+ is enforced only once custom_domain and acm_certificate_arn are given (documented gap). TLSv1.2_2021 is set for that case.
  #checkov:skip=CKV_AWS_310: A second origin for failover is not needed for static assets from one regional bucket.
  #checkov:skip=CKV_AWS_374: Geo restriction is a business decision, not set in the MVP.
  #checkov:skip=CKV2_AWS_32: The response headers policy is attached to the default cache behaviour.
  #checkov:skip=CKV2_AWS_47: The Log4j rule is in AWSManagedRulesKnownBadInputsRuleSet on the attached web ACL.
  #checkov:skip=CKV_AWS_86: Distribution access logging needs an ACL-enabled bucket and is not set in the MVP; S3 access logs and WAF metrics cover the bucket and the edge.
  count               = var.enable_cloudfront ? 1 : 0
  enabled             = true
  is_ipv6_enabled     = true
  comment             = "${var.name_prefix} web app"
  default_root_object = "index.html"
  http_version        = "http2and3"
  price_class         = "PriceClass_100"
  web_acl_id          = aws_wafv2_web_acl.site[0].arn
  aliases             = local.use_custom_domain ? [var.custom_domain] : []

  origin {
    domain_name              = aws_s3_bucket.site[0].bucket_regional_domain_name
    origin_id                = local.origin_id
    origin_access_control_id = aws_cloudfront_origin_access_control.web.id
  }

  default_cache_behavior {
    target_origin_id           = local.origin_id
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD", "OPTIONS"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = local.managed_caching_optimized_policy_id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.web.id
  }

  # Single-page app: client-side routes are not objects, so S3 answers 403
  # (no ListBucket permission) or 404. Serve the app shell with a 200 and cache
  # the answer only briefly.
  custom_error_response {
    error_code            = 403
    response_code         = 200
    response_page_path    = "/index.html"
    error_caching_min_ttl = 10
  }

  custom_error_response {
    error_code            = 404
    response_code         = 200
    response_page_path    = "/index.html"
    error_caching_min_ttl = 10
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = local.use_custom_domain ? null : true
    acm_certificate_arn            = local.use_custom_domain ? var.acm_certificate_arn : null
    ssl_support_method             = local.use_custom_domain ? "sni-only" : null
    minimum_protocol_version       = "TLSv1.2_2021"
  }
}
