# Partial backend configuration. The state bucket name and state KMS key ARN
# are not committed here; supply them at init time:
#
#   terraform init \
#     -backend-config="bucket=<state bucket name>" \
#     -backend-config="kms_key_id=<state KMS key ARN>"
#
# Both values are outputs of infra/bootstrap. CI reads them from the repository
# variables TF_STATE_BUCKET and TF_STATE_KMS_KEY_ARN.
terraform {
  backend "s3" {
    key          = "envs/dev/terraform.tfstate"
    region       = "ap-south-1"
    encrypt      = true
    use_lockfile = true
  }
}
