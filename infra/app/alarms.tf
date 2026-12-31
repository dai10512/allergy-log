# アラートと予算。通知先は SNS トピック1つ（メール）。
# - 費用：AWS Budgets（全体・Bedrock だけ）。実績 80%・100% と、予測 100%
# - 動き：CloudWatch アラーム（ALB・ECS・RDS・Bedrock・分析の失敗）
# 閾値は variables.tf の alarm_*・budget_*

locals {
  alert_actions = [aws_sns_topic.alerts.arn]

  # 実績 80%・100%、予測 100%
  budget_notifications = [
    { threshold = 80, type = "ACTUAL" },
    { threshold = 100, type = "ACTUAL" },
    { threshold = 100, type = "FORECASTED" },
  ]
}

# ---- 通知先 ----

resource "aws_sns_topic" "alerts" {
  name = "${var.name}-alerts"
}

# メールの購読は、届いた確認メールのリンクを押すまで有効にならない（README）
resource "aws_sns_topic_subscription" "alert_email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

data "aws_iam_policy_document" "alerts_topic" {
  # AWS Budgets が、このアカウントの予算からだけ送れる
  statement {
    sid       = "AllowBudgets"
    actions   = ["SNS:Publish"]
    resources = [aws_sns_topic.alerts.arn]
    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
  # CloudWatch アラームが、このアカウントのアラームからだけ送れる
  statement {
    sid       = "AllowCloudWatchAlarms"
    actions   = ["SNS:Publish"]
    resources = [aws_sns_topic.alerts.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn    = aws_sns_topic.alerts.arn
  policy = data.aws_iam_policy_document.alerts_topic.json
}

# ---- 費用（AWS Budgets） ----

resource "aws_budgets_budget" "total" {
  name         = "${var.name}-total-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_total_monthly_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = local.budget_notifications
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value.threshold
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value.type
      subscriber_sns_topic_arns  = local.alert_actions
      subscriber_email_addresses = var.alert_email == "" ? [] : [var.alert_email]
    }
  }

  depends_on = [aws_sns_topic_policy.alerts]
}

resource "aws_budgets_budget" "bedrock" {
  name         = "${var.name}-bedrock-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_bedrock_monthly_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "Service"
    values = var.budget_bedrock_services
  }

  dynamic "notification" {
    for_each = local.budget_notifications
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value.threshold
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value.type
      subscriber_sns_topic_arns  = local.alert_actions
      subscriber_email_addresses = var.alert_email == "" ? [] : [var.alert_email]
    }
  }

  depends_on = [aws_sns_topic_policy.alerts]
}

# ---- ALB ----

resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  alarm_name          = "${var.name}-alb-target-5xx"
  alarm_description   = "ALB のターゲット（アプリ）の 5xx が続いています"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = aws_lb.this.arn_suffix, TargetGroup = aws_lb_target_group.mcp.arn_suffix }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 3
  threshold           = var.alarm_alb_5xx_threshold
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alert_actions
}

resource "aws_cloudwatch_metric_alarm" "alb_no_healthy_hosts" {
  alarm_name          = "${var.name}-alb-no-healthy-hosts"
  alarm_description   = "ALB の健全なホスト（アプリのタスク）が 0 です"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HealthyHostCount"
  dimensions          = { LoadBalancer = aws_lb.this.arn_suffix, TargetGroup = aws_lb_target_group.mcp.arn_suffix }
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching" # 値が来ない＝ターゲットがいない
  alarm_actions       = local.alert_actions
}

# ---- ECS ----
# Container Insights は無効（ecs.tf）なので RunningTaskCount は使えない。
# 無料の AWS/ECS の CPUUtilization は、タスクが動いているときだけ値が出る。値が来ない＝動いているタスクが 0 とみなす

