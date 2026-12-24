# TODO

## レビューの指摘（12件）

| # | 状態 | 内容 |
|---|---|---|
| 1 | ✅ | `weather.py` の `fetch_snapshot`・`fetch_snapshot_at`：大気（Air Quality API）が失敗しても天気は残し、PM2.5・PM10 を空にする |
| 2 | ✅ | `dashboard.py`・`parse.py`：POST の本文がオブジェクトか、`items` が `{症状: 段階}` かを確かめる。LLM の出力が崩れていたら 502、モデルがない（Ollama の 404）ときは `ollama pull` を案内し、繋がらないときと分ける |
| 3 | ✅ | 「今日の記録か」の判定を、DB が返す日本時間の日付（`RECENT_SQL` の `day`）で行う。DB への接続はタイムゾーンを日本時間に固定する（`repository.connect`） |
| 4 | ✅ | `daily.py`：日ごとの分を先にコミットし、1時間ごとの分は失敗しても警告を出して続ける |
| 5 | ✅ | README：ダッシュボードの説明・ファイルの役割の表・Ollama の用意・既存の DB に 003・004 を流す手順。`__init__.py` の一覧に parse・daily・dashboard を足す |
| 6 | ✅ | `tests/test_pure.py`（unittest）：`parse_items`・`weather_text`・`daily_mean`・`at_hour`・`normalize_parsed`。`db/tests/smoke.sql` に風力の境目の確認を足す |
| 7 | ✅ | 使っていない「風向き別」のカードを消す（HTML・JS・`WIND_SQL`・返す値の `wind`） |
| 8 | ✅ | 最近の記録の `.item` を `.rec` に改名（表の `th.item` とぶつからないように）。使っていない CSS（`.icon-btn`・`.chip .dot`・`--hum`・`--pm`・`--temp`）を消す |
| 9 | ✅ | `OLLAMA_URL`・`OLLAMA_MODEL`・`DASHBOARD_PORT` を `.env` からも読む。`env.example` に任意の行として足す |
| 10 | ✅ | `DAILY_SQL` を画面で使う列だけにする。`weather.py` の意味のない条件を消し、import を先頭にまとめる |
| 11 | ✅ | 段階と `minutes_ago` で True/False を弾く（`type(x) is int`） |
| 12 | ✅ | 今日のカードの空の文を「上の欄に話しかけると記録できます」に。`current` が空のときに動く処理を止める |

## 2周目（7件）

| # | 状態 | 内容 |
|---|---|---|
| 1 | ✅ | 話しかけて記録のキー操作：Enter で読み取る（Shift+Enter は改行。日本語の変換中の Enter は無視）、確認中は Cmd/Ctrl+Enter で記録、Esc でやめる |
| 2 | ✅ | 読み取り・記録の最中は、ボタン・入力欄を押せないようにする（二度押しで2件入る・記録中に「読み直す」で確認画面が入れ替わるのを防ぐ） |
| 3 | ✅ | 記録のあとの知らせを「8:30 の記録を保存しました ✅」に（8秒で消える）。入力欄に戻す。読み取れた症状が0件なら「顔を押して選んで」と案内。時刻が空なら送らずに知らせる |
| 4 | ✅ | 未来の時刻（10分より先）の記録を弾く `check_recorded_at`（`record_symptom`・ダッシュボード・Lambda の入り口で 400 相当）。時差のない時刻も弾く |
| 5 | ✅ | 要相談(b) の画面側：予報の値に印を付ける。`DAILY_SQL` で `fetched_at` から `day_is_forecast`（雨・1日）・`at7_is_forecast`（朝7時）を出し、表では薄い字、今日のカードでは「予報」と書き添える。スキーマの変更なし |
| 6 | ✅ | POST の `Content-Length` が負のとき、`rfile.read(-1)` で待ち続ける不具合を直す（0 以上にそろえる） |
| 7 | ✅ | テスト：`check_recorded_at`（過去・10分の余裕・未来・別の時差・時差なし）。README にキー操作と「予報」の見方を足す |

## 3周目（安全対策）

