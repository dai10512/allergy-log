terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # 状態（tfstate）は手元のファイル。Google のクライアントシークレットとアプリクライアントのシークレットが平文で入るので、
  # git には入れない（.gitignore 済み）。リモート（S3 など）に移すなら、暗号化とアクセスの絞り込みをしてから
}

provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  default_tags {
    tags = {
      Project   = "allergy-log"
      ManagedBy = "terraform"
    }
  }
}
