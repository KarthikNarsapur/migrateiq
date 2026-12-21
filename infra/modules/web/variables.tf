variable "name_prefix" {
  description = "Prefix for every resource name, for example migrateiq-dev."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}-dev$", var.name_prefix))
    error_message = "name_prefix must be lowercase, end in -dev and be at most 20 characters so bucket names stay within 63 characters."
  }
}

variable "bucket_name" {
  description = "Name of the web bucket. The calling stack builds it, because the storage module's log bucket policy must name the bucket before this module exists."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]{2,62}$", var.bucket_name))
    error_message = "bucket_name must be a valid S3 bucket name."
  }
}

variable "log_bucket_name" {
  description = "Name of the S3 access log bucket (storage module). Server access logs for the web bucket go to the web/ prefix."
  type        = string
}

variable "enable_cloudfront" {
  description = "Whether to create the CloudFront distribution and everything only it uses: the web bucket and all its settings and policy, the bucket's KMS key and alias, and the CloudFront-scope web ACL. Off until AWS has verified the account; the app is then hosted elsewhere (docs/web-hosting.md) and none of these exist, so they cost nothing. The free origin access control and response headers policy exist either way."
  type        = bool
  default     = false
}

variable "api_origin" {
  description = "Origin of the API that the browser calls, for the connect-src directive, for example https://abc123.execute-api.ap-south-1.amazonaws.com. Empty means the app calls only its own origin."
  type        = string
  default     = ""

  validation {
    condition     = var.api_origin == "" || can(regex("^https://[a-z0-9.-]+(:[0-9]+)?$", var.api_origin))
    error_message = "api_origin must be empty or an https origin with no path, wildcard or trailing slash."
  }
}

variable "upload_origin" {
  description = "Origin the browser sends pre-signed S3 uploads to, for example https://<uploads-bucket>.s3.<region>.amazonaws.com. Added to connect-src so the browser may PUT the file. Empty means no direct uploads."
  type        = string
  default     = ""

  validation {
    condition     = var.upload_origin == "" || can(regex("^https://[a-z0-9.-]+\\.s3\\.[a-z0-9-]+\\.amazonaws\\.com$", var.upload_origin))
    error_message = "upload_origin must be empty or an https regional S3 virtual-host origin with no path or wildcard."
  }
}

variable "cognito_origin" {
  description = "Origin of the Cognito hosted UI or identity provider, for example https://migrateiq-dev.auth.ap-south-1.amazoncognito.com. Added to connect-src only when set (the token exchange is a fetch; sign-in itself is a navigation). Empty by default, because the app signs in through the Cognito API origin named in api_origin or not at all."
  type        = string
  default     = ""

  validation {
    condition     = var.cognito_origin == "" || can(regex("^https://[a-z0-9.-]+(:[0-9]+)?$", var.cognito_origin))
    error_message = "cognito_origin must be empty or an https origin with no path, wildcard or trailing slash."
  }
}

variable "custom_domain" {
  description = "Custom domain name for the app, for example app.example.com. Empty uses the default cloudfront.net domain. Needs acm_certificate_arn, and DNS records are created by a person."
  type        = string
  default     = ""

  validation {
    condition     = var.custom_domain == "" || can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", var.custom_domain))
    error_message = "custom_domain must be empty or a plain lowercase DNS name."
  }
}

variable "acm_certificate_arn" {
  description = "ARN of an ISSUED ACM certificate in us-east-1 for custom_domain. Requested and DNS-validated by a person, because the pipeline has no Route 53 permission. Required when custom_domain is set."
  type        = string
  default     = ""

  validation {
    condition     = var.acm_certificate_arn == "" || can(regex("^arn:aws[a-z-]*:acm:us-east-1:[0-9]{12}:certificate/[a-f0-9-]+$", var.acm_certificate_arn))
    error_message = "acm_certificate_arn must be empty or an ACM certificate ARN in us-east-1."
  }
}

variable "hsts_preload" {
  description = "Whether the Strict-Transport-Security header carries the preload directive. Leave false until the domain is ready for the browser preload lists, which are hard to leave."
  type        = bool
  default     = false
}

variable "rate_limit" {
  description = "Requests per 5 minutes from one IP address before the WAF blocks it."
  type        = number
  default     = 1000

  validation {
    condition     = var.rate_limit >= 10
    error_message = "rate_limit must be at least 10, the WAF minimum."
  }
}

variable "noncurrent_expiration_days" {
  description = "Days after which noncurrent versions of web objects expire."
  type        = number
  default     = 30
}
