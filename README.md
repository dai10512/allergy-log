# allergy-log

アレルギーの症状と、その時の天気・PM2.5・黄砂・花粉を並べて記録し、「どんな日につらくなるか」の当たりをつける個人開発のアプリです。
自作の MCP サーバーを claude.ai につなぎ、「今日は目がかゆい、鼻は大丈夫」と話すだけで記録できます。

> 記録を見やすくするためのもので、医療の診断や助言ではありません。

| 公開中の入口 | URL |
|---|---|
| ブラウザの画面（Google でログイン） | <https://d27om6tbb5akgl.cloudfront.net/app> |
| claude.ai につなぐ MCP サーバー | `https://d27om6tbb5akgl.cloudfront.net/mcp`（claude.ai の「コネクタを追加」に貼る） |

## 使い方

「なんだか今日は目がつらい」を、忘れないうちに話すだけ。その時の天気は、アプリが調べて一緒に残します。
たまってきたら、つらかった日の天気を見返せます。

<img src="docs/manga.png" width="860" alt="4コマの漫画。1：外で目がかゆくなるが、どんな日につらくなるのか分からない。2：ソファで「目がかゆい。鼻は大丈夫」と Claude に話して記録する。3：気温・湿度・風・気圧・PM2.5・黄砂などの天気が自動でひも付く。4：あとから見返して、つらくなりやすい日の当たりをつける">

## できること

| 場面 | 内容 |
|---|---|
| **Claude と話して記録・振り返り** | MCP の道具で、記録・修正・削除、最近の記録と天気の一覧、傾向のまとめと条件での比較（「AI に聞く」と同じ計算）、データの書き出し、退会までできる |
| **天気は自動でひも付け** | 記録した時刻と場所から、気温・湿度・風・気圧・PM2.5・黄砂を調べて、症状と一緒に残す。花粉は API キーを設定すると取る |
| **ブラウザで見る** | Google でログインすると、自分の記録と天気の推移、天気ごとの症状の重さが見られる |
| **AI に聞く** | 質問に合わせて、Amazon Bedrock の Claude が道具（傾向をまとめる・記録を読む・条件で比べる・記録の前の雨を調べる）を選んで調べ、答える（設定で入・切） |

## 構成

<img src="docs/architecture.png" width="100%" alt="AWS の構成図。使う人はブラウザ（/app）か claude.ai（/mcp）から同じ CloudFront に入り、2つの AZ にまたがる VPC の中の内部 ALB を通って、常に1台動く Fargate（FastAPI）に届く。記録と天気は RDS の PostgreSQL に入る。別の Fargate が、EventBridge Scheduler で1日1回動いて天気と花粉を取る。ログインは Cognito、AI の答えは Bedrock を使う">

矢印は「呼び出す側 → 呼び出される側」です（答えが戻る向きは書いていません）。

- **入口は1つ**：ブラウザの画面は `/app`、claude.ai の MCP は `/mcp`。どちらも同じ CloudFront と ALB を通り、同じ Fargate に届く
- **記録する・見る**：ブラウザか claude.ai → CloudFront → ALB → Fargate（常に1台）→ RDS。記録したときの天気も、この Fargate が取る
- **AI に聞く**：Fargate（常に1台）が RDS の記録を読み、Bedrock に渡して答えをもらう
- **毎日の天気をためる**：EventBridge Scheduler → Fargate（1日1回）→ 天気と花粉の API から取り、RDS に入れる

ネットワークは2つの AZ にまたがります。

- **ALB**：両方の AZ に置く
- **Fargate**：どちらかの AZ で動く（常に動くのは1台）
- **RDS**：片方の AZ に1台だけ（予備は置かない）

サブネットは、パブリックとプライベートが AZ ごとに1つずつです。図では、Fargate と RDS を「AZ 1つ目」に置いて描いていますが、実際にどちらの AZ になるかは決めていません。2026-12-31 時点では、常に動く Fargate と RDS は同じ AZ にあります。この AZ が止まると両方止まり、Fargate はもう一方で起動し直せますが、RDS は戻りません。

Fargate は、NAT を使わずに外の API を呼ぶため、パブリックサブネットに置いて公開 IP を付けています。外から入れるのは ALB からだけです。

AZ が1つ止まったときの動きは、次のとおりです。

- **RDS のある AZ が止まる**：記録の読み書きが止まる。自動では切り替わらないので、AZ の回復を待つか、バックアップ（7日分）から作り直す
- **Fargate のある AZ だけが止まる**：もう一方の AZ で起動し直す。その間は止まる

### 公開と裏方

<img src="docs/operations.png" width="100%" alt="公開と裏方の図。GitHub Actions が、Terraform で AWS の設定を反映し、イメージを ECR に置き、Fargate を新しい版に入れ替える。Fargate は、ECR からイメージを取り出し、Secrets Manager のパスワードを読み、CloudWatch にログを書く">