| # | 状態 | 内容 |
|---|---|---|
| 1 | ✅ | `dashboard.py`：すべての応答に `X-Frame-Options: DENY`・`X-Content-Type-Options: nosniff`・`Referrer-Policy: no-referrer`・`Content-Security-Policy` を付ける。CSP は `<script>`・`<style>` のハッシュだけを許し、毎回 HTML から計算する（`send_error` の応答にも付く）。HTML の `style=""` を class（`.legend`）に。favicon は空の `data:` にして 404 を出さない。`Server` ヘッダーを `allergy-log` だけに |
| 2 | ✅ | 🎤：Chrome で端末の中の認識（`processLocally`）が使えるならそちらを使い、未導入なら押したときに入れる。使えないときはボタンの説明に「音声はブラウザの音声認識サービスに送られます」。`parse.py` の説明と README を直す |
| 3 | ✅ | `.gitignore`：`/*.sql`・`dump*.sql`・`backup*.sql`・`/*.json` を足す（`db/init/*.sql`・`db/tests/*.sql` は入れたまま） |
| 4 | ✅ | `docker-compose.yml`：`env_file: .env` をやめ、`POSTGRES_USER`・`POSTGRES_PASSWORD`・`POSTGRES_DB` だけを `environment:` で渡す（座標がコンテナに入らない） |
| 5 | ✅ | `config.py`：`POSTGRES_PASSWORD` がダミー（`change-me`）のままなら起動しない |
| 6 | ✅ | `dashboard.py`：接続のタイムアウト15秒。ローカル LLM の読み取りは同時に1つ（2つ目は 429「読み取り中です」）。10KB を超える本文は切らずに 413 で断る |
| 7 | ✅ | `record.py`：1年より前の `recorded_at` を弾く（テスト付き）。`weather_error` は例外の種類の名前だけを返す |
| 8 | ✅ | `requirements.txt` を `psycopg[binary]==3.3.10` に固定。Postgres のイメージを digest で固定（`postgres:18-alpine` = 18.6） |

## ロードマップ（claude.ai から記録する）

claude.ai（スマホ・Mac のどちらでも）に話しかけて記録し、天気との関係を聞けるようにする。MCP サーバーを作り、claude.ai のカスタムコネクタに登録する。ローカルの Claude Code には登録しない（手元の読み書きは SQL と CLI で足りる）。

| 段階 | 状態 | 内容 | 決めること |
|---|---|---|---|
| 1 | ✅ | クラウドの MCP の土台を作り、手元で試験する（ローカルの Claude Code には登録しない）。`mcp_server.py`：`record_symptom`・`list_symptoms`・`get_records`。stdio で起動し、使い捨ての DB `allergy_log_test` で通しの試験（`tests/integration/test_mcp_stdio.py`）。`mcp==2.3.0` に固定 | ➖ なし |
| 2 | ✅ | MCP を HTTP（Streamable HTTP）で動かす。`mcp_server.py --http`（または `MCP_TRANSPORT=http`）で `http://127.0.0.1:8766/mcp`（`MCP_PORT`）。`127.0.0.1` だけで待ち受け、Host・Origin をこのポートだけに絞る。stateless・JSON 応答。通しの試験 `tests/integration/test_mcp_http.py` | ➖ なし |
| 3 | ✅ | `users` 表を作り、記録に `user_id` を付ける（`db/init/005_users.sql`。今の記録は `owner` の分として埋めた）。画面・CLI・MCP・Lambda は `.env` の `ALLERGY_LOG_USER_ID`（なければ1人だけの人）の分だけを読み書きする。天気の表は地点のものなので共有。通しの試験 `tests/integration/test_users.py`（2人の記録が混ざらない） | ➖ なし |
| 4 | 🟡 | 自分だけが使えるようにする（**Amazon Cognito＋Google でログイン**。2026-12-17 に固定の鍵から変更）。MCP の HTTP は、Cognito のアクセストークンを確かめるリソースサーバーになる（`src/allergy_log/auth.py`。JWKS での RS256 の署名・`iss`・期限・`token_use=access`・`client_id`・スコープ）。トークンの `sub` を `users.cognito_sub`（`db/init/006_users_cognito.sql`）で引き、登録した人の分だけを読み書きする（Google でログインできても、登録していない人は 401）。SDK の `AuthSettings` で、401 の `WWW-Authenticate` と `/.well-known/oauth-protected-resource/mcp`（Cognito の場所・スコープ）を出す。`.env` の `COGNITO_*` がなければ HTTP では起動しない。固定の鍵（`MCP_API_KEY`）は外した。✅ コード・ユニットテスト／✅ Terraform（`infra/cognito/`。apply 済み）／⚠️ 通しの試験（作り物の Cognito。DB つきは未実行）／⏸️ 下の「段階4：AWS・Google の用意」（実行前に確認） | ⚠️ 下の「段階4：AWS・Google の用意」の各項目 |
| 5 | 🟡 | **AWS（ECS Fargate・RDS・CloudFront）で動かし**、claude.ai のカスタムコネクタに登録する（2026-12-17 にトンネルから変更。EC2 は使わない）。公開の URL は CloudFront の `https://xxxx.cloudfront.net/mcp`（独自のドメインなし）。✅ Terraform（`infra/app/`）・Dockerfile・`MCP_HOST`（コンテナでは 0.0.0.0）・`/healthz`・空の DB に表を作る `allergy_log.db_init`／✅ apply・イメージの push（2026-12-18 に main の df263c5 に入れ替え。CloudFront 経由でトークンなしが 401 になるのを確かめた）／✅ RDS に 001〜008（008 は 2026-12-18 に、スナップショット `allergy-log-before-008-20261218` を取ってから流した）／⏸️ コネクタの登録・`db_init --cognito-sub`。手順は `infra/app/README.md` | ⚠️ 健康の記録を claude.ai に渡してよいか／⚠️ 手元の記録を RDS に移す方法 |
| 6 | ⏸️ | 画面（ダッシュボード）にも同じログイン（Cognito＋Google）を付ける | ➖ なし |
| 7 | ⏸️ | 運用：launchd での自動起動・毎日の天気の取得・暗号化したバックアップ（下の「要相談」の自動起動・(12) と合わせる） | ➖ なし |
| 8 | ➖ | AWS に移す → 段階5に入れた | ➖ なし |

