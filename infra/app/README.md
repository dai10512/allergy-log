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
| 秘密情報 | DB のユーザー名・パスワード（Secrets Manager）を、ECS がタスクの環境変数に埋める。DB のパスワードは7日ごとに替わるので、MCP サーバーは認証で断られたら取り直して繋ぎ直す。住まいの地点は AWS には預けず、claude.ai で登録する（`set_home_area`） |

月の費用の目安（東京・推測）：ALB 約 20 ドル、RDS 約 20 ドル、Fargate 約 8 ドル、公開の IPv4 約 4 ドル、ほか数ドルで、合わせて 50 ドル前後。

## 手順（✅ は AWS に変更が出る。実行の前に確かめる）

1. ✅ `infra/cognito/` を apply し、`terraform output` の値を控える
2. `cp private.auto.tfvars.example private.auto.tfvars` で値を入れ、`export AWS_PROFILE=<プロファイル>` を打つ（`initial_image_tag` は、これから push するタグ。初めて作るときだけ入れる）
3. `terraform init -backend-config="bucket=<台帳の S3>"`（S3 は `infra/github-terraform.yaml`。まだなければ先に作る） → `terraform validate` → `terraform plan`
4. ✅ ECR だけ先に作る：`terraform apply -target=aws_ecr_repository.this -target=aws_ecr_lifecycle_policy.this`
5. ✅ イメージを作って push する（リポジトリの根から）
   ```
   aws ecr get-login-password --profile <プロファイル> | docker login --username AWS --password-stdin <ecr_repository_url のホスト>
   docker build --platform linux/arm64 -t <ecr_repository_url>:<initial_image_tag> .
   docker push <ecr_repository_url>:<initial_image_tag>
   ```
6. ✅ `terraform apply`（RDS は作るのに10分ほどかかる）。終わったら、`private.auto.tfvars` の `initial_image_tag` を消す（下の「本番に出す」）
7. ✅ 表を作る（`job` のタスクの命令を差し替えて動かす。新しい DB でも、出すたびの `--migrate` と同じ命令でよい）
   ```
   aws ecs run-task --cluster <cluster_name> --task-definition <job_task_definition> --launch-type FARGATE \
     --network-configuration "<run_task_network>" \
     --overrides '{"containerOverrides":[{"name":"job","command":["python","-m","allergy_log.db_init","--migrate"]}]}'
   ```
8. claude.ai のカスタムコネクタに `mcp_url` を入れ、Google でログインする。`private.auto.tfvars` に `cognito_public_client_id`・`cognito_login_domain`（`infra/cognito` の output の `cognito_public_client_id`・`login_domain`）を入れていれば URL だけで繋がる。入れていなければ、「詳細設定」に Cognito のクライアント ID とシークレット（`terraform output -raw client_secret`）も入れる
9. ✅ 自分の Cognito の `sub` を owner に結び付ける（7 の命令を `["python","-m","allergy_log.db_init","--cognito-sub","<sub>"]` にする）
10. claude.ai で住まいを登録する（例：「住まいは〇〇区」）。過去92日の天気もこのとき取る

ログは CloudWatch Logs の `log_group`（30日で消える）。

### 本番に出す（main にマージしたら自動）

`main` にマージすると、GitHub Actions（`.github/workflows/deploy.yml`）が、テストのあとに本番へ出す。AWS の設定（`infra/app`）も、アプリより先に自動で反映する。手で打つものはない。
プルリクエストではテスト・Terraform の確かめ・ARM のイメージ作りだけが動く。

順番（`scripts/deploy_ecs.py`）。どこかで失敗したら、その先へは進まない：

1. イメージを作って push し、`job` のタスク定義だけを新しいイメージにする
2. `db_init --check` で、まだ流していない SQL があるか見る。あれば、RDS の手動スナップショット（`allergy-log-before-<日時>`）を取ってから `--migrate` を流す。なければ、どちらも飛ばす
   - ここで失敗したら、アプリは前の版のまま。ログは CloudWatch Logs（場所は Actions の画面に出る）
3. アプリを入れ替え、立ち上がるまで待つ。立ち上がらなければ、ECS が前の版に戻し、配信は失敗になる（流した SQL は戻らない）
4. 毎日の天気の取得も、新しいイメージに向ける

