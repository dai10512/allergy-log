# Cognito（段階4のログイン）

MCP の HTTP のログイン（Amazon Cognito＋Google）を Terraform で作る。作るもの：ユーザープール（自分でのサインアップなし）・マネージドログインのドメイン・リソースサーバーとスコープ `allergy-log/mcp`・Google の IdP・claude.ai 用のアプリクライアント（シークレットあり・認可コード＋PKCE）。

**`terraform apply` は AWS に変更が出る。実行前に確認する。**

## 手順

1. ドメインの名前（`domain_prefix`）を決める。Google のリダイレクト URI は `https://<domain_prefix>.auth.<リージョン>.amazoncognito.com/oauth2/idpresponse` になる
2. Google Cloud で OAuth クライアント（ウェブアプリ）を作る。承認済みのリダイレクト URI に 1 の URI を入れる。同意画面は「テスト」のまま、テストユーザーに自分だけを入れる
3. 変数を用意する

   ```sh
   cp terraform.tfvars.example terraform.tfvars   # 値を入れる（git には入らない）
   export TF_VAR_google_client_secret=...         # Google のシークレットはファイルに書かない
   ```

4. 作る

   ```sh
   terraform init
   terraform plan -out tfplan
   terraform apply tfplan
   ```

5. 出力を `.env` に写す：`cognito_region`・`cognito_user_pool_id`・`cognito_client_ids`・`cognito_scope` → `COGNITO_REGION`・`COGNITO_USER_POOL_ID`・`COGNITO_CLIENT_IDS`・`COGNITO_SCOPE`
6. claude.ai のカスタムコネクタ（段階5）には、`cognito_client_ids` と `terraform output -raw client_secret` を入れる
7. 一度ログインして、自分の `sub` を `users.cognito_sub` に登録する（リポジトリの README の「認証（Cognito）」）

## 気をつけること

- **tfstate に、Google のシークレットとアプリクライアントのシークレットが平文で入る。** `terraform.tfstate` は git に入れない（`.gitignore` 済み）。消すと作り直しになるので、暗号化して控えを取る
- ユーザープールは消せないようにしてある（`deletion_protection = "ACTIVE"`）。消すときは、先に `INACTIVE` にして apply する
- Google でログインできる人なら、だれでも Cognito のユーザーにはなれる（記録を読み書きできるのは `users.cognito_sub` に登録した人だけ）。Cognito の側でも絞るかは `docs/TODO.md` の段階4の 8
