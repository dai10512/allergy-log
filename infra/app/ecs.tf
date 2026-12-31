# ECS（Fargate・ARM）。MCP サーバーを1台常に動かし、天気の取得（daily）と表の作成（db_init）は同じイメージで1回きりのタスクにする

# どの版を出すかは、配信（scripts/deploy_ecs.py。main へのマージで GitHub Actions が動かす）が決める。
# Terraform は、今動いているイメージを読んでそのまま使う。apply しても、前の版に戻ることはない。
# 初めて作るとき（まだサービスがない）だけ、var.initial_image_tag のイメージを使う
data "aws_ecs_service" "running" {
  count        = var.initial_image_tag == "" ? 1 : 0
  cluster_arn  = "arn:aws:ecs:${var.aws_region}:${data.aws_caller_identity.current.account_id}:cluster/${var.name}"
  service_name = "${var.name}-mcp"
}

data "aws_ecs_container_definition" "running" {
  count           = var.initial_image_tag == "" ? 1 : 0
  task_definition = data.aws_ecs_service.running[0].task_definition
  container_name  = "mcp"
}

locals {
  initial_image = "${aws_ecr_repository.this.repository_url}:${var.initial_image_tag}"
  image         = var.initial_image_tag == "" ? data.aws_ecs_container_definition.running[0].image : local.initial_image

  public_url = "https://${aws_cloudfront_distribution.this.domain_name}/mcp"
  db_secret  = aws_db_instance.this.master_user_secret[0].secret_arn

  # DB と地点：どのタスクにも渡す。ユーザー名・パスワードは Secrets Manager、地点は SSM から ECS が埋める
  db_environment = [
    { name = "POSTGRES_HOST", value = aws_db_instance.this.address },
    { name = "POSTGRES_PORT", value = tostring(aws_db_instance.this.port) },
    { name = "POSTGRES_DB", value = aws_db_instance.this.db_name },
    { name = "PGSSLMODE", value = "require" },
    { name = "PGCONNECT_TIMEOUT", value = "10" },
  ]
  db_secrets = [
    { name = "POSTGRES_USER", valueFrom = "${local.db_secret}:username::" },
    { name = "POSTGRES_PASSWORD", valueFrom = "${local.db_secret}:password::" },
  ]
  # 花粉（Google Pollen API）の鍵。秘密の ARN が空なら渡さない（アプリは花粉を取らず、天気だけ）
  pollen_secrets = var.pollen_api_key_secret_arn == "" ? [] : [
    { name = "GOOGLE_POLLEN_API_KEY", valueFrom = var.pollen_api_key_secret_arn },
  ]
  app_secrets = concat(local.db_secrets, local.pollen_secrets)
  log_configuration = {
    logDriver = "awslogs"
    options = {
      awslogs-group         = aws_cloudwatch_log_group.this.name
      awslogs-region        = var.aws_region
      awslogs-stream-prefix = "ecs"
    }
  }
}

resource "aws_ecs_cluster" "this" {
  name = var.name

  setting {
    name  = "containerInsights"
    value = "disabled" # 費用を抑える。要るときに有効にする
  }
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/ecs/${var.name}"
  retention_in_days = var.log_retention_days
}

# ---- 実行ロール（ECS がイメージを取り、秘密情報を埋め、ログを書くため） ----

data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.name}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = compact([local.db_secret, var.pollen_api_key_secret_arn])
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

# ---- MCP サーバーのタスクロール（コンテナの中のアプリが AWS を呼ぶ権限） ----
# 退会（src/allergy_log/account.py）で、その人の Cognito のユーザーを消す。
# bedrock_model_id があれば、/app の傾向の分析で Bedrock を呼ぶ（下の task_bedrock）

data "aws_caller_identity" "current" {}

resource "aws_iam_role" "task" {
  name               = "${var.name}-ecs-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "task_cognito" {
  statement {
    actions   = ["cognito-idp:AdminDeleteUser"]
    resources = ["arn:aws:cognito-idp:${var.aws_region}:${data.aws_caller_identity.current.account_id}:userpool/${var.cognito_user_pool_id}"]
  }
}

resource "aws_iam_role_policy" "task_cognito" {
  name   = "cognito-delete-user"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_cognito.json
}

# DB のパスワードは RDS が7日ごとに替える。動いている間に替わったら、アプリが取り直す（src/allergy_log/repository.py の connect）
data "aws_iam_policy_document" "task_db_secret" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.db_secret]
  }
}

resource "aws_iam_role_policy" "task_db_secret" {
  name   = "db-secret"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_db_secret.json
}

