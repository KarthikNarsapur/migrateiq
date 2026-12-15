terraform {
  backend "s3" {
    bucket       = "migrateiq-tfstate-056793557731-ap-south-1"
    key          = "bootstrap/terraform.tfstate"
    region       = "ap-south-1"
    encrypt      = true
    kms_key_id   = "arn:aws:kms:ap-south-1:056793557731:key/e2bdfcdd-87ff-460b-beb7-4617b2c8c8cc"
    use_lockfile = true
  }
}

