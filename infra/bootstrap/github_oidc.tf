locals {
  oidc_host = "token.actions.githubusercontent.com"
  repo_slug = "${var.github_owner}/${var.github_repo}"

  plan_role_name  = "${var.project_prefix}-gha-plan"
  apply_role_name = "${var.project_prefix}-gha-apply"

  role_arn_pattern   = "${local.arn_base}:iam::${local.account_id}:role/${var.project_prefix}-*"
  policy_arn_pattern = "${local.arn_base}:iam::${local.account_id}:policy/${var.project_prefix}-*"

  # The apply role works on dev roles and policies only. The plan role keeps
  # the wider patterns above because it reads every project role and policy.
  dev_role_arn_pattern   = "${local.arn_base}:iam::${local.account_id}:role/${var.project_prefix}-dev-*"
  dev_policy_arn_pattern = "${local.arn_base}:iam::${local.account_id}:policy/${var.project_prefix}-dev-*"

  env_state_object_arn = "${aws_s3_bucket.state.arn}/${local.env_state_prefix}/*"
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]

  lifecycle {
    prevent_destroy = true
  }
}

# ---------------------------------------------------------------------------
# Plan role: pull requests, read only, no write to the state bucket.
# Used with `terraform plan -lock=false`.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "plan_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["${var.github_oidc_sub_prefix}:pull_request"]
    }
  }
}