# /app の「AI に傾向を聞く」（src/allergy_log/analysis.py）。Bedrock の Claude（bedrock-runtime）を呼ぶだけ。
# bedrock_model_id が空なら作らない。日本の中だけで動かす推論プロファイル（jp.）を使うので、プロファイルと、行き先（東京・大阪）のモデルの両方を許可する。
# モデルは Claude なら何でもよい（bedrock_model_id を変えるだけで替えられる）
locals {
  bedrock_profile_arn = "arn:aws:bedrock:${var.bedrock_region}:${data.aws_caller_identity.current.account_id}:inference-profile/jp.anthropic.claude-*"
}

data "aws_iam_policy_document" "task_bedrock" {
  count = var.bedrock_model_id == "" ? 0 : 1
  statement {
    actions   = ["bedrock:InvokeModel"]
    resources = [local.bedrock_profile_arn]
  }
  statement {
    actions   = ["bedrock:InvokeModel"]
    resources = [for r in ["ap-northeast-1", "ap-northeast-3"] : "arn:aws:bedrock:${r}::foundation-model/anthropic.claude-*"]
    condition {
      test     = "ArnLike"
      variable = "bedrock:InferenceProfileArn"
      values   = [local.bedrock_profile_arn]
    }
  }
}

resource "aws_iam_role_policy" "task_bedrock" {
  count  = var.bedrock_model_id == "" ? 0 : 1
  name   = "bedrock-analysis"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_bedrock[0].json
}

# ---- MCP サーバー ----

resource "aws_ecs_task_definition" "mcp" {
  family                   = "${var.name}-mcp"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.task_cpu
  memory                   = var.task_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  track_latest             = true # 配信が登録した新しい版を、今の状態として読む

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([{
    name                   = "mcp"
    image                  = local.image
    essential              = true
    readonlyRootFilesystem = true
    portMappings           = [{ containerPort = local.app_port, protocol = "tcp" }]
    environment = concat(local.db_environment, [
      { name = "POSTGRES_SECRET_ARN", value = local.db_secret }, # パスワードが替わったら、ここから取り直す
      { name = "MCP_TRANSPORT", value = "http" },
      { name = "MCP_HOST", value = "0.0.0.0" },
      { name = "MCP_PORT", value = tostring(local.app_port) },
      { name = "MCP_PUBLIC_URL", value = local.public_url },
      { name = "COGNITO_REGION", value = var.aws_region },
      { name = "COGNITO_USER_POOL_ID", value = var.cognito_user_pool_id },
      { name = "COGNITO_CLIENT_IDS", value = join(",", compact([var.cognito_client_ids, var.cognito_public_client_id])) },
      { name = "COGNITO_SCOPE", value = var.cognito_scope },
      { name = "COGNITO_PUBLIC_CLIENT_ID", value = var.cognito_public_client_id },
      { name = "COGNITO_LOGIN_DOMAIN", value = var.cognito_login_domain },
      { name = "COGNITO_WEB_CLIENT_ID", value = var.cognito_web_client_id },
      { name = "BEDROCK_MODEL_ID", value = var.bedrock_model_id },
      { name = "BEDROCK_REGION", value = var.bedrock_region },
      { name = "BEDROCK_MAX_PER_DAY", value = tostring(var.bedrock_max_per_user_per_day) },
      { name = "BEDROCK_MAX_TOTAL_PER_DAY", value = tostring(var.bedrock_max_total_per_day) },
      { name = "MCP_REDIRECT_URIS", value = join(",", var.redirect_uris) },
    ])
    secrets          = local.app_secrets
    logConfiguration = local.log_configuration
  }])
}

resource "aws_ecs_service" "mcp" {
  name            = "${var.name}-mcp"
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.mcp.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  health_check_grace_period_seconds = 30

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = true # NAT を使わずに外へ出るため。入ってくるのはセキュリティグループで ALB からだけ
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.mcp.arn
    container_name   = "mcp"
    container_port   = local.app_port
  }

  depends_on = [aws_lb_listener_rule.mcp]
}

# ---- 1回きりのタスク：天気の取得（毎日）・表の作成（最初に1回。README） ----

resource "aws_ecs_task_definition" "job" {
  family                   = "${var.name}-job"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  track_latest             = true # 配信が登録した新しい版を、今の状態として読む

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([{
    name                   = "job"
    image                  = local.image
    essential              = true
    readonlyRootFilesystem = true
    command                = ["python", "-m", "allergy_log.daily"]
    environment            = local.db_environment
    secrets                = local.app_secrets
    logConfiguration       = local.log_configuration
  }])
}