## 段階4：AWS・Google の用意（Mac の外に変更が出るので、どれも実行前に確認する）

- AWS のリソース（Cognito など）は **Terraform** で作る。CDK は使わない（2026-12-17 にユーザーが決定）。`terraform apply` など AWS に変更が出る操作は、実行前に確認する。Google の OAuth クライアントは Google Cloud の画面で作る
- 1・2・3・5・6 は `infra/cognito/` にまとめた（コードだけ。`terraform apply` は未実行）。手順は `infra/cognito/README.md`。Google のクライアントを先に作る（リダイレクト URI はドメインの名前から決まる）

| 順 | 状態 | やること | 決めること |
|---|---|---|---|
| 1 | ⏸️ | Cognito のユーザープールを作る（リージョン・名前）。自分でのサインアップは止め、ログインは Google だけにする | ⚠️ リージョン（例：ap-northeast-1）／⚠️ AWS のアカウント・プロファイル |
| 2 | ⏸️ | ユーザープールのドメイン（マネージドログイン。`https://<名前>.auth.<リージョン>.amazoncognito.com`） | ⚠️ ドメインの名前 |
| 3 | ⏸️ | リソースサーバー（識別子 `allergy-log`）とスコープ `mcp` を作る → `COGNITO_SCOPE=allergy-log/mcp` | ➖ なし |
| 4 | ⏸️ | Google Cloud で OAuth クライアント（ウェブアプリ）を作る。承認済みのリダイレクト URI は `https://<ドメイン>/oauth2/idpresponse`。同意画面は「テスト」のまま、テストユーザーに自分だけを入れる | ⚠️ Google Cloud のプロジェクト |
| 5 | ⏸️ | ユーザープールに Google を IdP として足す（4 のクライアント ID・シークレット。スコープ `openid email profile`） | ⚠️ Google のシークレットの置き場所（Cognito にだけ入れ、リポジトリ・`.env` には置かない） |
| 6 | ⏸️ | アプリクライアントを作る（シークレットあり・認可コード＋PKCE・IdP は Google だけ・スコープ `openid` と `allergy-log/mcp`・コールバック URL `https://claude.ai/api/mcp/auth_callback`）→ `.env` の `COGNITO_CLIENT_IDS`。クライアント ID・シークレットは claude.ai のカスタムコネクタの詳細設定に入れる（段階5） | ⚠️ アクセストークンの有効期間（既定 1時間） |
| 7 | ⏸️ | 一度ログインして、自分の `sub` を `users.cognito_sub` に登録する（README の「認証（Cognito）」） | ➖ なし |
| 8 | ⏸️ | Cognito の側でも、自分以外の Google のアカウントでユーザーが作られないようにするか（Pre sign-up の Lambda でメールを絞るなど）。今は、作られても MCP の側で 401 になる | ⚠️ 入れるかどうか |

- ⚠️ 段階5で確かめる：claude.ai が Cognito の OIDC の設定（`/.well-known/openid-configuration`）を読んでログインまで進めるか。Cognito の設定には `code_challenge_methods_supported` が載っていない場合があり、PKCE を必須にするクライアントだと止まるかもしれない
- ⚠️ 段階5で確かめる：トンネルで公開したら、`.env` の `MCP_PUBLIC_URL` を公開の URL にする（メタデータの `resource` と、Host・Origin の許可がこれになる）