resource "aws_iam_role" "plan" {
  name                 = local.plan_role_name
  description          = "GitHub Actions: terraform plan on pull requests for ${local.repo_slug}"
  assume_role_policy   = data.aws_iam_policy_document.plan_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "plan" {
  statement {
    sid       = "ListStatePrefix"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${local.env_state_prefix}/*"]
    }
  }

  statement {
    sid       = "ReadEnvironmentState"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = [local.env_state_object_arn]
  }

  statement {
    sid       = "DecryptState"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:DescribeKey"]
    resources = [aws_kms_key.state.arn]
  }

  # Configuration read actions only, limited to project resources.
  # Add the read actions for each service together with its module.
  statement {
    sid    = "ReadProjectIam"
    effect = "Allow"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
    ]
    resources = [local.role_arn_pattern]
  }

  statement {
    sid    = "ReadProjectPolicies"
    effect = "Allow"
    actions = [
      "iam:GetPolicy",
      "iam:GetPolicyVersion",
      "iam:ListPolicyVersions",
    ]
    resources = [local.policy_arn_pattern]
  }

  statement {
    sid    = "ReadProjectBucketConfiguration"
    effect = "Allow"
    actions = [
      "s3:GetAccelerateConfiguration",
      "s3:GetBucketAcl",
      "s3:GetBucketCORS",
      "s3:GetBucketLocation",
      "s3:GetBucketLogging",
      "s3:GetBucketObjectLockConfiguration",
      "s3:GetBucketOwnershipControls",
      "s3:GetBucketPolicy",
      "s3:GetBucketPublicAccessBlock",
      "s3:GetBucketRequestPayment",
      "s3:GetBucketTagging",
      "s3:GetBucketVersioning",
      "s3:GetBucketWebsite",
      "s3:GetEncryptionConfiguration",
      "s3:GetLifecycleConfiguration",
      "s3:GetReplicationConfiguration",
      "s3:ListBucket", # Needed for HeadBucket when the provider reads a bucket.
    ]
    # Dev buckets only. The state and log buckets are named
    # "<prefix>-tfstate-*" and never match this pattern.
    resources = [local.dev_bucket_arn]
  }
}

resource "aws_iam_role_policy" "plan" {
  name   = "plan"
  role   = aws_iam_role.plan.id
  policy = data.aws_iam_policy_document.plan.json
}

# ---------------------------------------------------------------------------
# Apply role: main branch only.
# ---------------------------------------------------------------------------

# The subject below is the branch form. A job that declares `environment:`
# gets an environment subject instead and cannot assume this role. Production
# gets its own environment-scoped role in infra/envs/prod.
data "aws_iam_policy_document" "apply_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["${var.github_oidc_sub_prefix}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "apply" {
  name                 = local.apply_role_name
  description          = "GitHub Actions: terraform apply from main for ${local.repo_slug}"
  assume_role_policy   = data.aws_iam_policy_document.apply_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "apply" {
  # --- Terraform state backend (environment stacks only) -------------------
  statement {
    sid       = "ListStatePrefix"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${local.env_state_prefix}/*"]
    }
  }

  statement {
    sid       = "ReadWriteEnvironmentState"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"] # DeleteObject removes the native lockfile.
    resources = [local.env_state_object_arn]
  }

  statement {
    sid       = "UseStateKey"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
    resources = [aws_kms_key.state.arn]
  }

  # --- IAM: project-prefixed roles that carry the permissions boundary -----
  statement {
    sid    = "ManageBoundedProjectRoles"
    effect = "Allow"
    actions = [
      "iam:CreateRole",
      "iam:PutRolePermissionsBoundary",
      "iam:PutRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:DetachRolePolicy",
    ]
    resources = [local.dev_role_arn_pattern]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.boundary.arn]
    }
  }

  # Only project-prefixed customer managed policies can be attached, so AWS
  # managed policies are not attachable by the pipeline.
  statement {
    sid       = "AttachProjectPoliciesToBoundedRoles"
    effect    = "Allow"
    actions   = ["iam:AttachRolePolicy"]
    resources = [local.dev_role_arn_pattern]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.boundary.arn]
    }
    condition {
      test     = "ArnLike"
      variable = "iam:PolicyARN"
      values   = [local.dev_policy_arn_pattern]
    }
  }

  statement {
    sid    = "ManageProjectRoleSettings"
    effect = "Allow"
    actions = [
      "iam:DeleteRole",
      "iam:UpdateAssumeRolePolicy",
      "iam:UpdateRole",
      "iam:UpdateRoleDescription",
      "iam:TagRole",
      "iam:UntagRole",
    ]
    resources = [local.dev_role_arn_pattern]
  }

  statement {
    sid    = "ReadProjectRoles"
    effect = "Allow"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
    ]
    resources = [local.dev_role_arn_pattern]
  }

  statement {
    sid    = "ManageProjectPolicies"
    effect = "Allow"
    actions = [
      "iam:CreatePolicy",
      "iam:CreatePolicyVersion",
      "iam:DeletePolicy",
      "iam:DeletePolicyVersion",
      "iam:SetDefaultPolicyVersion",
      "iam:TagPolicy",
      "iam:UntagPolicy",
      "iam:GetPolicy",
      "iam:GetPolicyVersion",
      "iam:ListPolicyVersions",
    ]
    resources = [local.dev_policy_arn_pattern]
  }

  # --- Per-module service permissions live in apply_modules.tf as customer
  # --- managed policies attached to this role, one module at a time.

  # --- Explicit denies ------------------------------------------------------
  statement {
    sid    = "DenyChangesToPipelineIdentity"
    effect = "Deny"
    actions = [
      "iam:AddClientIDToOpenIDConnectProvider",
      "iam:AttachRolePolicy",
      "iam:CreatePolicyVersion",
      "iam:DeleteOpenIDConnectProvider",
      "iam:DeletePolicy",
      "iam:DeletePolicyVersion",
      "iam:DeleteRole",
      "iam:DeleteRolePermissionsBoundary",
      "iam:DeleteRolePolicy",
      "iam:DetachRolePolicy",
      "iam:PutRolePermissionsBoundary",
      "iam:PutRolePolicy",
      "iam:RemoveClientIDFromOpenIDConnectProvider",
      "iam:SetDefaultPolicyVersion",
      "iam:TagOpenIDConnectProvider",
      "iam:TagPolicy",
      "iam:TagRole",
      "iam:UntagOpenIDConnectProvider",
      "iam:UntagPolicy",
      "iam:UntagRole",
      "iam:UpdateAssumeRolePolicy",
      "iam:UpdateOpenIDConnectProviderThumbprint",
      "iam:UpdateRole",
      "iam:UpdateRoleDescription",
    ]
    resources = [
      aws_iam_openid_connect_provider.github.arn,
      aws_iam_role.apply.arn,
      aws_iam_role.plan.arn,
      aws_iam_policy.boundary.arn,
      aws_iam_policy.apply_auth.arn,
      aws_iam_policy.apply_storage.arn,
      aws_iam_policy.apply_data.arn,
      aws_iam_policy.apply_api.arn,
      aws_iam_policy.apply_observability.arn,
      aws_iam_policy.apply_scan.arn,
      aws_iam_policy.apply_workflow.arn,
      aws_iam_policy.apply_edge.arn,
      aws_iam_policy.apply_deploy.arn,
      aws_iam_policy.plan_dev_read.arn,
      aws_iam_policy.plan_data_read.arn,
      aws_iam_policy.plan_api_read.arn,
      aws_iam_policy.plan_scan_read.arn,
      aws_iam_policy.plan_workflow_read.arn,
      aws_iam_policy.plan_edge_read.arn,
      aws_iam_policy.plan_deploy_read.arn,
    ]
  }

  # A role under the boundary must never be able to drop it.
  statement {
    sid       = "DenyRemovingAnyPermissionsBoundary"
    effect    = "Deny"
    actions   = ["iam:DeleteRolePermissionsBoundary"]
    resources = ["*"] # The action applies to any role; the deny must not be limited by name.
  }

  statement {
    sid       = "DenyDeletingStateVersions"
    effect    = "Deny"
    actions   = ["s3:DeleteObjectVersion"]
    resources = ["${aws_s3_bucket.state.arn}/*"]
  }

  # The apply role may use the state key through S3 but never manage it.
  statement {
    sid    = "DenyStateKeyManagement"
    effect = "Deny"
    actions = [
      "kms:CreateAlias",
      "kms:CreateGrant",
      "kms:DeleteAlias",
      "kms:DisableKey",
      "kms:DisableKeyRotation",
      "kms:EnableKeyRotation",
      "kms:PutKeyPolicy",
      "kms:RevokeGrant",
      "kms:ScheduleKeyDeletion",
      "kms:TagResource",
      "kms:UntagResource",
      "kms:UpdateAlias",
    ]
    resources = [
      aws_kms_key.state.arn,
      aws_kms_alias.state.arn,
    ]
  }

  # The apply role may read and write state objects but never manage the
  # state bucket or the access log bucket themselves.
  statement {
    sid    = "DenyStateAndLogBucketManagement"
    effect = "Deny"
    actions = [
      "s3:DeleteBucket",
      "s3:DeleteBucketPolicy",
      "s3:PutBucketLogging",
      "s3:PutBucketPolicy",
      "s3:PutBucketPublicAccessBlock",
      "s3:PutBucketVersioning",
      "s3:PutEncryptionConfiguration",
      "s3:PutLifecycleConfiguration",
    ]
    resources = [
      aws_s3_bucket.state.arn,
      aws_s3_bucket.logs.arn,
    ]
  }
}

resource "aws_iam_role_policy" "apply" {
  name   = "apply"
  role   = aws_iam_role.apply.id
  policy = data.aws_iam_policy_document.apply.json
}
