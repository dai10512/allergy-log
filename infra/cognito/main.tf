# 段階4：MCP の HTTP のログイン（Amazon Cognito＋Google）。docs/TODO.md の「段階4：AWS・Google の用意」の 1・2・3・5・6

locals {
  scope = "${var.resource_server_identifier}/${var.mcp_scope_name}"
}

# 1. ユーザープール。自分でのサインアップは止める（ログインは Google だけ）
#    Google でログインした人は、初回に Cognito のユーザーが作られる。記録を読み書きできるのは users.cognito_sub に登録した人だけ
resource "aws_cognito_user_pool" "this" {
  name                = var.name
  deletion_protection = "ACTIVE"

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  # パスワードでのログインは使わない（アプリクライアントで Google だけにする）。回復の手段も要らない
  account_recovery_setting {
    recovery_mechanism {
      name     = "admin_only"
      priority = 1
    }
  }

  user_pool_tier = "ESSENTIALS"
}

# 2. マネージドログインのドメイン（https://<domain_prefix>.auth.<リージョン>.amazoncognito.com）
#    版1（従来のホストされた UI）。ログインの画面は Google に送るだけなので、見た目の設定（版2のブランディング）は要らない
resource "aws_cognito_user_pool_domain" "this" {
  domain                = var.domain_prefix
  user_pool_id          = aws_cognito_user_pool.this.id
  managed_login_version = 1
}

# 3. リソースサーバーとスコープ（allergy-log/mcp）。MCP サーバーは、このスコープを持つトークンだけを通す
resource "aws_cognito_resource_server" "mcp" {
  user_pool_id = aws_cognito_user_pool.this.id
  identifier   = var.resource_server_identifier
  name         = "${var.name} MCP"

  scope {
    scope_name        = var.mcp_scope_name
    scope_description = "allergy-log の MCP の道具（記録・一覧）を使う"
  }
}

# 5. Google を外部の IdP として足す。シークレットは TF_VAR_google_client_secret で渡す（tfstate には入る）
resource "aws_cognito_identity_provider" "google" {
  user_pool_id  = aws_cognito_user_pool.this.id
  provider_name = "Google"
  provider_type = "Google"

  provider_details = {
    client_id        = var.google_client_id
    client_secret    = var.google_client_secret
    authorize_scopes = "openid email profile"
  }

  attribute_mapping = {
    email    = "email"
    username = "sub"
  }
}

# 6. アプリクライアント（claude.ai のカスタムコネクタが使う）。シークレットあり・認可コード＋PKCE・IdP は Google だけ
resource "aws_cognito_user_pool_client" "claude" {
  name         = "${var.name}-claude"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret                      = true
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", local.scope]
  supported_identity_providers         = [aws_cognito_identity_provider.google.provider_name]
  callback_urls                        = var.callback_urls

  # パスワードなどでの直接のログインは許さない（リフレッシュだけ）
  explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH"]

  access_token_validity  = var.access_token_minutes
  id_token_validity      = var.access_token_minutes
  refresh_token_validity = var.refresh_token_days
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }

  enable_token_revocation       = true
  prevent_user_existence_errors = "ENABLED"

  # スコープは、リソースサーバーができてから付ける
  depends_on = [aws_cognito_resource_server.mcp]
}

# シークレットのないアプリクライアント（public client）。claude.ai に URL を貼るだけで繋がるようにするためのもの。
# MCP サーバーの /register（src/allergy_log/oauth_dcr.py）が、どの登録にもこの ID を返す。PKCE（S256）で守る。
# 設定は上の claude と同じ（シークレットがないことだけが違う）
resource "aws_cognito_user_pool_client" "public" {
  name         = "${var.name}-public"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", local.scope]
  supported_identity_providers         = [aws_cognito_identity_provider.google.provider_name]
  callback_urls                        = var.callback_urls

  explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH"]

  access_token_validity  = var.access_token_minutes
  id_token_validity      = var.access_token_minutes
  refresh_token_validity = var.refresh_token_days
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }

  enable_token_revocation       = true
  prevent_user_existence_errors = "ENABLED"

  depends_on = [aws_cognito_resource_server.mcp]
}

# ブラウザで見る記録のページ（/app。src/allergy_log/web.py）のためのアプリクライアント。シークレットなし・PKCE。
# スコープは openid だけ（MCP のスコープを持たないので、このトークンでは /mcp を使えない）。
# web_origin が空なら作らない
resource "aws_cognito_user_pool_client" "web" {
  count        = var.web_origin == "" ? 0 : 1
  name         = "${var.name}-web"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid"]
  supported_identity_providers         = [aws_cognito_identity_provider.google.provider_name]
  callback_urls                        = ["${var.web_origin}/app/callback"]
  logout_urls                          = ["${var.web_origin}/app/signed-out"]

  explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH"]

  access_token_validity  = var.access_token_minutes
  id_token_validity      = var.access_token_minutes
  refresh_token_validity = 1
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }

  enable_token_revocation       = true
  prevent_user_existence_errors = "ENABLED"
}
