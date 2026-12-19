variable "aws_region" {
  description = "置くリージョン。Cognito（infra/cognito）と同じにする（例：ap-northeast-1）"
  type        = string
}

variable "aws_profile" {
  description = "AWS CLI のプロファイル名"
  type        = string
}

variable "name" {
  description = "リソースの名前の頭"
  type        = string
  default     = "allergy-log"
}

variable "image_tag" {
  description = "ECR に push したイメージのタグ（例：git のコミットの短い ID）。上書きできないタグにしているので、作り直したら新しいタグにする"
  type        = string
}

# ---- Cognito（infra/cognito の terraform output の値） ----

variable "cognito_user_pool_id" {
  description = "infra/cognito の cognito_user_pool_id"
  type        = string
}

variable "cognito_client_ids" {
  description = "infra/cognito の cognito_client_ids"
  type        = string
}

variable "cognito_public_client_id" {
  description = "infra/cognito の cognito_public_client_id。空なら DCR の窓口を出さない（Client ID とシークレットを手で入れる）"
  type        = string
  default     = ""
}

variable "cognito_login_domain" {
  description = "infra/cognito の login_domain（cognito_public_client_id を入れるときは必須）"
  type        = string
  default     = ""

  # 片方だけだと、コンテナが起動の時点で止まり、落ちては立ち上がるのを繰り返す
  validation {
    condition     = (var.cognito_public_client_id == "") == (var.cognito_login_domain == "") && (var.cognito_login_domain == "" || startswith(var.cognito_login_domain, "https://"))
    error_message = "cognito_public_client_id と cognito_login_domain は、両方入れるか両方空にする（login_domain は https://）"
  }
}

variable "redirect_uris" {
  description = "DCR で受け付ける戻り先。必ず infra/cognito の callback_urls と同じにする（違うと、登録は通っても Cognito で redirect_mismatch になる）"
  type        = list(string)
  default     = ["https://claude.ai/api/mcp/auth_callback"]

  validation {
    condition     = length(var.redirect_uris) > 0 && alltrue([for u in var.redirect_uris : startswith(u, "https://")])
    error_message = "redirect_uris は1つ以上の https の URL"
  }
}

variable "cognito_web_client_id" {
  description = "infra/cognito の cognito_web_client_id。空ならブラウザで見る記録のページ（/app）を出さない。使うときは cognito_public_client_id・cognito_login_domain も要る"
  type        = string
  default     = ""

  validation {
    condition     = var.cognito_web_client_id == "" || var.cognito_public_client_id != ""
    error_message = "cognito_web_client_id を使うときは cognito_public_client_id も入れる（cognito_login_domain も対で要る）"
  }
}

variable "cognito_scope" {
  description = "infra/cognito の cognito_scope"
  type        = string
  default     = "allergy-log/mcp"
}

# ---- 大きさ（費用に効く） ----

variable "vpc_cidr" {
  description = "VPC のアドレスの範囲"
  type        = string
  default     = "10.20.0.0/16"
}

variable "db_instance_class" {
  description = "RDS の大きさ"
  type        = string
  default     = "db.t4g.micro"
}

variable "db_engine_version" {
  description = "Postgres の版（手元の Docker と同じ 18）。小さい版上げは RDS が自動で行う"
  type        = string
  default     = "18"
}

variable "task_cpu" {
  description = "MCP サーバーのタスクの CPU（1024 = 1 vCPU）"
  type        = number
  default     = 256
}

variable "task_memory" {
  description = "MCP サーバーのタスクのメモリ（MiB）"
  type        = number
  default     = 512
}

variable "daily_schedule" {
  description = "天気の取得（allergy_log.daily）を動かす時刻（日本時間の cron）。朝7時の値が確定してから取る"
  type        = string
  default     = "cron(30 8 * * ? *)"
}

variable "log_retention_days" {
  description = "CloudWatch Logs に残す日数"
  type        = number
  default     = 30
}

variable "pollen_api_key_secret_arn" {
  description = "Google Pollen API の鍵を入れた Secrets Manager の秘密の ARN（値は鍵の文字列そのまま）。空なら花粉を取らない。鍵を tfstate に残さないため、秘密は Terraform の外で作る"
  type        = string
  default     = ""

  validation {
    condition     = var.pollen_api_key_secret_arn == "" || can(regex("^arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:.+-[A-Za-z0-9]{6}$", var.pollen_api_key_secret_arn))
    error_message = "pollen_api_key_secret_arn は空か、Secrets Manager の秘密の完全な ARN（末尾に -xxxxxx が付く）にする"
  }
}

variable "bedrock_model_id" {
  description = "/app の「AI に傾向を聞く」で使う Bedrock のモデル（例：anthropic.claude-haiku-5-5）。空なら分析を出さず、IAM の許可も作らない。使う前に、Bedrock のコンソールでモデルを使えるようにしておく"
  type        = string
  default     = ""

  validation {
    condition     = var.bedrock_model_id == "" || var.cognito_web_client_id != ""
    error_message = "bedrock_model_id を使うときは cognito_web_client_id（/app のページ）も要る"
  }
}

variable "bedrock_region" {
  description = "Bedrock を呼ぶリージョン（bedrock-mantle）"
  type        = string
  default     = "ap-northeast-1"
}
