# Plan-only tests that run offline: the AWS provider has fake credentials and
# makes no API call, and the account identity is overridden. Every run block
# must stay command = plan; the default is apply.
#
# These tests cover the scan_role_name input and the data key policy. They do
# not cover the uploads bucket policy: Terraform defers reading that policy
# document at plan time because it refers to resources that do not exist yet,
# even with overrides, so its content cannot be asserted here. It is checked
# through the rendered plan and the post-apply checklist in README.md.

provider "aws" {
  region                      = "ap-south-1"
  access_key                  = "test"
  secret_key                  = "test"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
}

variables {
  name_prefix    = "migrateiq-dev"
  scan_role_name = "migrateiq-guardduty-scan-dev"
}

override_data {
  target          = data.aws_caller_identity.current
  override_during = plan
  values = {
    account_id = "123456789012"
  }
}

run "key_policy_keeps_its_two_statements" {
  command = plan

  assert {
    condition = toset([
      for s in jsondecode(data.aws_iam_policy_document.data_key.json).Statement : s.Sid
    ]) == toset(["KeyAdministration", "UseKeyThroughS3InThisAccount"])
    error_message = "The data key policy must keep exactly its two statements: no statement for the scan role, because KMS rejects principals that do not exist yet."
  }

  assert {
    condition     = !strcontains(data.aws_iam_policy_document.data_key.json, "guardduty")
    error_message = "The key policy must not name the scan role."
  }
}

run "scan_role_name_accepts_the_bootstrap_name" {
  command = plan

  variables {
    scan_role_name = "migrateiq-guardduty-scan-dev"
  }

  assert {
    condition     = var.scan_role_name == "migrateiq-guardduty-scan-dev"
    error_message = "The bootstrap role name must be accepted."
  }
}

run "scan_role_name_rejects_a_path" {
  command = plan

  variables {
    scan_role_name = "path/migrateiq-guardduty-scan-dev"
  }

  expect_failures = [var.scan_role_name]
}

run "scan_role_name_rejects_spaces" {
  command = plan

  variables {
    scan_role_name = "scan role"
  }

  expect_failures = [var.scan_role_name]
}

run "scan_role_name_rejects_an_empty_name" {
  command = plan

  variables {
    scan_role_name = ""
  }

  expect_failures = [var.scan_role_name]
}
