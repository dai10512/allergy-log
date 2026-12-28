terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # 状態（tfstate）は S3（infra/github-terraform.yaml）。バケットの名前は init のときに -backend-config で渡す。
  # メールアドレスなどが平文で入るので、git には入れない（.gitignore 済み）。
  # DB のパスワードは RDS が Secrets Manager に作るので、tfstate には入らない
  backend "s3" {
    key          = "app/terraform.tfstate"
    region       = "ap-northeast-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project   = "allergy-log"
      ManagedBy = "terraform"
    }
  }
}
