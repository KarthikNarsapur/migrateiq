terraform {
  required_version = "1.15.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.aws_region

  # The apply role may create a Cognito user pool or a KMS key only when the
  # create request carries Project=<prefix> and Environment=dev. The provider
  # sends these default tags on CreateUserPool and CreateKey. Removing or
  # changing them makes those creates fail with AccessDenied.
  default_tags {
    tags = merge(var.tags, {
      Project     = var.project_prefix
      Environment = "dev"
      ManagedBy   = "terraform"
    })
  }
}
