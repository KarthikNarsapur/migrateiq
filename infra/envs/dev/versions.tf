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

  # The apply role may create a Cognito user pool, a KMS key or a DynamoDB
  # table only when the create request carries Project=<prefix> and
  # Environment=dev. The provider sends these default tags on CreateUserPool,
  # CreateKey and CreateTable. Removing or changing them makes those creates
  # fail with AccessDenied.
  default_tags {
    tags = merge(var.tags, {
      Project     = var.project_prefix
      Environment = "dev"
      ManagedBy   = "terraform"
    })
  }
}

# CloudFront-scope WAF web ACLs and CloudFront certificates exist only in
# us-east-1. The apply role's edge policy is written for that region. The same
# default tags are required there.
provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"

  default_tags {
    tags = merge(var.tags, {
      Project     = var.project_prefix
      Environment = "dev"
      ManagedBy   = "terraform"
    })
  }
}