## 複数の人で使うとき（ほかの人にもログインしてもらい、リリースまで持っていく。2026-12-17 にユーザーが決定）

- 進め方：まず自分1人で AWS に載せて動かし、そのあと下の「リリースの前に要るもの」を片付ける
- 環境は1つだけ（dev・本番を分けない）。すぐには誰も使わないので、AWS の環境にそのまま載せながら開発を進める。分けるのは、ほかの人が使い始める前に決める

| 項目 | 決めたこと |
|---|---|
| 人ごとの地点 | 市区町村（政令市は区まで）を入れてもらい、その役所の座標を代表点にする。**2026-12-24 に、町・字の地名（例：名護市屋部）まで入れられるようにした**（ユーザーの希望。`013`。言われたときだけで、こちらからは聞かない。番地は預からない）。天気（気象庁 MSM）の格子が約5km、PM2.5（CAMS 全球）が約45km なので、それより細かくしても値はほぼ変わらない。入れ方は claude.ai で「住まいは〇〇市」と言うと MCP のツールが座標に変えて保存する。天気の表は「地点 × 時刻」にし、同じ地点の人で使い回す |
| 地名 → 座標 | ✅ 作った（`areas` 表・MCP の `set_home_area`。`db/init/007_areas.sql`）。名前は国土地理院の市区町村の一覧と照らし、座標は国土地理院の住所検索（市区町村そのものの行＝役所の位置）。Open-Meteo の地名検索は区を引けなかったので使わない。✅ AWS の DB にも流した（008 まで） |
| 人の見分け | あだ名は作らない。メールは Cognito の利用者一覧（Google から取り込み済み。`infra/cognito/main.tf` の `attribute_mapping`）で `sub` から引く。アプリの DB にはメールを写さない |
| 管理画面・アナリティクス | まだ作らない。人数・件数などの集計だけなら、SQL か CloudWatch で足りる。人ごとの細かい値は見ない |
| 新しい人の登録 | 初回ログインで自動で `users` に作る仕組みが要る（今は `db_init --cognito-sub` で1人だけ） |
| 花粉 | Open-Meteo は日本の花粉を取れない（欧州のみ）。取るなら別のデータ元を探す |

### リリースの前に要るもの（まだ手を付けていない）

| 項目 | 中身 |
|---|---|
| 新しい人の登録 | 上の表のとおり。初回ログインで `users` に作る |
| Google の同意画面 | 「テスト」のままだと、テストユーザーに入れた人（100人まで）しかログインできない。公開するなら「本番」にする（スコープは `openid email profile` だけなので審査は要らない見込み・推測）。アプリ名・ロゴを出すならブランドの確認が要る |
| プライバシーポリシー・利用規約 | 🟡 下書きを作り、ログインの前の同意画面と、同意の記録（`consents`）を作った（`src/allergy_log/signup.py`・`pages/`）。⬜ 運営者・連絡先を埋める。⬜ 本文を読み直す（法務の確認はしていない）。⬜ Google の同意画面に URL（`/privacy`・`/terms`）を載せる |
| 退会・データの削除 | ✅ 記録の書き出し・すべて削除は MCP の `export_my_records`・`delete_my_records` で作った。✅ 退会（記録・`users` の行・Cognito のユーザーを消す）は MCP の `delete_my_account`（ECS のタスクロールに `cognito-idp:AdminDeleteUser`）。✅ 1件だけ直す・消すのは MCP の `update_record`・`delete_record`（時刻・場所は直せない）。書き出しは全件を一度に返すので、記録が増えて重くなったら期間で区切る |
| 他人の行を読めないこと | Row Level Security（下の「要相談」）。Cognito の側で誰でもユーザーになれる点（段階4の 8）も合わせて決める |
| 費用 | 人数が増えたときの RDS・Fargate の大きさと、予算アラート（今は月 60 ドル） |

## 記録で取るもの・天気の紐付け（2026-12-18 にユーザーが決定）

- 記録で持つのは「答えた時点の **時刻・場所・症状（段階）**」だけ。薬を飲む前か後かは聞かない・記録しない（2026-12-24 にユーザーが決定）。薬が効いていそうな症状は値なし（null）にし、ほかの症状だけ段階を記録する。天気は聞かない・入力させない
- 天気は、記録の時刻と場所から自動で調べて紐付ける（今の `record_symptom` が記録時に取る `weather_snapshots` の形）。取れなかったときも、あとから同じ時刻・場所で取り直せるようにする
- 住まいの地域の天気（`daily_weather`・`hourly_weather`）は、過去の分もあとからまとめて取れる（Open-Meteo の過去の値）。毎日ためる仕組みがなくても、後追いで埋められる作りにする

