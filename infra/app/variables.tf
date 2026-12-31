variable "aws_region" {
  description = "置くリージョン。Cognito（infra/cognito）と同じにする（例：ap-northeast-1）"
  type        = string
}

variable "name" {
  description = "リソースの名前の頭"
  type        = string
  default     = "allergy-log"
}

variable "initial_image_tag" {
  description = "初めて作るときだけ入れる、ECR に push したイメージのタグ。2回目からは空にする（空なら、今動いているイメージのまま。版を上げるのは配信の仕事）"
  type        = string
  default     = ""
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
  description = "/app の「AI に傾向を聞く」で使う Bedrock のモデル（例：jp.anthropic.claude-sonnet-4-6。日本の中だけで動かす推論プロファイルの ID）。空なら分析を出さず、IAM の許可も作らない。使う前に、Bedrock のコンソールでモデルを使えるようにしておく"
  type        = string
  default     = ""

  validation {
    condition     = var.bedrock_model_id == "" || var.cognito_web_client_id != ""
    error_message = "bedrock_model_id を使うときは cognito_web_client_id（/app のページ）も要る"
  }

  validation {
    condition     = var.bedrock_model_id == "" || startswith(var.bedrock_model_id, "jp.anthropic.claude-")
    error_message = "bedrock_model_id は jp.anthropic.claude- で始まる推論プロファイルの ID にする（IAM の許可を日本の中だけにしているため）"
  }
}

variable "bedrock_region" {
  description = "Bedrock を呼ぶリージョン（bedrock-runtime）"
  type        = string
  default     = "ap-northeast-1"
}

# ---- Bedrock の使いすぎの制限（アプリ側。src/allergy_log/analysis.py） ----

variable "bedrock_max_per_user_per_day" {
  description = "「AI に傾向を聞く」の、1人あたりの1日（24時間）の上限回数（環境変数 BEDROCK_MAX_PER_DAY）"
  type        = number
  default     = 20

  validation {
    condition     = var.bedrock_max_per_user_per_day >= 1
    error_message = "bedrock_max_per_user_per_day は 1 以上にする"
  }
}

variable "bedrock_max_total_per_day" {
  description = "「AI に傾向を聞く」の、全員の合計の1日（24時間）の上限回数（環境変数 BEDROCK_MAX_TOTAL_PER_DAY）。超えると、利用者に「今日はこれ以上使えません」を返す"
  type        = number
  default     = 100

  validation {
    condition     = var.bedrock_max_total_per_day >= 1
    error_message = "bedrock_max_total_per_day は 1 以上にする"
  }
}

# ---- アラート・予算（alarms.tf） ----

variable "alert_email" {
  description = "アラート・予算の通知を送るメールアドレス。空なら SNS トピックだけ作り、購読は作らない。購読したあと、届いた確認メールのリンクを押す必要がある"
  type        = string
  default     = ""
}

variable "budget_total_monthly_usd" {
  description = "アカウント全体の月の予算（USD）。実績 80%・100% と、予測 100% で通知する"
  type        = number
  default     = 10
}

variable "budget_bedrock_monthly_usd" {
  description = "Bedrock だけの月の予算（USD）。実績 80%・100% と、予測 100% で通知する"
  type        = number
  default     = 3
}

variable "budget_bedrock_services" {
  description = "Bedrock の予算で数える、請求の Service の名前（Cost Explorer の「サービス」の値と完全に同じにする）。Anthropic のモデルは「<モデル名> (Amazon Bedrock Edition)」の名前で請求されることがある。請求に出た名前を Cost Explorer で見て合わせる"
  type        = list(string)
  default     = ["Amazon Bedrock", "Claude Sonnet 4.6 (Amazon Bedrock Edition)", "Claude Sonnet 5.5 (Amazon Bedrock Edition)", "Claude Haiku 5.5 (Amazon Bedrock Edition)"]
}

variable "alarm_alb_5xx_threshold" {
  description = "ALB のターゲットの 5xx が、5分で何件を超えたら（3回続けて）アラームにするか"
  type        = number
  default     = 5
}

variable "alarm_rds_free_storage_min_bytes" {
  description = "RDS の空き容量がこれ（バイト）を下回ったらアラーム。既定は 2 GiB"
  type        = number
  default     = 2147483648
}

variable "alarm_rds_cpu_percent" {
  description = "RDS の CPU 使用率（%）が、15分続けてこれを超えたらアラーム"
  type        = number
  default     = 80
}

variable "alarm_bedrock_inferences_per_hour" {
  description = "Bedrock の推論が、1時間にこの回数を超えたらアラーム（公式メトリクス AWS/Bedrock の Invocations）"
  type        = number
  default     = 30
}

variable "alarm_analysis_failures_per_hour" {
  description = "分析の失敗（ログに出る警告）が、1時間にこの回数以上になったらアラーム"
  type        = number
  default     = 5
}

variable "alarm_db_connect_failures_per_hour" {
  description = "DB への接続の失敗（ログに出る警告）が、1時間にこの回数以上になったらアラーム"
  type        = number
  default     = 2
}
