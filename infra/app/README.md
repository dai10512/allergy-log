# infra/app：MCP サーバーを AWS（ECS Fargate・RDS・CloudFront）で動かす

claude.ai のカスタムコネクタから `https://xxxx.cloudfront.net/mcp` に繋ぐ。独自のドメインは要らない。
ログイン（Cognito）は `infra/cognito/` で先に作っておく。

```
claude.ai ─https─▶ CloudFront ─VPC オリジン─▶ 内部の ALB（プライベート）─▶ ECS Fargate（MCP サーバー）─▶ RDS Postgres（プライベート）
                                                                          └ 毎日 8:30 に天気の取得（EventBridge Scheduler → 1回きりのタスク）
```

| 部品 | 中身 |
|---|---|
| ネットワーク | VPC・2つの AZ。NAT は使わない（タスクに公開の IP を持たせて外へ出る。入ってくるのは ALB からだけ） |
| ALB | 内部（外から直接届かない）。`/mcp`・`/.well-known/oauth-protected-resource/mcp`・DCR の窓口（`/.well-known/oauth-authorization-server`・`/register`）・ログインの入口（`/authorize`・`/token`・`/terms`・`/privacy`）だけを通し、ほかは 404 |
| ECS | ARM の Fargate（0.25 vCPU・512 MiB）で1台。ルートのファイルシステムは読み取りだけ |
| RDS | Postgres 18・db.t4g.micro・暗号化・バックアップ7日・削除保護。パスワードは RDS が Secrets Manager に作る |
| 秘密情報 | DB のユーザー名・パスワード（Secrets Manager）を、ECS がタスクの環境変数に埋める。住まいの地点は AWS には預けず、claude.ai で市区町村を登録する（`set_home_area`） |

月の費用の目安（東京・推測）：ALB 約 20 ドル、RDS 約 20 ドル、Fargate 約 8 ドル、公開の IPv4 約 4 ドル、ほか数ドルで、合わせて 50 ドル前後。

## 手順（✅ は AWS に変更が出る。実行の前に確かめる）

1. ✅ `infra/cognito/` を apply し、`terraform output` の値を控える
2. `cp terraform.tfvars.example terraform.tfvars` で値を入れる（`image_tag` は、これから push するタグ）
3. `terraform init` → `terraform validate` → `terraform plan`
4. ✅ ECR だけ先に作る：`terraform apply -target=aws_ecr_repository.this -target=aws_ecr_lifecycle_policy.this`
5. ✅ イメージを作って push する（リポジトリの根から）
   ```
   aws ecr get-login-password --profile <プロファイル> | docker login --username AWS --password-stdin <ecr_repository_url のホスト>
   docker build --platform linux/arm64 -t <ecr_repository_url>:<image_tag> .
   docker push <ecr_repository_url>:<image_tag>
   ```
6. ✅ `terraform apply`（RDS は作るのに10分ほどかかる）
7. ✅ 表を作る（1回だけ。`job` のタスクの命令を差し替えて動かす）
   ```
   aws ecs run-task --cluster <cluster_name> --task-definition <job_task_definition> --launch-type FARGATE \
     --network-configuration "<run_task_network>" \
     --overrides '{"containerOverrides":[{"name":"job","command":["python","-m","allergy_log.db_init"]}]}'
   ```
8. claude.ai のカスタムコネクタに `mcp_url` を入れ、Google でログインする。`terraform.tfvars` に `cognito_public_client_id`・`cognito_login_domain`（`infra/cognito` の output の `cognito_public_client_id`・`login_domain`）を入れていれば URL だけで繋がる。入れていなければ、「詳細設定」に Cognito のクライアント ID とシークレット（`terraform output -raw client_secret`）も入れる
9. ✅ 自分の Cognito の `sub` を owner に結び付ける（7 の命令を `["python","-m","allergy_log.db_init","--cognito-sub","<sub>"]` にする）
10. claude.ai で住まいの市区町村を登録する（例：「住まいは〇〇区」）。過去92日の天気もこのとき取る

