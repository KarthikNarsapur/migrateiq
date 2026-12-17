# Plan-only tests for the data bucket lifecycle rules (T2-7). They run offline
# like scan_inputs.tftest.hcl: fake credentials, no API call, and the account
# identity is overridden. Every run block must stay command = plan.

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

run "uploads_expire_under_incoming_with_short_noncurrent_expiry" {
  command = plan

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.data["uploads"].rule :
      r.id == "expire-abandoned-uploads" && r.status == "Enabled" &&
      r.filter[0].prefix == "incoming/" && r.expiration[0].days == 7
    ])
    error_message = "Uploads under incoming/ must expire after 7 days by default."
  }

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.data["uploads"].rule :
      r.id == "expire-objects" && r.status == "Enabled" &&
      r.noncurrent_version_expiration[0].noncurrent_days == 1 &&
      r.abort_incomplete_multipart_upload[0].days_after_initiation == 1
    ])
    error_message = "The uploads bucket must expire noncurrent versions after 1 day and abort incomplete multipart uploads after 1 day."
  }

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.data["uploads"].rule :
      r.id == "remove-expired-delete-markers" && r.expiration[0].expired_object_delete_marker == true
    ])
    error_message = "The uploads bucket must remove expired delete markers."
  }
}

run "results_expire_after_retention_plus_margin" {
  command = plan

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.data["reports"].rule :
      r.id == "expire-orphaned-results" && r.status == "Enabled" &&
      r.filter[0].prefix == "results/" && r.expiration[0].days == 37
    ])
    error_message = "Results must expire after the 30-day retention plus the 7-day margin."
  }

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.data["reports"].rule :
      r.id == "expire-objects" && r.abort_incomplete_multipart_upload[0].days_after_initiation == 1 &&
      r.noncurrent_version_expiration[0].noncurrent_days == 1
    ])
    error_message = "The reports bucket must abort incomplete multipart uploads and expire noncurrent versions after 1 day."
  }
}

run "results_expiry_follows_the_retention_input" {
  command = plan

  variables {
    results_retention_days = 60
  }

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.data["reports"].rule :
      r.id == "expire-orphaned-results" && r.expiration[0].days == 67
    ])
    error_message = "Results expiry must follow results_retention_days."
  }
}

run "results_margin_must_be_positive" {
  command = plan

  variables {
    results_expiry_margin_days = 0
  }

  expect_failures = [var.results_expiry_margin_days]
}

run "results_expiry_must_not_exceed_the_bucket_backstop" {
  command = plan

  variables {
    results_retention_days = 85
  }

  expect_failures = [var.results_expiry_margin_days]
}

run "uploads_incoming_expiry_must_stay_above_the_queue_retention" {
  command = plan

  variables {
    uploads_incoming_expiration_days = 4
  }

  expect_failures = [var.uploads_incoming_expiration_days]
}

run "uploads_noncurrent_expiry_must_be_at_least_a_day" {
  command = plan

  variables {
    uploads_noncurrent_expiration_days = 0
  }

  expect_failures = [var.uploads_noncurrent_expiration_days]
}

run "reports_noncurrent_expiry_must_be_at_least_a_day" {
  command = plan

  variables {
    reports_noncurrent_expiration_days = 0
  }

  expect_failures = [var.reports_noncurrent_expiration_days]
}