- **SQL は、前の版のアプリが動いている間に流れる。** 列や表を足すのは安全。列を消す・型を変えるなら、2回のマージに分ける（先にコードが使わないようにし、次で消す）
- 文書だけのマージでは、イメージが変わらないので何も出さない（タグは、イメージの中身を最後に変えたコミット）
- スナップショットは自動では消さない（消す権限も渡していない）。いらなくなったら手で消す
- 今の `main` をもう一度出す：`gh workflow run deploy.yml --ref main`
- 前の版に戻す：`git revert` してマージする。急ぐなら `AWS_PROFILE=<プロファイル> python scripts/deploy_ecs.py <ecr_repository_url>:<前のタグ>`（`boto3` が要る。ECR には新しい10個が残っている）

#### 最初の1回だけ（Mac で）

```
AWS_PROFILE=<プロファイル> sh scripts/setup-github-deploy.sh
```

AWS にログインし、GitHub 用の IAM ロール（`infra/github-deploy-role.yaml`。CloudFormation）を作り、ARN を GitHub の変数 `AWS_ROLE_ARN` に入れて、今の `main` を出す。何度打ってもよい。

- 長く使う AWS の鍵は作らない（OIDC で、配信のたびに1時間だけの権限をもらう）。使えるのは、このリポジトリの `main` ブランチだけ
- できるのは、上の順番に要ることだけ。スナップショット・記録・ほかの AWS の設定は消せない。ただし、アプリと同じ権限のタスクは動かせるので、`main` に入れるコードには気をつける
- GitHub の OIDC プロバイダーは AWS アカウントに1つで、ほかのアプリと共用する。あればそのまま使い、このロールを消しても残る
- 変数 `AWS_ROLE_ARN` を消すと、配信は止まり、テストだけが動く。ロールも消すなら `aws cloudformation delete-stack --stack-name allergy-log-github-deploy`

#### Terraform との分担

版（イメージ）は配信が、それ以外の設定（環境変数・メモリなど）は Terraform が決める。`terraform apply` は、今動いているイメージを読んでそのまま使うので、前の版に戻ることはない。
`initial_image_tag` は、作り終えたら消す（残すと、そのタグに戻ってしまう）。配信が動いている間は、手で `terraform apply` をしない。

#### AWS の設定を変える（`infra/app`。main に push したら自動）

`*.tf` か `production.auto.tfvars` を直して `main` に push すると、GitHub Actions が plan → 確かめ → `terraform apply` → アプリの配信の順に進む。

- **消す・作り直すものが plan にあれば、何も変えずに止まる**（`scripts/check_tf_plan.py`。タスク定義・アラーム・ログの集計だけは通す）。DB と控えは、IAM ロールの側でも消せない
- 止まったものをそれでも進めるときは、Mac から手で打つ：`AWS_PROFILE=<プロファイル> terraform plan` で確かめてから `terraform apply`
- IAM ロールを新しく作る・消す・信頼先を変える変更も、自動ではできない（権限を渡していない）。Mac から打つ
- リポジトリもログも公開なので、Actions には、リソースの名前と操作だけを出す。詳しい中身は Mac で plan する
- 台帳（tfstate）は S3（非公開・暗号化・前の版も残る）。同時に2つの apply は動かない（`use_lockfile`）
- 公開しない値（Cognito の ID・通知先のメール）は `private.auto.tfvars`。正本は S3 で、変えたら置き直す：`aws s3 cp infra/app/private.auto.tfvars s3://<台帳の S3>/app/private.auto.tfvars`
- `infra/cognito` は自動にしない（台帳に Google のシークレットが入り、ほとんど変えないため）。手で apply する

最初の1回だけ：`AWS_PROFILE=<プロファイル> sh scripts/setup-github-terraform.sh`（S3 と IAM ロールを作り、GitHub の変数に入れる）。変数 `AWS_TERRAFORM_ROLE_ARN` を消すと、この段は止まり、アプリの配信だけになる。

#### `db_init` の決まり

- `schema_migrations` がまだない DB（記録を始める前から動いている DB）では、初めの `--migrate` が、今ある表・列・型から、どこまで流れているかを判定して記録を埋め、足りないものだけを流す
- `--apply <ファイル>`（1つだけ流す）も残してあり、流したものは記録する。ふだんは使わない
- 009 のあとは、claude.ai でつなぎ直し、同意画面で同意する（同意していない人は 401 になる。owner も1回だけ同意が要る）

### 花粉（Google Pollen API）の鍵を渡す

鍵は tfstate に残さないため、Secrets Manager の秘密を Terraform の外で作り、ARN だけを渡す。

