# .env と claude.ai のカスタムコネクタに入れる値。シークレットは `terraform output -raw client_secret` で見る

output "cognito_region" {
  description = ".env の COGNITO_REGION"
  value       = var.aws_region
}

output "cognito_user_pool_id" {
  description = ".env の COGNITO_USER_POOL_ID"
  value       = aws_cognito_user_pool.this.id
}

output "cognito_client_ids" {
  description = ".env の COGNITO_CLIENT_IDS（claude.ai のカスタムコネクタの OAuth Client ID にも入れる）"
  value       = aws_cognito_user_pool_client.claude.id
}

output "cognito_scope" {
  description = ".env の COGNITO_SCOPE"
  value       = local.scope
}

output "issuer" {
  description = "トークンの iss（OIDC の設定は <これ>/.well-known/openid-configuration）"
  value       = "https://cognito-idp.${var.aws_region}.amazonaws.com/${aws_cognito_user_pool.this.id}"
}

output "login_domain" {
  description = "マネージドログインのドメイン"
  value       = "https://${aws_cognito_user_pool_domain.this.domain}.auth.${var.aws_region}.amazoncognito.com"
}

output "google_redirect_uri" {
  description = "Google の OAuth クライアントの「承認済みのリダイレクト URI」"
  value       = "https://${aws_cognito_user_pool_domain.this.domain}.auth.${var.aws_region}.amazoncognito.com/oauth2/idpresponse"
}

output "client_secret" {
  description = "claude.ai のカスタムコネクタの OAuth Client Secret"
  value       = aws_cognito_user_pool_client.claude.client_secret
  sensitive   = true
}

output "cognito_public_client_id" {
  description = "シークレットのないアプリクライアント（infra/app の cognito_public_client_id。claude.ai に URL だけで繋ぐため）"
  value       = aws_cognito_user_pool_client.public.id
}

output "cognito_web_client_id" {
  description = "ブラウザで見る記録のページ用のアプリクライアント（infra/app の cognito_web_client_id）。web_origin が空なら空"
  value       = try(aws_cognito_user_pool_client.web[0].id, "") # coalesce は全部が空だとエラーになるので使わない
}
