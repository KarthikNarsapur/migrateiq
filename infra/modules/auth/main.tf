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

  # Without enable_self_signup users are created by an administrator only.
  # With it, anyone can sign up, and the Pre Token Generation trigger below
  # gives each sign-up its own tenant (the client still cannot choose or write
  # custom:tenant_id: write_attributes is only email).
  admin_create_user_config {
    allow_admin_create_user_only = !var.enable_self_signup
  }

  # V2_0 (Essentials or Plus tier; this pool is Plus). Attached exactly when
  # self sign-up is on, and the precondition below stops a plan that turns
  # self sign-up on without the function's inputs.
  dynamic "lambda_config" {
    for_each = var.enable_self_signup ? [1] : []
    content {
      pre_token_generation_config {
        lambda_arn     = aws_lambda_function.pre_token[0].arn
        lambda_version = "V2_0"
      }
    }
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

    precondition {
      condition     = !var.enable_self_signup || local.trigger_configured
      error_message = "enable_self_signup requires the tenant trigger Lambda inputs (lambda_artifact_bucket, lambda_artifact_key, permissions_boundary_arn). Self sign-up is never allowed without the trigger."
    }
  }
}

resource "aws_cognito_user_pool_client" "web" {
  name         = "${var.name_prefix}-web"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret = false

  # People sign in on the managed login pages only, so no flow lets a program
  # send passwords to the Cognito API. Never leave this list empty: Cognito
  # then allows direct sign-in (SRP and custom) again.
  explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH"]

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
  # sends a PKCE S256 challenge. Off while callback_urls is empty, so
  # nobody can sign in until the stack passes the app's callback URL.
  allowed_oauth_flows_user_pool_client = local.oauth_enabled
  allowed_oauth_flows                  = local.oauth_enabled ? ["code"] : null
  allowed_oauth_scopes                 = local.oauth_enabled ? ["openid", "email"] : null
  supported_identity_providers         = local.oauth_enabled ? ["COGNITO"] : null
  callback_urls                        = local.oauth_enabled ? var.callback_urls : null
  logout_urls                          = local.oauth_enabled ? var.logout_urls : null

  # The client can read custom:tenant_id so that it appears in the tokens,
  # and can never write it. An administrator sets it, or, with self sign-up,
  # the trigger adds it to the ID token (docs/self-signup.md). Keep this list
  # to email: tests/test_infra_self_signup_static.py enforces it.
  read_attributes = [
    "email",
    "email_verified",
    "custom:tenant_id",
  ]
  write_attributes = [
    "email",
  ]
}

# Managed login domain on the Cognito prefix domain. Created only when
# domain_prefix is set. The bootstrap stack grants the apply role the
# *UserPoolDomain actions (infra/bootstrap/apply_deploy.tf). MFA is enforced by
# the user pool (mfa_configuration = ON) whatever the version of the pages.
#
# managed_login_version 2 is managed login; 1 is the classic hosted UI. Version 2
# serves no page for a client without a style, so the style must exist first:
# keep the depends_on. The version changes in place; domain and user_pool_id are
# the arguments that replace the domain.
#
# Rollback: set managed_login_version back to 1 and change nothing else. Do not
# remove the style in the same apply: Terraform destroys a removed dependency
# before it updates the resource that depended on it, and sign-in would be down
# in between. See docs/self-signup.md, "Login page style".
resource "aws_cognito_user_pool_domain" "this" {
  count = var.domain_prefix == "" ? 0 : 1

  domain                = var.domain_prefix
  user_pool_id          = aws_cognito_user_pool.this.id
  managed_login_version = 2

  depends_on = [aws_cognito_managed_login_branding.web]
}