- **新しい版を出す**：GitHub Actions が Terraform で AWS の設定を反映し、イメージを ECR に置いて、2つの Fargate が使う版を入れ替える
- **動かすときの裏方**：Fargate は、パスワードを Secrets Manager から読み、ログを CloudWatch に書く

### DB のパスワードが替わったとき

<img src="docs/db-password.png" width="100%" alt="DB のパスワードが替わったときの構成図。RDS のパスワードは7日ごとに自動で替わり、Secrets Manager に入る。Fargate は、古いパスワードで断られたら Secrets Manager から取り直し、その場で RDS に繋ぎ直す。それでも繋がらないときは CloudWatch に記録し、1時間に2回以上なら SNS からメールで知らせる。Fargate と RDS は、2026-12-31 時点では同じ AZ に1台ずつで、もう1つの AZ は空いている。ALB は2つの AZ にまたがる">

- **パスワードは7日ごとに自動で替わる**：RDS が新しいパスワードを作り、Secrets Manager に入れる
- **止まらずに使い続ける**：Fargate は、古いパスワードで断られたら取り直し、その場で1回だけ繋ぎ直す
- **それでも繋がらないとき**：CloudWatch に記録し、1時間に2回以上ならメールで知らせる（パスワード以外の理由で繋がらないときも同じ）

図の元は [docs/architecture.drawio](docs/architecture.drawio)・[docs/operations.drawio](docs/operations.drawio)・[docs/db-password.drawio](docs/db-password.drawio) です。直したら、draw.io で同じ名前の PNG に書き出します。

| 分野 | 使っているもの |
|---|---|
| アプリ | Python 3.13、FastAPI、MCP Python SDK（Streamable HTTP）、psycopg |
| データベース | PostgreSQL 18 |
| AWS | ECS Fargate（ARM）、ALB、CloudFront、RDS、Cognito、Secrets Manager、EventBridge Scheduler、CloudWatch、Bedrock |
| インフラ・配信 | Terraform、Docker、GitHub Actions（OIDC） |
| 外部のデータ | Open-Meteo（天気・PM2.5・黄砂）、Google Pollen API（花粉）、国土地理院（地名と座標） |

## 工夫した点

- **話し言葉のゆれを吸収する**：段階は数字ではなく「なし・少しある・つらい」の3つで受け取り、薬が効いていて判断できない症状は「値なし」として集計から外す
- **URL を貼るだけでつながる**：Cognito は MCP クライアントの動的登録（DCR）に対応していないため、登録の窓口を自作し、claude.ai から Google のログインだけで使えるようにした
- **同意してから登録する**：利用規約への同意とログインを PKCE の値で結び付け、同意のない人のアカウントは作らない
- **自分の記録だけが見える**：Cognito のトークンの署名・期限・スコープを毎回確かめ、記録はログインした人の分だけを読み書きする
- **取り返しのつかない操作に歯止め**：全件削除と退会は、決まった言葉と今の件数の両方が合ったときだけ動く
- **外から直接届かない構成**：ALB と RDS は外に公開せず、CloudFront の VPC オリジンを通す。通すパスも必要なものだけ
- **AI に渡す情報を絞る**：Bedrock に渡すのは、質問と、答えるのに要る症状・天気・花粉だけ。道具は読み取りだけで、メモ・薬・場所は渡さない

## テストと配信

- 単体テストは約380件。GitHub Actions では、本物の PostgreSQL を使ったマイグレーションの試験と、Terraform・コンテナのイメージの確認も行う
- `main` へのマージで、テストのあとに AWS の設定（Terraform）と ECS へ自動で配信する。AWS の鍵は GitHub に置かず、OIDC で一時的な権限をもらう

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
```

## 手元で動かす

```sh
cp env.example .env     # POSTGRES_PASSWORD を変える
docker compose up -d    # PostgreSQL を起動する
PYTHONPATH=src .venv/bin/python -m allergy_log.dashboard   # http://127.0.0.1:8765
```

| 場所 | 中身 |
|---|---|
| [`src/allergy_log/`](src/allergy_log/) | MCP サーバー、Web 画面、天気の取得、認証 |
| [`db/init/`](db/init/) | テーブルとマイグレーションの SQL |
| [`infra/app/`](infra/app/README.md)・[`infra/cognito/`](infra/cognito/README.md) | Terraform |
| [`tests/`](tests/) | テスト |
| [`docs/development.md`](docs/development.md) | 詳しい動かし方、テーブル、認証の流れ、セキュリティ |
| [`docs/TODO.md`](docs/TODO.md) | 進み具合と、これから決めること |

## 作り方

実装には Claude Code を使い、設計の判断と最終確認は自分で行っています。

## ライセンス

[MIT](LICENSE)
