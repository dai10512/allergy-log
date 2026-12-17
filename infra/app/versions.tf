terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # 状態（tfstate）は手元のファイル。地点の座標（SSM に入れる値）が平文で入るので、git には入れない（.gitignore 済み）。
  # DB のパスワードは RDS が Secrets Manager に作るので、tfstate には入らない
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