今のコードとの差（まだ変えていない）：

| 項目 | 今 | 方針に合わせるなら |
|---|---|---|
| 場所 | ✅ 記録に答えた場所（市区町村か、その中の地名。`symptom_logs.area_id`、`008`・`013`）を持つ。MCP・画面・CLI・Lambda の `place` で渡し、省略すると住まい。天気はその場所と時刻で取る | スマホの位置から市区町村を決める（今は話した・入れた名前だけ） |
| 天気の取り直し | ✅ `refetch.py`：天気のない記録を拾い、記録の時刻・場所で取り直す（90日前まで）。`daily.py` も最後に直近の分を埋める | 90日より前の記録は、過去データの API（archive）で取る形にするか |
| 住まいの過去の天気 | `daily.py --past-days`（92日まで）・`--since` で手で流す | AWS では、Scheduler のジョブが抜けた日を埋めるようにする |
| 段階 | ✅ 2026-12-19 に ENUM（なし／少しある／つらい）＋値なし（NULL）へ変更。本人は「1=問題なし・2=ちょっと悪い」の数え方で話すことがある（2026-12-18 の朝の記録）ので、MCP の `record_symptom` の説明と Ollama の読み取り（`parse.py`）に「数字ではなく言葉で読み取る」を足した。数字だけのとき、MCP は記録の前に確かめる。Ollama（画面）は数字をそのまま入れることがあり、保存の前に画面で直す | ➖ なし |

## 要相談（まだ手を付けていない）

- [ ] **自動起動（launchd）**：日ごとの天気の取得（`daily.py` を1日1回）・ダッシュボード・Ollama を、Mac の起動時やログイン時に自動で上げるか。プロジェクトの外（`~/Library/LaunchAgents`）に置くことになる
- [ ] **予報の値を確定値に置き換える時刻**：画面に「予報」と書くところまでは2周目で対応した。確定値にするには、翌日以降に `daily.py` をもう一度流す必要がある（既定の過去3日分の上書きで足りる）。自動起動（launchd）と一緒に決める
- [ ] **Lambda への移行の時期と形**：`lambda_handler.py` は Function URL の形（`body` の JSON を読む・`statusCode` と `body` で返す）になっておらず、`items` も `symptoms` もないとき・形が違うときは 400 で断るようにした。Function URL の形は移すときに直す
- [ ] **GitHub に上げる時期**：上げる前に、`.env`・座標・データが入っていないかを確かめる
- [ ] **(9) Lambda・RDS に移す前の前提**：Function URL に認証を付ける（今のままだと誰でも記録できる）。`DATABASE_URL` を平文の環境変数に置かず、Secrets Manager か IAM の DB 認証にする。RDS は `sslmode=verify-full`・非公開（VPC の中）・KMS で暗号化・自動バックアップ。✅ Lambda で例外が起きたとき、例外の文（接続先・SQL など）を呼び出し元やログに出さない（`lambda_handler.py` は、設定の読み込みと記録で起きた予期しない例外に 500 と決まった文を返し、ログには例外の種類の名前と起きた行だけ。入力の誤りの 400 は自前の文と入力の値だけを返し、思わぬ形の入力は決まった文の 400。場所の取得の失敗の 502 もログは種類と行だけ）。Ollama は Lambda から呼べないので、読み取りをクラウドの LLM に替えると、健康の記録を外部に送ることになる
- [ ] **(10) GitHub のリポジトリは非公開のままにする**：コミットの作成者（名前・メール）・健康の情報・最初のコミットの「個人情報の確認を省いた」旨のメモが入っている。公開するなら履歴を作り直す
- [ ] **(11) 自宅の座標の保存**：`weather_snapshots.latitude`・`longitude` に1行ずつ入り、`raw`（jsonb）の中にも入っている。列を消すか、丸めるか、`raw` から抜くかを決める
- [ ] **Row Level Security（Postgres の行ごとの権限）**：今は人ごとの絞り込みをコードの SQL（`WHERE user_id = …`）だけで行っている。人が増えたり、AWS に移したりするときに、DB の側でも他人の行を読めないようにする（RLS）かを決める。段階3では入れない
- [ ] **(12) Mac の中の健康の記録**：DB は Docker Desktop のディスク（`Docker.raw`）に平文で入る。FileVault が有効かを確かめる。`pg_dump` のバックアップを取るなら、暗号化して置く（`.gitignore` 済みの場所に）
