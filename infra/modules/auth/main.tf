locals {
  oauth_enabled = length(var.callback_urls) > 0
}

data "aws_region" "current" {}

# The Project and Environment tags that the apply role's create permissions
# require come from the provider default_tags in the calling stack. The AWS
# provider sends them on CreateUserPool itself, so no explicit tags are set here.

resource "aws_cognito_user_pool" "this" {
  name                = "${var.name_prefix}-users"
  user_pool_tier      = "PLUS"
  deletion_protection = "ACTIVE"

  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]

  # Time-based one-time password only. No SMS, so no SNS role is needed.
  mfa_configuration = "ON"
  software_token_mfa_configuration {
    enabled = true
  }

  username_configuration {
    case_sensitive = false
  }

  password_policy {
    minimum_length                   = var.password_minimum_length
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    password_history_size            = var.password_history_size
    temporary_password_validity_days = 3
  }

  user_pool_add_ons {
    advanced_security_mode = "ENFORCED"
  }

  # Users are created by an administrator. Self sign-up is disabled, so a
  # client cannot create an account or choose its own tenant.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }

  # Default Cognito sender for dev. Move to SES before production.
  email_configuration {
    email_sending_account = "COGNITO_DEFAULT"
  }

  verification_message_template {
    default_email_option = "CONFIRM_WITH_CODE"
  }

  # Resolves to custom:tenant_id. Immutable: it can be set when an
  # administrator creates the user and can never be changed afterwards.
  # The user pool schema cannot be changed after creation; a change here
  # replaces the pool and every user in it.
  schema {
    name                     = "tenant_id"
    attribute_data_type      = "String"
    developer_only_attribute = false
    mutable                  = false
    required                 = false

    string_attribute_constraints {
      min_length = "1"
      max_length = "64"
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_cognito_user_pool_client" "web" {
  name         = "${var.name_prefix}-web"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret = false

  explicit_auth_flows = [
    "ALLOW_USER_SRP_AUTH",
    "ALLOW_REFRESH_TOKEN_AUTH",
  ]

  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  access_token_validity  = var.access_token_validity_minutes
  id_token_validity      = var.id_token_validity_minutes
  refresh_token_validity = var.refresh_token_validity_days
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }

  # OAuth 2.0 authorization code flow for the web app's managed login (T1-5).
  # Code flow only (no implicit flow), no client secret, and the app always
  # sends a PKCE S256 challenge. Off while callback_urls is empty, so the
  # client stays SRP-only until the stack passes the app's callback URL.
  allowed_oauth_flows_user_pool_client = local.oauth_enabled
  allowed_oauth_flows                  = local.oauth_enabled ? ["code"] : null
  allowed_oauth_scopes                 = local.oauth_enabled ? ["openid", "email"] : null
  supported_identity_providers         = local.oauth_enabled ? ["COGNITO"] : null
  callback_urls                        = local.oauth_enabled ? var.callback_urls : null
  logout_urls                          = local.oauth_enabled ? var.logout_urls : null

  # The client can read custom:tenant_id so that it appears in the tokens,
  # and can never write it. Only an administrator sets it.
  read_attributes = [
    "email",
    "email_verified",
    "custom:tenant_id",
  ]
  write_attributes = [
    "email",
  ]
}

# Managed login (hosted UI) domain on the Cognito prefix domain. Created only
# when domain_prefix is set. The apply role needs cognito-idp:CreateUserPoolDomain,
# DescribeUserPoolDomain, UpdateUserPoolDomain and DeleteUserPoolDomain, which the
# bootstrap stack does not grant yet; see docs and the frontend README.
# managed_login_version 1 is the classic hosted UI, which needs no branding
# resource. MFA is enforced by the user pool (mfa_configuration = ON) whichever
# UI is used.
resource "aws_cognito_user_pool_domain" "this" {
  count = var.domain_prefix == "" ? 0 : 1

  domain                = var.domain_prefix
  user_pool_id          = aws_cognito_user_pool.this.id
  managed_login_version = 1
}