ログは CloudWatch Logs の `log_group`（30日で消える）。

### 動いている DB に、あとから足した SQL を流す（例：`009_signup_consent.sql`）

`db_init` は空の DB にしか流さないので、足した1つだけを `--apply` で流す。新しいイメージを出す**前に**流す（新しいコードは新しい表を使う）。

1. RDS の手動スナップショットを取る（`aws rds create-db-snapshot`）
2. 7 の命令を `["python","-m","allergy_log.db_init","--apply","009_signup_consent.sql"]` にして動かす（今のイメージに 009 が入っていなければ、先に新しいイメージを push し、`job` のタスク定義だけ新しいタグにする）
3. 新しいイメージで `terraform apply`（ALB のルールも足される）
4. claude.ai でつなぎ直し、同意画面で同意する（009 のあと、同意していない人は 401 になる。owner も1回だけ同意が要る）

### 花粉（Google Pollen API）の鍵を渡す

鍵は tfstate に残さないため、Secrets Manager の秘密を Terraform の外で作り、ARN だけを渡す。

1. ✅ 秘密を作る（値は鍵の文字列そのまま）：`aws secretsmanager create-secret --name allergy-log/google-pollen-api-key --secret-string file://<鍵だけを書いたファイル>`（鍵をコマンドの履歴に残さない）
2. `terraform.tfvars` に `pollen_api_key_secret_arn = "<1 の ARN>"` を書く
3. ✅ 既存の DB に `010_daily_pollen.sql` を流す（上の「動いている DB に、あとから足した SQL を流す」と同じ手順。`--apply 010_daily_pollen.sql`）
4. ✅ 新しいイメージで `terraform apply`（MCP サーバーと `job` のタスクに `GOOGLE_POLLEN_API_KEY` が渡り、実行ロールがこの秘密を読めるようになる）

`pollen_api_key_secret_arn` が空なら、今までどおり花粉なし（天気だけ）。秘密を自分の KMS キーで暗号化するなら、実行ロールに `kms:Decrypt` も要る（既定のキーなら要らない）。

### 退会（`delete_my_account`）

MCP サーバーのタスクには、タスクロール `<name>-ecs-task` を付ける。できるのは、このユーザープールの `cognito-idp:AdminDeleteUser` だけ（退会で、その人の Cognito のユーザーを消す。`src/allergy_log/account.py`）。新しいイメージ（`boto3` 入り）と一緒に `terraform apply` で足される。

- Cognito を消せないと、DB も消さずにエラーを返す（何も消えない）
- Cognito を消したあとに DB のコミットが失敗したときだけ、`users` の行が残ることがある。トークンが切れる前（最大1時間）なら、もう一度呼べば消える（Cognito にもういなくても成功として扱う）。切れたら、ログ（「手で消す」）に出る `users.id` の行と記録を SQL で消す
- 権限の ARN は `var.aws_region` で作る。ユーザープールが別のリージョンにあると AccessDenied になる

## 気をつけること

- CloudFront から ALB までは HTTP（AWS の中の通信）。ALB は外に開いていない
- RDS への接続は暗号化する（`rds.force_ssl=1`・`PGSSLMODE=require`）。証明書の確かめ（`verify-full`）はまだしていない
- 手元の DB の記録を RDS に移す手順は、まだ用意していない
- CloudFront に WAF（回数の制限）は付けていない（月に数ドルかかるため）。トークンのない要求は、DB に触れる前に 401 で断る
- CloudFront の既定の証明書は、古い TLS の版も受け付ける（独自のドメインと証明書を使えば絞れる）
- tfstate には DB の接続先などが入る。git には入れない（`.gitignore` 済み）
- 消すとき：RDS は削除保護を外してから。最後のスナップショット（`allergy-log-final`）が残る