resource "aws_cloudwatch_metric_alarm" "ecs_no_running_task" {
  alarm_name          = "${var.name}-ecs-no-running-task"
  alarm_description   = "ECS サービスの動いているタスクが 0 です（CPU のメトリクスが途絶えた）"
  namespace           = "AWS/ECS"
  metric_name         = "CPUUtilization"
  dimensions          = { ClusterName = aws_ecs_cluster.this.name, ServiceName = aws_ecs_service.mcp.name }
  statistic           = "SampleCount"
  period              = 60
  evaluation_periods  = 5
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = local.alert_actions
}

# ---- RDS ----

resource "aws_cloudwatch_metric_alarm" "rds_free_storage" {
  alarm_name          = "${var.name}-rds-free-storage-low"
  alarm_description   = "RDS の空き容量が少なくなっています"
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.this.identifier }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 3
  threshold           = var.alarm_rds_free_storage_min_bytes
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "missing"
  alarm_actions       = local.alert_actions
}

resource "aws_cloudwatch_metric_alarm" "rds_cpu" {
  alarm_name          = "${var.name}-rds-cpu-high"
  alarm_description   = "RDS の CPU 使用率が高い状態が続いています"
  namespace           = "AWS/RDS"
  metric_name         = "CPUUtilization"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.this.identifier }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = var.alarm_rds_cpu_percent
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "missing"
  alarm_actions       = local.alert_actions
}

# ---- Bedrock ----
# 公式のメトリクス（AWS/Bedrock の Invocations。モデルごと）で数える。
# アプリのログ（「傾向の分析を頼みました」）は、メトリクスにはせず、調べるときの手がかりにする

resource "aws_cloudwatch_metric_alarm" "bedrock_inferences" {
  count               = var.bedrock_model_id == "" ? 0 : 1
  alarm_name          = "${var.name}-bedrock-inferences-per-hour"
  alarm_description   = "Bedrock の推論が、1時間に ${var.alarm_bedrock_inferences_per_hour} 回を超えました"
  namespace           = "AWS/Bedrock"
  metric_name         = "Invocations"
  dimensions          = { ModelId = var.bedrock_model_id }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = var.alarm_bedrock_inferences_per_hour
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alert_actions
}

# 分析の失敗：analysis.py の警告ログ（Bedrock の分析に失敗しました／Bedrock につながりませんでした）を数える。ログには中身も利用者も出ない
resource "aws_cloudwatch_log_metric_filter" "analysis_failures" {
  count          = var.bedrock_model_id == "" ? 0 : 1
  name           = "${var.name}-analysis-failures"
  log_group_name = aws_cloudwatch_log_group.this.name
  pattern        = "?\"Bedrock の分析に失敗しました\" ?\"Bedrock につながりませんでした\""

  metric_transformation {
    name          = "AnalysisFailures"
    namespace     = "${var.name}/App"
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "analysis_failures" {
  count               = var.bedrock_model_id == "" ? 0 : 1
  alarm_name          = "${var.name}-analysis-failures"
  alarm_description   = "「AI に傾向を聞く」の失敗（分析できませんでした）が続いています"
  namespace           = "${var.name}/App"
  metric_name         = "AnalysisFailures"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = var.alarm_analysis_failures_per_hour
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alert_actions

  depends_on = [aws_cloudwatch_log_metric_filter.analysis_failures]
}

# DB への接続の失敗：repository.py の警告ログ（DB に繋がりませんでした）を数える。パスワードが替わって入れなくなったときなど
resource "aws_cloudwatch_log_metric_filter" "db_connect_failures" {
  name           = "${var.name}-db-connect-failures"
  log_group_name = aws_cloudwatch_log_group.this.name
  pattern        = "\"DB に繋がりませんでした\""

  metric_transformation {
    name          = "DbConnectFailures"
    namespace     = "${var.name}/App"
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "db_connect_failures" {
  alarm_name          = "${var.name}-db-connect-failures"
  alarm_description   = "アプリが DB に繋がらない状態が続いています"
  namespace           = "${var.name}/App"
  metric_name         = "DbConnectFailures"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = var.alarm_db_connect_failures_per_hour
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alert_actions

  depends_on = [aws_cloudwatch_log_metric_filter.db_connect_failures]
}
