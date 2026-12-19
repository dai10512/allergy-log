# 内部の ALB（外からは直接届かない）。CloudFront の VPC オリジンからだけ入ってくる。
# MCP の道（/mcp）と、保護されたリソースのメタデータ（/.well-known/oauth-protected-resource/mcp）、
# DCR の窓口（/.well-known/oauth-authorization-server・/register）、ログインの入口（/authorize・/token・/terms・/privacy）、
# ブラウザで見る記録のページ（/app・/app/*。cognito_web_client_id があるときだけ）だけを通し、ほかは 404。

locals {
  app_port = 8766
}

resource "aws_lb" "this" {
  name                       = var.name
  internal                   = true
  load_balancer_type         = "application"
  subnets                    = aws_subnet.private[*].id
  security_groups            = [aws_security_group.alb.id]
  drop_invalid_header_fields = true
  idle_timeout               = 60
}

resource "aws_lb_target_group" "mcp" {
  name        = "${var.name}-mcp"
  port        = local.app_port
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = aws_vpc.this.id

  deregistration_delay = 10 # 1台だけで、要求は1回で終わる（stateless）ので、長く待たない

  health_check {
    path                = "/healthz"
    matcher             = "200"
    interval            = 30
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "not found"
      status_code  = "404"
    }
  }
}

resource "aws_lb_listener_rule" "mcp" {
  listener_arn = aws_lb_listener.http.arn
  priority     = 10

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.mcp.arn
  }

  condition {
    path_pattern {
      # /register と認可サーバーのメタデータは、DCR（src/allergy_log/oauth_dcr.py）の窓口。条件の値は5つまで
      values = ["/mcp", "/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server", "/register"]
    }
  }
}

# ログインの入口（同意画面）・トークンの中継・規約の画面（src/allergy_log/signup.py）。上のルールは条件の値が5つまでなので分ける
resource "aws_lb_listener_rule" "signup" {
  listener_arn = aws_lb_listener.http.arn
  priority     = 11

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.mcp.arn
  }

  condition {
    path_pattern {
      values = ["/authorize", "/token", "/terms", "/privacy"]
    }
  }
}

# ブラウザで見る記録のページ（src/allergy_log/web.py）。ログイン・戻り先・ログアウト・データの API もこの下
resource "aws_lb_listener_rule" "web" {
  listener_arn = aws_lb_listener.http.arn
  priority     = 12

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.mcp.arn
  }

  condition {
    path_pattern {
      values = ["/app", "/app/*"]
    }
  }
}
