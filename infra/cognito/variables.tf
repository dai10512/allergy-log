variable "aws_region" {
  description = "ユーザープールを置くリージョン（例：ap-northeast-1）。.env の COGNITO_REGION と同じにする"
  type        = string
}

variable "aws_profile" {
  description = "AWS CLI のプロファイル名"
  type        = string
}

variable "name" {
  description = "ユーザープール・アプリクライアントの名前"
  type        = string
  default     = "allergy-log"
}

variable "domain_prefix" {
  description = "マネージドログインのドメインの前半（https://<これ>.auth.<リージョン>.amazoncognito.com）。世界で1つの名前。aws・amazon・cognito は使えない"
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", var.domain_prefix)) && !can(regex("aws|amazon|cognito", var.domain_prefix))
    error_message = "小文字・数字・ハイフンだけ（63文字まで）。aws・amazon・cognito を含めない。"
  }
}

variable "resource_server_identifier" {
  description = "リソースサーバーの識別子。スコープは <これ>/<mcp_scope_name> になり、.env の COGNITO_SCOPE に書く"
  type        = string
  default     = "allergy-log"
}

variable "mcp_scope_name" {
  description = "MCP サーバー用のスコープの名前"
  type        = string
  default     = "mcp"
}

variable "google_client_id" {
  description = "Google Cloud で作った OAuth クライアント（ウェブアプリ）の ID"
  type        = string
}

variable "google_client_secret" {
  description = "Google の OAuth クライアントのシークレット。ファイルに書かず、環境変数 TF_VAR_google_client_secret で渡す"
  type        = string
  sensitive   = true
}

variable "callback_urls" {
  description = "ログインのあとに戻る先（アプリクライアントのコールバック URL）"
  type        = list(string)
  default     = ["https://claude.ai/api/mcp/auth_callback"]
}

variable "access_token_minutes" {
  description = "アクセストークンの有効期間（分。5〜1440）"
  type        = number
  default     = 60

  validation {
    condition     = var.access_token_minutes >= 5 && var.access_token_minutes <= 1440
    error_message = "5〜1440 分にする。"
  }
}

variable "refresh_token_days" {
  description = "リフレッシュトークンの有効期間（日）。切れたら claude.ai でログインし直す"
  type        = number
  default     = 30
}

variable "web_origin" {
  description = "ブラウザで見る記録のページを出すサーバーの origin（https://<CloudFront のドメイン>。末尾の / なし）。空なら Web 用のアプリクライアントを作らない"
  type        = string
  default     = ""

  validation {
    condition     = var.web_origin == "" || can(regex("^https://[^/]+$", var.web_origin))
    error_message = "https:// で始まり、末尾に / を付けない origin にする"
  }
}
