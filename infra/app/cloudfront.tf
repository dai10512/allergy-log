# CloudFront：claude.ai が繋ぐ公開の口（https://xxxx.cloudfront.net/mcp）。独自のドメインなしで、URL が固定になる。
# 内部の ALB へは VPC オリジンで繋ぐ（ALB を外に開かない）。CloudFront から ALB までは AWS の中の通信で、HTTP
# キャッシュはしない。Authorization（Cognito のトークン）と Host（xxxx.cloudfront.net。アプリが Host を確かめる）をそのまま渡す

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_origin_request_policy" "all_viewer" {
  name = "Managed-AllViewer"
}

resource "aws_cloudfront_vpc_origin" "alb" {
  vpc_origin_endpoint_config {
    name                   = var.name
    arn                    = aws_lb.this.arn
    http_port              = 80
    https_port             = 443
    origin_protocol_policy = "http-only"

    origin_ssl_protocols {
      items    = ["TLSv1.2"]
      quantity = 1
    }
  }
}

resource "aws_cloudfront_distribution" "this" {
  enabled         = true
  comment         = var.name
  price_class     = "PriceClass_200" # 日本を含む
  http_version    = "http2"
  is_ipv6_enabled = true

  origin {
    origin_id   = "alb"
    domain_name = aws_lb.this.dns_name

    vpc_origin_config {
      vpc_origin_id            = aws_cloudfront_vpc_origin.alb.id
      origin_read_timeout      = 60 # 記録のときに天気の API を待つことがある
      origin_keepalive_timeout = 5
    }
  }

  default_cache_behavior {
    target_origin_id         = "alb"
    viewer_protocol_policy   = "https-only"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "PATCH", "POST", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer.id
    compress                 = false
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  # 独自のドメインがないので、CloudFront の既定の証明書（*.cloudfront.net）
  viewer_certificate {
    cloudfront_default_certificate = true
  }
}
