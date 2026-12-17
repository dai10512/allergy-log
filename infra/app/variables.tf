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

variable "cognito_scope" {
  description = "infra/cognito の cognito_scope"
  type        = string
  default     = "allergy-log/mcp"
}

# ---- 天気を取る地点（個人の情報。tfvars にだけ書く） ----

variable "location_lat" {
  description = "天気を取る地点の緯度（.env の LOCATION_LAT）。SSM のパラメータ（SecureString）に入れて、タスクに渡す"
  type        = string
  sensitive   = true
}

variable "location_lon" {
  description = "天気を取る地点の経度（.env の LOCATION_LON）"
  type        = string
  sensitive   = true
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