1. ✅ 秘密を作る（値は鍵の文字列そのまま）：`aws secretsmanager create-secret --name allergy-log/google-pollen-api-key --secret-string file://<鍵だけを書いたファイル>`（鍵をコマンドの履歴に残さない）
2. `private.auto.tfvars` に `pollen_api_key_secret_arn = "<1 の ARN>"` を書く
3. ✅ 既存の DB に `010_daily_pollen.sql` を流す（main へのマージで自動で流れる）
4. ✅ `terraform apply`。変えた `private.auto.tfvars` は S3 にも置く（下の「AWS の設定を変える」）（MCP サーバーと `job` のタスクに `GOOGLE_POLLEN_API_KEY` が渡り、実行ロールがこの秘密を読めるようになる）

`pollen_api_key_secret_arn` が空なら、今までどおり花粉なし（天気だけ）。秘密を自分の KMS キーで暗号化するなら、実行ロールに `kms:Decrypt` も要る（既定のキーなら要らない）。

### アラートと予算（`alarms.tf`）

通知先は SNS トピック `<name>-alerts` 1つ。`alert_email` を入れるとメールの購読ができる（空なら購読は作らない）。

- **メールの購読は、`terraform apply` のあとに届く「AWS Notification - Subscription Confirmation」のメールのリンクを押すまで有効にならない。** 押さないと、アラートは届かない。迷惑メールに入ることがある
- 費用（AWS Budgets）：アカウント全体の月の予算（`budget_total_monthly_usd`、既定 10 USD）と、Bedrock だけの月の予算（`budget_bedrock_monthly_usd`、既定 3 USD）。実績 80%・100% と予測 100% で、SNS とメールに通知する。Bedrock の予算は Service の名前（`budget_bedrock_services`）で絞る。請求の名前と合わないと数えないので、最初の請求が出たら Cost Explorer の「サービス」で確かめる
- CloudWatch アラーム：ALB のターゲットの 5xx・健全なホストが 0・ECS のタスクが 0（Container Insights がないので、`AWS/ECS` の CPU のメトリクスが途絶えたことで見る）・RDS の空き容量と CPU・Bedrock の推論が1時間に `alarm_bedrock_inferences_per_hour` 回（既定 30）を超えた・分析の失敗が1時間に `alarm_analysis_failures_per_hour` 回（既定 5）以上・DB への接続の失敗が1時間に `alarm_db_connect_failures_per_hour` 回（既定 2）以上。閾値は `variables.tf` の `alarm_*`
- Bedrock の回数は、公式のメトリクス `AWS/Bedrock` の `Invocations` で数える。分析の失敗は、アプリの警告ログをメトリクスフィルタで数える
- アプリ側の上限（`analysis.py`）：1人1日 `bedrock_max_per_user_per_day`（既定 20）・全員の合計で1日 `bedrock_max_total_per_day`（既定 100）。数えるのはプロセスの中だけなので、タスクを再起動すると数え直しになる

### 退会（`delete_my_account`）

MCP サーバーのタスクには、タスクロール `<name>-ecs-task` を付ける。できるのは、このユーザープールの `cognito-idp:AdminDeleteUser` だけ（退会で、その人の Cognito のユーザーを消す。`src/allergy_log/account.py`）。`terraform apply` で足される。

- Cognito を消せないと、DB も消さずにエラーを返す（何も消えない）
- Cognito を消したあとに DB のコミットが失敗したときだけ、`users` の行が残ることがある。トークンが切れる前（最大1時間）なら、もう一度呼べば消える（Cognito にもういなくても成功として扱う）。切れたら、ログ（「手で消す」）に出る `users.id` の行と記録を SQL で消す
- 権限の ARN は `var.aws_region` で作る。ユーザープールが別のリージョンにあると AccessDenied になる

## 気をつけること

- CloudFront から ALB までは HTTP（AWS の中の通信）。ALB は外に開いていない
- RDS への接続は暗号化する（`rds.force_ssl=1`・`PGSSLMODE=require`）。証明書の確かめ（`verify-full`）はまだしていない
- 手元の DB の記録を RDS に移す手順は、まだ用意していない
- CloudFront に WAF（回数の制限）は付けていない（月に数ドルかかるため）。トークンのない要求は、DB に触れる前に 401 で断る
- CloudFront の既定の証明書は、古い TLS の版も受け付ける（独自のドメインと証明書を使えば絞れる）
- tfstate には DB の接続先・通知先のメールなどが入る。S3 に置き、git には入れない（`.gitignore` 済み）
- 消すとき：RDS は削除保護を外してから。最後のスナップショット（`allergy-log-final`）が残る
