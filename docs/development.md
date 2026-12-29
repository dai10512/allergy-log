# allergy-log 開発メモ

アプリの紹介は[リポジトリの README](../README.md)にある。ここは、動かし方・テーブル・認証などの詳しいメモ。コマンドはリポジトリの一番上で打つ。

アレルギー・花粉の症状を記録し、住んでいる場所（市区町村か、その中の地名まで。MCP の `set_home_area` で人ごとに登録する。今までの地点は `.env` の `LOCATION_LAT`・`LOCATION_LON`。git には入れない）の天気・湿度・風・PM2.5・花粉との関係を見て、原因の当たりをつける個人用アプリ。

## 起動・停止

前提：Docker Desktop が起動していること。

```sh
cp env.example .env           # 初回だけ。パスワードを変える（ダミーの change-me のままだと Python 側が起動しない。.env は git に入れない）
docker compose up -d          # 起動（初回だけ db/init/*.sql でテーブルを作る）
docker compose ps             # 状態（healthy になれば使える）
docker compose stop           # 停止（データは残る）
docker compose down           # コンテナを消す（データはボリューム allergy-log-pgdata に残る）
docker compose down -v        # ⚠️ データごと消す
```

`restart: unless-stopped` なので、Mac と Docker Desktop が再起動すると自動で上がる。

## 接続

ポートは `127.0.0.1` だけに公開している（LAN からは繋がらない）。

```sh
docker compose exec db psql -U allergy -d allergy_log          # コンテナ内の psql
psql "postgresql://allergy:<パスワード>@127.0.0.1:5432/allergy_log"   # Mac の psql・GUI ツールから
```

動作確認：`docker compose exec -T db psql -U allergy -d allergy_log -v ON_ERROR_STOP=1 -f /dev/stdin < db/tests/smoke.sql`（1件入れて読み、取り消す。風力の境目も確かめる）

### 既存の DB にあとから足すとき（`--migrate`）

`db/init/*.sql` は、ボリュームが空の初回起動のときだけ自動で流れる。それより前に作った DB や、あとから SQL を足したときは、
手元の DB では**毎回** `db_init --migrate` を流す（本番は、main へのマージで自動で流れる。`infra/app/README.md` の「本番に出す」）。まだ流していないものだけを番号順に、1つずつ取引で流し、
`schema_migrations`（ファイル名・流した時刻）に記録する。何度流しても安全。

```sh
PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --status    # 流したもの・流していないもの（何も変えない）
PYTHONPATH=src .venv/bin/python -m allergy_log.db_init --migrate   # 流していないものを流して記録する
```

- `schema_migrations` がない DB（記録を始める前の DB・docker の初回起動で作った DB）は、今ある表・列・型から、どこまで流れているかを判定して記録を埋める（`db_init.MARKERS`）。判定できない（番号が飛んでいる・途中まで）ときは、何も流さずに、足りないものを出して止まる
- **`db/init` に SQL を足したら、`db_init.MARKERS` にもその印（作る表・列）を足す**（記録の表がない DB を判定するため。足し忘れは `tests/test_db_init.py` で止まる）
- 記録や利用者を書き換える SQL（005・007・008・011 など）は、先にバックアップを取る。バックアップはリポジトリの外に置く（健康の記録なので中に置かない）：
  `docker compose exec -T db pg_dump -U allergy -d allergy_log -Fc > "$TMPDIR/allergy_log_before.dump"`
- 流したあとは、ダッシュボード・MCP サーバーを再起動する。起動時に、まだ流していない SQL があれば、ファイル名つきの警告をログ（stderr）に出す（起動は止めない）
- 1つだけ流す `db_init --apply <ファイル>` も残してあり、流したものは記録する
- 本物の Postgres での通しの試験：`ALLERGY_LOG_PG_URL=<使い捨ての DB の URL> PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_db_migrate tests.integration.test_morning_sql -v`（試験用の DB を作って消すので、DB を作れる人の URL。.env は読まない）

## テーブル

- `users`：使う人（`id`・`name`・`created_at`）。最初の1人 `owner` を `005_users.sql` が作る。本名・メールは入れない。`cognito_sub`（`006`）：ログインした人（Cognito の sub）。MCP の HTTP は、ここにある人だけを通す
  - **人ごとに分かれるのは症状だけ**：`symptom_logs.user_id`（必須）。`symptom_items`・`weather_snapshots` は記録1件にぶら下がるので、たどれば人ごと。`daily_weather`・`hourly_weather` は地域（`area_id`）ごとで、同じ地域に住む人で共有
  - 画面・CLI・MCP・Lambda は、いつも1人の分だけを読み書きする。どの人かは `.env` の `ALLERGY_LOG_USER_ID`（`users.id`）。書かなければ、`users` が1人だけのときその人（2人以上なら止まる）。今は書かなくてよい
- `areas`：住まい・記録の場所（`007`・`013`）。市区町村（政令市は区）か、その中の地名（町・字・丁目）まで。番地は持たない。`code`（市区町村だけなら全国地方公共団体コードの `14109`、地名までなら `14109:日吉`）・`name`（例：神奈川県横浜市港北区・神奈川県横浜市港北区日吉）・座標（市区町村だけなら役所、地名までならその地名の位置）。`users.area_id` が人の住まい（NULL は未登録で、天気を取らない）。`id=1` の「既定の地点（.env）」だけは座標を持たず、`.env` の `LOCATION_LAT`・`LOCATION_LON` で天気を取る（`007` より前からの人と天気）
  - 登録は MCP の `set_home_area`（claude.ai で「住まいは港北区」「住まいは横浜市港北区日吉」と言う）。市区町村の名前は国土地理院の一覧（`src/allergy_log/municipalities.txt`）と照らし、座標は国土地理院の住所検索で引く。同じ名前が2つ以上（府中市・港区など）や、政令市の名前だけ（横浜市）なら、候補を返して聞き返す
  - 地名は、住所検索の答えが渡した名前とそのまま同じときだけ使う（頭の「字」「大字」は除き、「1丁目」は「一丁目」にそろえる）。住所検索は、見つからない地名を市区町村や手前の町に読み替えて返すので、そのときは記録・登録せず、候補を返して聞き返す。番地が入っていたら、住所検索に送る前に断る
  - 地名の一覧をリポジトリに持たず住所検索で引くのは、市区町村の座標と同じ仕組みで済み、一覧の更新も要らないため。国土地理院は長期の提供を約束していないので、止まったときの代わりは、デジタル庁のアドレス・ベース・レジストリを考える。その間も、一度使った場所は `areas` にあるので記録できる
  - 精度：天気（Open-Meteo の日本は気象庁 MSM）の格子が約5km、PM2.5 は約45km なので、地名まで細かくしても天気の値はほぼ変わらない（どこにいたかを記録に残すためのもの）
  - 天気は住まいの地域ごとに1本なので、引っ越して登録し直すと、画面や `get_records` の過去の日も新しい地域の天気と並ぶ（症状の記録時点の天気 `weather_snapshots` はそのまま）
- `symptom_logs`：症状（`recorded_at`・`symptoms text[]`・`severity 1〜5`・`note`）。任意で `medicine_name`・`medicine_taken_at`
  - `medication_status`（薬の前後）は**もう記録しない**（2026-12-24 にユーザーが決定。聞かれると紛らわしいため）。薬が効いていそうな症状は、段階を値なし（NULL）にする。列と前の記録の値は残してあり、新しい記録は既定の `unknown` になる。前の記録の値は `export_my_records` で見られる
- `symptom_items`：症状ごとの3段階（`level` は ENUM `symptom_level`：none=なし < mild=少しある < severe=つらい。NULL=値なし（分からない・参考にならない。「なし」とは別物で、集計・グラフ・分析では数えない）。011 を既存の DB に流すには、バックアップのあと、アプリを止めて `db_init --migrate` を流し、それから新しいアプリを動かす（古いアプリは数字を書き、新しいアプリは ENUM を要るので、順を逆にすると記録が失敗する））。1回の記録に、目のかゆみ・鼻づまりなどを1行ずつ。**全体の重さ `severity`（1〜5）は旧方式で任意**。これからは3段階を主に使う
  - 既存の DB には `db/init/002_symptom_items.sql` を1回流す（上の「既存の DB にあとから足すとき」）
  - 記録の例：`PYTHONPATH=src .venv/bin/python -m allergy_log.record --items "目のかゆみ=つらい,鼻づまり=少しある,くしゃみ=null" --recorded-at 2026-12-17T08:00+09:00`（過去の時刻なら、その時刻の天気を取る）
  - `area_id`（`008`）：答えた場所（`areas`）。出先なら `--place 町田市`・`--place 横浜市港北区日吉` のように渡し、省略すると住まい。天気（`weather_snapshots`）は、この場所の位置と記録の時刻で取る
- `hourly_weather`：1時間ごとの天気（0〜24時をそのまま。雨・湿度・風・気圧・PM2.5 など）。日ごとの集計や「何時から何時まで」の区切りは、ここから後で決め直せる。`daily.py` が日ごとの天気と一緒に貯める。既存の DB には `db/init/004_hourly_weather.sql` を1回流す（上の「既存の DB にあとから足すとき」）
- `daily_weather` の朝7時の値（`at7_*`）：症状は7時半ごろに出ることが多いので、画面の天気は朝7時を基準にする（雨だけ1日の合計）。風力は `beaufort(m/s)` で求める。既存の DB には `db/init/003_daily_at7.sql` を1回流す（上の「既存の DB にあとから足すとき」）
- `daily_weather`：症状と関係なく、日ごとの天気（雨量・湿度の平均・PM2.5 の平均など）。前日・2日前との比較用
- `weather_snapshots`：記録時点の気象（症状1件に1件）。天気コード（WMO）・気温・湿度・風速（m/s）・風向（度）・気圧・PM2.5・PM10・黄砂（`dust`）・花粉（jsonb）・API の応答そのもの（`raw`）
- 黄砂（`012`）：Open-Meteo の Air Quality API の `dust`（μg/m³）。`weather_snapshots.dust`・`hourly_weather.dust`・`daily_weather.dust_mean`／`at7_dust` に、PM2.5 と並べて貯める。今までの記録は空のまま。既存の DB には、**新しいアプリを動かす前に** `db_init --migrate` を流す（新しいアプリは `dust` の列に書くので、順を逆にすると天気の保存が失敗する）
- `symptom_with_weather`：上の2つを結合したビュー。風向を16方位に丸めた `wind_dir_16`・記録の場所の名前 `place` 付き

- `daily_pollen`：日ごとの花粉（`010`）。地域（`area_id`）・日・種類ごとに1行。`kind` は `type`（イネ科・樹木の大きな分け方）か `plant`（スギ・ヒノキなどの植物）、`upi` は花粉指数 0〜5（0=なし 1=とても低い 2=低い 3=中くらい 4=高い 5=とても高い。季節外などで値がなければ NULL）。`daily.py` が毎日その日の分を取り、記録のときにその日の分がなければそこでも取る。`get_records` は日ごと（住まい）と最近の記録（答えた場所）に `pollen` を付ける
  - 既存の DB には `db/init/010_daily_pollen.sql` を1回流す（上の「既存の DB にあとから足すとき」。RDS は `infra/app/README.md`）

データの取り先：天気・PM2.5・黄砂は Open-Meteo（キー不要。Forecast API と Air Quality API）。花粉は Google Pollen API（下の「花粉」）。`weather_snapshots.pollen` は使わない（花粉は `daily_pollen` に地域・日ごとに貯め、読むときに結ぶ）。

### 花粉（Google Pollen API）

- 鍵：Google Cloud で Pollen API を有効にし、API キーを作る（課金の設定が要る。2026-12 時点で月5,000回までは無料、そのあと1,000回ごとに約10ドル。値段は Google の公式で確かめる）。キーは Pollen API だけに絞る。手元は `.env` の `GOOGLE_POLLEN_API_KEY`、AWS は Secrets Manager（`infra/app` の `pollen_api_key_secret_arn`）。キーがなければ花粉は取らず、天気だけ記録する
- 取れるもの：日本はイネ科（GRASS）と樹木（TREE。スギ・ヒノキなど）。雑草（WEED）は返らない。沖縄はスギ・ヒノキがほぼないので、樹木の値は出ないか低いことが多い
- 過去の分は取れない（今日から先の予報だけ）。毎日その日の分を貯めるので、使い始める前の日の花粉はない
- 規約：保存してよいのは「当日の予報の値」だけで、365日まで。`daily.py` が365日を過ぎた行を毎日消す。翌日以降の予報は保存しない。花粉の値を見せるときは「Includes pollen data from Google」を添える（`get_records` の `pollen_source`）
- 回数の目安：地域ごとに1日1回（`daily.py`）と、記録のときにその日の分がまだないとき（取れなかった日も、サーバー1台につき地域・日ごとに1回だけ）

## 集計 SQL の例

下の例は全員の分をまとめて見る。人が2人以上になったら、`WHERE user_id = 1` のように絞る（`symptom_with_weather` にも `user_id` がある）。

症状ごとに、段階（なし／少しある／つらい）別の気象の平均を見る：

```sql
SELECT i.symptom,
       i.level                        AS 段階,  -- none / mild / severe（値なしは除く）
       count(*)                       AS 回数,
       round(avg(w.humidity), 0)      AS 平均湿度,
       round(avg(w.wind_speed), 1)    AS 平均風速,
       round(avg(w.pm2_5), 1)         AS 平均PM25
FROM symptom_items i
JOIN symptom_with_weather w ON w.id = i.symptom_log_id
WHERE i.level IS NOT NULL
GROUP BY i.symptom, i.level
ORDER BY i.symptom, i.level;
```

風向き別に、症状の回数といちばん重い段階の平均（なし＝0・少しある＝1・つらい＝2。値なしは数えない）を見る（特定の方角の風で悪化するか）：

```sql
SELECT wind_dir_16,
       count(*)                  AS 回数,
       round(avg(CASE max_level WHEN 'none' THEN 0 WHEN 'mild' THEN 1 WHEN 'severe' THEN 2 END), 1) AS 平均の段階
FROM symptom_with_weather
WHERE wind_dir_16 IS NOT NULL
GROUP BY wind_dir_16
ORDER BY 回数 DESC;
```

前日・2日前の天気と並べる（「雨の次の日に出る」のような時間のずれを見る）。`daily_weather` に日ごとの天気を貯めておく必要がある（`PYTHONPATH=src .venv/bin/python -m allergy_log.daily` を1日1回）。天気は地域ごとなので、`area_id`（下の例は既定の地点の 1）でそろえる：

```sql
WITH symptom_days AS (
    SELECT (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day,
           max(max_level) AS いちばん重い段階
    FROM symptom_with_weather
    GROUP BY 1
)
SELECT s.day, s.いちばん重い段階,
       d0.weather_text AS 当日, d0.precipitation_sum AS 当日の雨mm,
       d1.weather_text AS 前日, d1.precipitation_sum AS 前日の雨mm, d1.humidity_mean AS 前日の湿度,
       d2.weather_text AS 二日前, d2.precipitation_sum AS 二日前の雨mm
FROM symptom_days s
LEFT JOIN daily_weather d0 ON d0.date = s.day     AND d0.area_id = 1
LEFT JOIN daily_weather d1 ON d1.date = s.day - 1 AND d1.area_id = 1
LEFT JOIN daily_weather d2 ON d2.date = s.day - 2 AND d2.area_id = 1
ORDER BY s.day DESC;
```

症状がない日も含めて「前日に雨が降った日は、症状が出やすいか」を見る：

```sql
SELECT (d1.precipitation_sum >= 1)          AS 前日に雨,
       count(*)                             AS 日数,
       count(s.day)                         AS 症状が出た日数,
       round(100.0 * count(s.day) / count(*), 0) AS 割合
FROM daily_weather d0
JOIN daily_weather d1 ON d1.date = d0.date - 1 AND d1.area_id = d0.area_id
LEFT JOIN (SELECT DISTINCT (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day FROM symptom_logs) s
       ON s.day = d0.date
WHERE d0.area_id = 1
GROUP BY 1;
```

薬が効いていそうな症状は段階が値なし（NULL）なので、段階の集計には入らない。薬の前後を記録していたころ（2026-12-24 まで）の記録で薬の影響を分けたいときは、`WHERE medication_status <> 'after'` で、飲んだ後の記録を外す。

## 記録する（Python）

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
PYTHONPATH=src .venv/bin/python -m allergy_log.record --items "目のかゆみ=つらい,鼻づまり=少しある,くしゃみ=null" --note "朝から"
```

`src/allergy_log/` の分け方：

| ファイル | 役割 | 依存 |
|---|---|---|
| `config.py` | 環境変数（ローカルは `.env`）から DB の接続先・既定の地点・人（`ALLERGY_LOG_USER_ID`）を読む。日本時間の扱い | なし |
| `weather.py` | Open-Meteo から気象と PM2.5 を取る（記録した時刻・日ごと・1時間ごと） | 標準ライブラリと `config.py` |
| `repository.py` | Postgres への接続（タイムゾーンを日本時間に固定）と INSERT / UPSERT。今の人を決める `resolve_user_id`・人ごとの症状名 `known_symptoms` | psycopg |
| `pollen.py` | Google Pollen API から、その地点の当日の花粉指数を取る（イネ科・樹木・植物ごと。Google の規約で、保存は当日の分だけ） | 標準ライブラリ |
| `area.py` / `municipalities.txt` | 住まい・記録の場所（市区町村か、その中の地名まで）を名前から決め、座標を国土地理院の住所検索で引く | 標準ライブラリ |
| `record.py` | 上をつなぐ `record_symptom()`、記録の場所と天気の地点 `record_place()` と CLI | `area.py`・`pollen.py`・`repository.py`・`weather.py` |
| `parse.py` | 話しかけた文を、ローカル LLM（Ollama）で記録の形に読み取る | Ollama（標準ライブラリで呼ぶ） |
| `daily.py` | 日ごとと1時間ごとの天気を、だれかの住まいになっている地域ごとに `daily_weather`・`hourly_weather` に貯める（1日1回）。最後に `refetch.py` で天気のない記録も埋める | `weather.py`・`pollen.py`・`repository.py`・`refetch.py` |
| `before.py` | 記録ごとの、申告前24時間の1時間ごとの雨と湿度を、読むときに組み立てる（DB には書かない）。`hourly_weather` にある時刻はそこから、ない時刻（出先・今日の取得のあと）だけ Open-Meteo から取る。長さは `HOURS_BEFORE` | `record.py`・`repository.py`・`weather.py` |
| `refetch.py` | 記録のときに天気が取れなかった記録を拾い、記録の時刻と場所で取り直す（90日前まで） | `record.py`・`repository.py` |
| `dashboard.py` / `dashboard.html` | 話しかけて記録し、天気と症状を見るローカル専用の画面 | 上のすべて |
| `http_app.py` | HTTP で待ち受けるアプリ（FastAPI）。画面・API・ログインの窓口と、MCP の SDK が作る `/mcp` を1つに載せる。仕様の画面（`/docs`）は手元だけで、本番には出さない | fastapi・mcp |
| `web.py` / `web.html` | ブラウザで見る記録のページ（`/app`）。Cognito（Google）でログインした本人の、記録の一覧と傾向（下の「ブラウザで見る記録のページ」） | `dashboard.py`・`repository.py`・`signup.py`・`auth.py`・`oauth_dcr.py`・`pollen.py`・`analysis.py`・fastapi・psycopg |
| `demo.py` | 画面の見本用に、作り物の記録・天気・花粉を手元の空の DB に入れる | `repository.py` |
| `mcp_server.py` | 記録・症状名の一覧・住まいの登録・天気と症状の一覧・傾向の計算を MCP の道具として出す（下の「MCP」） | `before.py`・`record.py`・`dashboard.py`・`repository.py`・`area.py`・`pollen.py`・`daily.py`・`auth.py`・`oauth_dcr.py`・`signup.py`・`account.py`・`web.py`・`analysis.py`・`agent.py`・mcp |
| `auth.py` | MCP の HTTP の認証。Cognito が出したアクセストークン（JWT）を確かめ、Cognito まわりの設定（URL の検査 `check_url` を含む）を読む | PyJWT・mcp |
| `oauth_dcr.py` | claude.ai に URL を貼るだけで繋がるようにする動的クライアント登録（DCR）の窓口と、そのメタデータ | `auth.py`・fastapi |
| `signup.py` | 新しい人の登録と、利用規約・プライバシーポリシーへの同意の画面。`/authorize`・`/token` の中継 | `repository.py`・`oauth_dcr.py`・fastapi |
| `account.py` | 退会：その人の記録と人の行、Cognito のログインのアカウントを消す | `repository.py`・boto3（HTTP で動かすときだけ） |
| `analysis.py` | `/app` の「AI に聞く」。Amazon Bedrock の Claude に道具を渡し、調べて答えさせる（`BEDROCK_MODEL_ID` が空なら出さない） | `agent.py`・anthropic（使うときだけ） |
| `agent.py` | 画面の AI が使う道具（読み取りだけ）。傾向のまとめ・条件で比べる計算は、MCP の道具も同じものを使う | なし |
| `db_init.py` | `db/init/*.sql` のうち、まだ流していないものを順に流し、`schema_migrations` に記録する（`--migrate`。ECS の1回きりのタスクでも使う）。起動時の「流していない SQL」の警告も | `repository.py`・`config.py` |
| `lambda_handler.py` | Lambda に載せるときの入り口の見本（今は使わない） | `record.py` |

テスト（DB にも外部の API にも繋がない、純粋な関数だけ。標準ライブラリの unittest。DB を使う通しの試験は `ALLERGY_LOG_MCP_IT=1` のときだけ動く。下の「MCP」）：

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
```

## ダッシュボード（話しかけて記録・天気と症状を見る）

```sh
PYTHONPATH=src .venv/bin/python -m allergy_log.dashboard   # http://127.0.0.1:8765
```

上から順に、次のものが並ぶ。

- **話しかけて記録**：欄に書くか 🎤 で話す（例：「目がすごくかゆい、鼻はちょっと詰まってる」）→「読み取る」で、ローカル LLM が症状ごとの段階・時刻・場所・メモに読み取る → 画面で確かめて直し、「記録する」で保存する。読み取っただけでは保存しない
  - キー操作：Enter で読み取る（Shift+Enter で改行）、確認中は Cmd/Ctrl+Enter で記録、Esc でやめる。未来の時刻（10分より先）は記録できない
- **今日**：朝7時の天気（天気・気温・風・湿度・PM2.5・1日の雨）と、今日の最新の記録の症状
- **毎日の天気と症状**：日付が右へ進む表。上に天気（朝7時）、区切りの下に症状（🙂 なし・😣 少しある・😫 つらい）。同じ日は縦の1列。右端が今日で、開くと右端を見せる。「＋ PM2.5・気温」で行を足せる
  - 薄い字は予報の値。その日のうちに取った雨（1日）と、7時より前に取った朝7時の値は予報なので、今日のカードにも「予報」と書き添える。翌日以降に `daily.py` を流すと確定値に置き換わる
- **最近の記録**：今日のカードに出したもの以外の、直近の記録
- 期間は 今月（既定）・2週間・30日・90日 を切り替えられる。ライト・ダークの両方に対応
- 127.0.0.1 だけで待ち受ける（Host・Origin を確かめる）。外部のライブラリや CDN は使わない
- 過去の天気をまとめて入れるときは `PYTHONPATH=src .venv/bin/python -m allergy_log.daily --past-days 30`（最大92日。それより前は `--since 2025-12-01`）
- 記録のときに天気が取れなかった記録は、`PYTHONPATH=src .venv/bin/python -m allergy_log.refetch`（直近7日。`--days 90` まで、`--dry-run` で件数だけ）で、記録の時刻と場所の天気を取り直す。`daily.py` も最後に直近の分を埋める
- ポートは `.env` の `DASHBOARD_PORT` で変えられる（既定 8765）

### ローカル LLM（Ollama）の用意

話しかけた文の読み取りは、Mac の上の Ollama だけで行う（API キー不要。文は外部に送らない）。

🎤 の音声入力だけは、ブラウザの音声認識を使う。Chrome で端末の中の認識（日本語）が使えるときはそちらを使い、使えないときは音声が Google の音声認識サービスに送られる（ボタンにカーソルを合わせると、どちらかが出る）。初回に 🎤 を押すと、端末の中で使う日本語の認識を入れにいく。気になるときは 🎤 を使わず、文字で書く。

```sh
brew install ollama            # または https://ollama.com のアプリを入れる
ollama pull qwen2.5:7b         # 初回だけ。モデル（約 4.7GB）を取ってくる
ollama serve                   # 起動（アプリを入れた場合は、アプリを開けば上がっている）
```

URL とモデルは `.env` の `OLLAMA_URL`・`OLLAMA_MODEL` で変えられる（既定は `http://127.0.0.1:11434`・`qwen2.5:7b`）。画面に「モデルがありません」と出たら `ollama pull`、「繋がりません」と出たら `ollama serve` を確かめる。

## MCP（claude.ai から記録するための土台）

`mcp_server.py` は、記録と一覧を MCP の道具（tool）として出すサーバー。**claude.ai のカスタムコネクタから使うための土台**で、今はローカルで stdio か HTTP（ローカルの既定は `127.0.0.1` だけ）で動かして試験する（ローカルの Claude Code には登録しない。手元の読み書きは SQL と CLI で足りるため）。公開と認証は段階2〜5で行う（[`TODO.md`](TODO.md) の「ロードマップ」）。

話しかけた文の読み取りは、呼び出す側の Claude が行う（ここではローカル LLM を使わない）。

| 道具 | すること |
|---|---|
| `record_symptom` | 症状ごとの段階（`items`：「なし」「少しある」「つらい」、薬が効いていそう・分からないときは null）・メモ・時刻（`recorded_at`、ISO 8601。時差なしは日本時間、省略は今）を1件記録し、その時刻の天気も保存する。保存した id・時刻・段階と天気の要約（取れなければ `weather_error`）を返す |
| `list_symptoms` | これまでの症状名（よく使う順）。表記ゆれで別の症状にならないよう、記録の前に見る |
| `get_records` | 直近 `days` 日（7〜365、既定14）の、日ごとの朝7時の天気（天気・気温・湿度・風速・16方位・風力・PM2.5）・1日の雨・症状ごとのいちばん重い段階・予報の印と、最近の記録 |
| `get_weather_before` | 直近 `days` 日（7〜90、既定14）の記録ごとに、申告した時刻からさかのぼった24時間の、1時間ごとの雨量・湿度（申告した場所の分）と、最後に雨が降ってからの時間・雨の合計・症状の段階と、雨がやんでからの時間ごとの重さの平均（画面の AI と同じ計算）を返す（`before.py`・`agent.py`） |
| `summarize_trends` | 目・鼻・全体の傾向（平均・前半と後半・重くなりやすかった条件）をまとめて計算する。期間は `days`（7〜365、既定30）か `this_month`。画面の「AI に聞く」と同じ計算（`agent.py`）で、Bedrock は呼ばない |
| `compare_conditions` | 症状1つ（`symptom`）について、条件（`conditions`、1〜4個）に合う日と合わない日の平均と日数を比べる。期間と計算は `summarize_trends` と同じ |
| `set_home_area` | 住まい（市区町村か、その中の地名まで）を登録する（天気はその位置で取る） |
| `export_my_records` | 自分の記録をすべて書き出す（古い順。時刻・場所・段階・メモと、その時の天気。前の記録に薬の前後・薬の名前があれば、それも。座標・花粉・天気の生データは入れない）。`count_only` で件数だけ |
| `update_record` | 記録1件の段階（丸ごと入れ替え）・メモを直す。時刻・場所は直せない（消して記録し直す） |
| `delete_record` | 記録1件を消す。`expected_recorded_at` に、その記録の時刻（分まで）を渡したときだけ消す |
| `delete_my_records` | 自分の記録をすべて消す。`confirm` に「すべての記録を消す」、`expected_count` に今の件数（`export_my_records` の `count_only`）を渡したときだけ消す。住まいの登録とログインは残る |
| `delete_my_account` | 退会する（HTTP だけ）。`confirm` に「退会する」、`expected_count` に今の件数を渡したときだけ、記録・`users` の行（同意の記録も）と Cognito のユーザーを消す。Cognito を消せなければ何も消さない |

道具は、今の人（`ALLERGY_LOG_USER_ID`、なければ `users` の1人だけの人）の分だけを読み書きする。HTTP では、ログインした人（下の「認証（Cognito）」）。

入力の確かめ（段階は言葉（数字は弾く）、未来・1年より前の時刻を弾く、症状名30文字・メモ200文字まで）は画面と同じ。DB のエラーは種類の名前だけを返す。

試験の動かし方：

```sh
.venv/bin/pip install -r requirements.txt                  # mcp（公式の Python SDK）を入れる
PYTHONPATH=src .venv/bin/python -m allergy_log.mcp_server  # stdio で起動（stdout は MCP のやり取りだけ。ログは stderr）
```

通しの試験（MCP のクライアントから stdio で道具を呼ぶ）は、使い捨ての DB `allergy_log_test` で行う。本物の `allergy_log` には書かない。天気の取得で Open-Meteo に繋がる。

```sh
docker compose exec -T db createdb -U allergy allergy_log_test
for f in db/init/0*.sql; do docker compose exec -T db psql -U allergy -d allergy_log_test -q -v ON_ERROR_STOP=1 -f /dev/stdin < "$f"; done
ALLERGY_LOG_MCP_IT=1 PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_mcp_stdio -v
ALLERGY_LOG_MCP_IT=1 PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_users -v   # 2人の記録が混ざらないこと（天気は取らない）
docker compose exec -T db dropdb -U allergy allergy_log_test
```

`ALLERGY_LOG_MCP_IT=1` がないときは、ふだんの unittest で飛ばす。

### HTTP（Streamable HTTP）で動かす

同じ道具を、HTTP でも出せる。ローカルの既定では `127.0.0.1` だけで待ち受ける（LAN からは繋がらない）。AWS のコンテナ（ECS）の中だけは、ロードバランサーから届くように `MCP_HOST=0.0.0.0` で全部の口で待ち受ける（`0.0.0.0` 以外は受け付けない。手元の Mac で LAN に開かないため）。**Amazon Cognito のアクセストークン（Google でログイン）を送ってきた、登録済みの人だけを通す**（段階4）。

```sh
PYTHONPATH=src .venv/bin/python -m allergy_log.mcp_server --http   # http://127.0.0.1:8766/mcp（MCP_TRANSPORT=http でも同じ）
```

- ポートは `.env` の `MCP_PORT` で変えられる（既定 8766）
- Host は `127.0.0.1:<ポート>`・`localhost:<ポート>` だけを通す（DNS リバインディング対策。ほかは 421）。Origin が付いていれば、同じ2つだけを通す（ほかは 403）
- セッションを持たない形（stateless）で、応答は SSE でなく JSON 1つで返す（道具は1回の呼び出しで終わるため。再起動や、あとで複数台で動かすときに困らない）
- 試し方：MCP Inspector（`npx @modelcontextprotocol/inspector` を開き、Transport に Streamable HTTP、URL に `http://127.0.0.1:8766/mcp`）。Inspector の画面の Origin（`http://localhost:6274` など）は通さないので、Inspector の中継（proxy）経由で繋ぐ。ログインまで試すには、Cognito のアプリクライアントのコールバック URL に Inspector の URL を足す
- 通しの試験（上と同じ使い捨ての DB で。手元に作り物の Cognito（JWKS を返す小さなサーバーと、そこで署名したトークン）を立て、`--http` で空いているポートに起動する。トークンなし・偽物・期限切れ・登録していない人・スコープ不足が断られ、登録した人なら道具が呼べるのを確かめて止める）：`ALLERGY_LOG_MCP_IT=1 PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_mcp_http -v`
- claude.ai のカスタムコネクタは、公開の HTTPS の URL（ポートの指定なし）が要るので、このままでは繋がらない。トンネルで公開するのは段階5

### 認証（Cognito）

ログインは、Cognito のユーザープールのマネージドログインから、Google で行う（Cognito に Google を外部の IdP として足す）。MCP サーバーは、トークンを確かめるだけ（`src/allergy_log/auth.py`）。

```
MCP クライアント（claude.ai）──①──▶ MCP サーバー：401 と、保護されたリソースのメタデータの場所
                              ──②──▶ /.well-known/oauth-protected-resource/mcp：Cognito の場所・スコープ
                              ──③──▶ Cognito のマネージドログイン ──▶ Google でログイン
                              ◀─④── Cognito のアクセストークン（JWT）
                              ──⑤──▶ MCP サーバー：Bearer トークン → 確かめて道具を呼ぶ
```

- 確かめること：Cognito の公開鍵（JWKS）での RS256 の署名・`iss`（このユーザープール）・期限・`token_use=access`・`client_id`（`.env` のもの）・スコープ（`COGNITO_SCOPE`）・`sub` が `users.cognito_sub` にあること
- だめなら 401（`WWW-Authenticate` にメタデータの場所）。スコープが足りなければ 403。理由はログに種類だけ出し、トークンは出さない
- **Google でログインできる人なら、だれでも Cognito のユーザーにはなれる。** 記録を読み書きできるのは `users.cognito_sub` に登録した人だけ
- 自分を登録する：一度ログインしたあと、Cognito のユーザーの一覧で自分の `sub` を見て、`UPDATE users SET cognito_sub = '<sub>' WHERE name = 'owner';`
- `.env` に書くもの（HTTP で動かすときは必須。足りなければ起動しない）：

| 名前 | 例 | 中身 |
|---|---|---|
| `COGNITO_REGION` | `ap-northeast-1` | ユーザープールのリージョン |
| `COGNITO_USER_POOL_ID` | `ap-northeast-1_AbCdEf123` | ユーザープールの ID |
| `COGNITO_CLIENT_IDS` | `1a2b3c...` | 受け付けるアプリクライアントの ID（カンマ区切りで複数可） |
| `COGNITO_SCOPE` | `allergy-log/mcp` | このサーバー用のスコープ（Cognito のリソースサーバーで作る） |
| `MCP_PUBLIC_URL` | `https://<公開の名前>/mcp` | 任意。外から見た、この MCP サーバーの URL（既定 `http://127.0.0.1:<ポート>/mcp`。段階5で公開の URL にする。https なら、そのホスト名も Host・Origin の許可に足す。パスは `/mcp`） |

### URL を貼るだけで繋ぐ（動的クライアント登録）

Cognito は動的クライアント登録（DCR）に対応していないので、そのままでは claude.ai に Client ID とシークレットを手で入れる必要がある。
`.env` に下の表の上の2つ（3つ目は任意）を入れると、このサーバーが DCR の窓口を出し、claude.ai には URL を貼って Google でログインするだけで繋がる（`src/allergy_log/oauth_dcr.py`）。

- `/.well-known/oauth-protected-resource/mcp` の認可サーバーを、Cognito ではなくこのサーバー（の origin）にする
- `/.well-known/oauth-authorization-server`：ログインの入口（`/authorize`）・トークン（`/token`）・`/register` を返す。どれもこのサーバー
- `/register`：どの登録にも、シークレットのない共通のアプリクライアント（Cognito の public client）の ID を返す。戻り先は `MCP_REDIRECT_URIS` のものだけ（Cognito のコールバック URL も同じ）。claude.ai は PKCE（S256）を使う。Cognito 側が PKCE を必須にするかは未確認
- クライアントを全員で共有しても、読み書きできるのはトークンの `sub` の人の記録だけ（上と同じ）
- ⚠️ URL を知っていればだれでも Google でログインまで進め、Cognito のユーザーが増える。/authorize を通らずに Cognito へ直接ログインしても、Cognito にはユーザー（メールアドレスを含む）ができる（`users` はできないので MCP は 401）。絞るなら Cognito の事前サインアップの Lambda などで（未対応）

#### 登録と同意（`src/allergy_log/signup.py`）

メールとパスワードでの登録はない。初めての人も、Google でログインするだけで登録される。その前に、利用規約・プライバシーポリシーへの同意を取る。

1. `GET /authorize`：同意画面。claude.ai が付けてきた値（client_id・戻り先・PKCE）を先に確かめる
2. `POST /authorize`：同意すると、この手続きの `code_challenge` を `pending_consents` に残し、Cognito に `identity_provider=Google` を付けて送る（Cognito の画面を飛ばし、すぐ Google のログインになる）
3. `POST /token`：本文をそのまま Cognito に渡す。認可コードのときは、返ってきたトークンの `sub` と、`code_verifier` から出し直した `code_challenge` で、2 の同意と結び付ける。初めての人なら `users` を作り、`consents` に版を書く。結び付かなければトークンを返さない（更新トークンも取り消す）。更新（`refresh_token`）のときも、今の版に同意していなければ `invalid_grant` を返す
4. MCP は、今の版（`signup.TERMS_VERSION`）に同意した人だけを通す。版を上げると全員が 401 になり、トークンの更新も断るので、つなぎ直すと同意画面が出る

画面：`/terms`（利用規約）・`/privacy`（プライバシーポリシー）。本文は `src/allergy_log/pages/`。⚠️ 運営者・連絡先は空欄のまま（埋めてから公開する）

| 名前 | 例 | 中身 |
|---|---|---|
| `COGNITO_PUBLIC_CLIENT_ID` | `2b3c4d...` | シークレットのないアプリクライアントの ID（`infra/cognito` の `cognito_public_client_id`）。`COGNITO_CLIENT_IDS` にも入れる。空なら DCR を出さない |
| `COGNITO_LOGIN_DOMAIN` | `https://<名前>.auth.ap-northeast-1.amazoncognito.com` | Cognito のログインのドメイン（`infra/cognito` の `login_domain`） |
| `MCP_REDIRECT_URIS` | `https://claude.ai/api/mcp/auth_callback` | 任意。受け付ける戻り先（カンマ区切り）。Cognito のアプリクライアントのコールバック URL と同じにする |

- AWS・Google 側の用意（ユーザープール・Google の OAuth クライアントなど）は [`TODO.md`](TODO.md) の段階4にまとめている

### ブラウザで見る記録のページ（`/app`。`src/allergy_log/web.py`）

ブラウザで開き、Google でログインすると、自分の記録だけが見られる1枚のページ。中身は2つだけ（記録の入力・直し・削除は Claude から）。

- 傾向：期間（今月・2週間・30日・90日）の記録の数、毎日の表（1日または記録1件が1行で、新しい日が上。左から日付・症状・天気。見出しと日付は動かしても残る）、天気ごとの症状の重さ（低い・中くらい・高いの3つに分けた平均）
- 記録の一覧：記録ごとに、症状と段階・メモと、記録したときの天気（気温・湿度・風・PM2.5）と花粉。症状でしぼる・つらいだけ

画面と役目（認可コード + PKCE。シークレットのない Web 用のアプリクライアント）:

| 機能 | 画面 | 役目 |
|---|---|---|
| ログイン画面 | `GET /app/welcome` | 入口。「登録済みの方（Google でログイン）」と「はじめての方（新規登録）」を分けて並べる。ログインしていない人は `/app` からここへ |
| 新規登録 | `GET・POST /app/signup` | Google でログインする**前に**規約に同意してもらう。同意したら code_challenge を `pending_consents` に残して Cognito へ（claude.ai の入口 `/authorize` と同じ仕組み） |
| ログイン | `GET /app/login` → `GET /app/callback` | 同意なしで Cognito へ。戻ったら state を確かめてトークンを取り、`signup.finish_login` で行き先を決める（下の表） |
| 規約への同意 | `GET・POST /app/consent` | 規約を改めたあとの同意のし直しだけ。登録済みの人にしか出さず、アカウントは作らない |

`/app/callback` の行き先（claude.ai の `/token` と同じ決め方。アカウントを作るのは `signup.finish_login` だけ）:

| ログインした人 | 行き先 |
|---|---|
| ✅ 新規登録の同意と結び付いた | アカウントを作って `/app` |
| ✅ 今の版に同意済み | `/app` |
| 🟡 登録済みで、前の版にしか同意していない | `/app/consent` |
| ❌ 未登録（新規登録を通らずにログインした・退会済み） | できたばかりの Cognito のユーザーを消し、「まだ登録されていません」と新規登録へ案内（Cookie は入れない） |
| ⚠️ DB に繋がらない | 503。Cognito のユーザーは消さない（claude.ai の `/token` も同じ） |

- Cognito には Google での登録を前もって断る仕組みがないので、未登録の人のユーザーは、できた直後に消す（`cognito-idp:AdminDeleteUser`。退会と同じ権限）。claude.ai の `/token` でも、同意と結び付かない初めての人は同じく消す
- アクセストークンは `__Host-al_session`（HttpOnly・Secure・SameSite=Lax）に入れる。サーバーには何も残さず、毎回 JWKS で確かめる。切れた・未登録になった（退会した）ら Cookie を消してログイン画面へ
- `POST /app/signup`・`/app/consent`・`/app/logout` は Origin を確かめる。`POST /app/logout` は Cognito のログアウトを通して `/app/signed-out` へ
- 退会した人がもう一度使うときは、新規登録からやり直す（空のアカウントで登録し直す。記録は戻らない）

- Web 用のクライアントのスコープは `openid` だけ。`COGNITO_CLIENT_IDS` に入れないので、このトークンでは `/mcp` を使えない（ページの側も Web 用のクライアントのトークンしか受け付けない）
- CSP は、ページの `<script>`・`<style>` のハッシュだけを許す（`web.html` の `<script>`・`<style>` は1つずつにし、`style=""` を使わない）
- 画像は `img-src data:` だけを許す（タブのアイコンを data: の SVG にしているため。ロゴは HTML に直接書いた SVG）

| 名前 | 例 | 中身 |
|---|---|---|
| `COGNITO_WEB_CLIENT_ID` | `5e6f7a...` | Web 用のアプリクライアントの ID（`infra/cognito` の `cognito_web_client_id`。`web_origin` を入れると作る）。空なら `/app` を出さない。`COGNITO_PUBLIC_CLIENT_ID`・`COGNITO_LOGIN_DOMAIN` も要る |

AWS 側（CloudFront のドメインは infra/app で決まるので、2回に分ける）:

1. `infra/app` を `cognito_web_client_id` が空のまま apply し、CloudFront のドメインを確かめる
2. `infra/cognito` に `web_origin`（例：`https://dxxxx.cloudfront.net`）を入れて apply し、`cognito_web_client_id` を出す
3. その ID を `infra/app` の `cognito_web_client_id` に入れて apply する。ALB は `/app`・`/app/*` をコンテナに回す（`infra/app/alb.tf`）。`/app` が開けるのは、この手順のあと

見本のデータで画面を見る（本物の記録を写さないため。手元の空の DB にだけ入る）:

```sh
DATABASE_URL=postgresql://...@127.0.0.1:5432/... PYTHONPATH=src .venv/bin/python -m allergy_log.demo --days 90
```

### 画面の AI（Bedrock。`src/allergy_log/analysis.py`・`agent.py`）

`/app` の「天気との関係」の「AI に聞く」で質問すると、Amazon Bedrock の Claude が道具を選んで記録を調べ、400字くらい（傾向のまとめは700字くらい）で答える。質問の例のボタンは、押すとそのまま聞く。質問を書かなければ、期間の傾向をまとめる。モデルは `BEDROCK_MODEL_ID` で選ぶ。日本の中だけで動く `jp.anthropic.claude-` のものなら何でもよい。今は Sonnet 4.6。5.5 の世代は、AWS がこのアカウントに開けていない（2026-12-28）。bedrock-runtime。処理は東京・大阪の中だけ。

流れ（`Analyzer`）：質問と記録のあらましを渡す → AI が道具を選ぶ → サーバーが実行して結果を返す → くり返し → 答え。AI を呼ぶのは1回の質問で5回まで。5回目か、始めて50秒を過ぎたら、道具を使わせずにまとめさせる。

| 道具（`agent.py`） | すること |
|---|---|
| `summarize_trends` | 期間の傾向をまとめる。目・鼻・全体ごとに、重さの平均、前半と後半、重くなりやすかった条件（差の大きい順）を計算する。答えは「目の症状」「鼻の症状」「まとめ」の形 |
| `read_records` | 日ごとの症状・朝7時の天気・雨・花粉を読む |
| `compare_conditions` | 条件（組み合わせ・前の日の値も）に合う日と合わない日で、症状の重さの平均と日数を計算する |
| `weather_before_records` | 記録の前24時間の雨と湿度、雨がやんでからの時間ごとの平均（`before.py` を使う） |

- リクエストとレスポンスの例、API との違いは [ai-tools.md](ai-tools.md)。道具を変えたら、そちらも直す
- 道具は読み取りだけ。だれの記録かはサーバーがログインから決め、AI の引数では選べない
- 渡すのは、質問の文と道具の結果だけ。メモ・薬・場所・記録の id は渡さない。症状名は自由入力なので、30字を超えるものは渡さない
- 質問・頼んだ中身・答えはログに出さない（出すのは stop_reason・トークンの数・道具の名前だけ）
- 記録のある日が3日より少ないと答えない。1人あたり30秒に1回・24時間で20問まで（タスクのメモリで数えるので、配置し直すと数え直しになる。タスクが1つの前提）
- `POST /app/api/analysis`（Origin を確かめる。費用がかかるので、ほかのサイトからは呼ばせない）。答えは1行に1つの JSON（`step`・`answer`・`error`）で順に流す。Bedrock からは流さずに受け取るので、許可は `bedrock:InvokeModel` だけでよい
- 認証は ECS のタスクロール（推論プロファイルと東京・大阪のモデルへの `bedrock:InvokeModel`。`infra/app/ecs.tf` の `task_bedrock`）
- `SYSTEM`・道具の説明・モデルを変えたら、`evals/ask_ai.py` で採点する（答えの分かっている架空の記録に11問。本物の Bedrock を呼ぶので費用がかかる）
- 渡すものを増やすときは、プライバシーポリシーも直して `TERMS_VERSION` を上げる

| 名前 | 例 | 中身 |
|---|---|---|
| `BEDROCK_MODEL_ID` | `jp.anthropic.claude-sonnet-4-6` | 空なら分析を出さない（ボタンも出ない） |
| `BEDROCK_REGION` | `ap-northeast-1` | 省くと `AWS_REGION`、それもなければ `ap-northeast-1`（Terraform からは常に `bedrock_region` が入る） |

使い始める手順（どれも AWS の変更なので、実行の前に確かめる）:

1. Bedrock のコンソールで、ap-northeast-1 の使いたい Claude のモデルを使えるようにする（モデルアクセス）
2. `infra/app/production.auto.tfvars` の `bedrock_model_id` に入れて `main` に push する（IAM の許可と環境変数が自動で反映される。モデルを替えるときも、ここを変えるだけ）
3. イメージを作り直して配置する（`anthropic[bedrock]` を足したため）

## Lambda への移行の考え方

- `record_symptom()` は接続を引数で受け取るので、CLI・Lambda・MCP サーバーのどこからでも同じ処理を呼べる
- 設定は環境変数だけから読む。Lambda では `DATABASE_URL`（と、既定の地点を使うなら `LOCATION_LAT`・`LOCATION_LON`）を設定する（パスワードは Secrets Manager か SSM に置く）
- DB は Mac の Docker から RDS / Aurora Serverless などへ移す。スキーマは `db/init/*.sql` をそのまま流せる
- Lambda から DB に繋ぐ数が増えるなら RDS Proxy を挟む
- 気象の取得（`weather.py`）だけを、別の Lambda で毎時動かす形にも切り出せる（症状がない日との比較用）

## セキュリティ

健康の記録と自宅の座標を扱うので、次のようにしている。

- **外から繋がらない**：DB とダッシュボードは `127.0.0.1` だけで待ち受ける。ダッシュボードは Host を確かめ（DNS リバインディング対策）、POST は Origin と Content-Type も確かめる（CSRF 対策）
- **画面**：すべての応答に `Content-Security-Policy`（HTML の中の `<script>`・`<style>` のハッシュだけを許す。毎回 HTML から計算する）・`X-Frame-Options: DENY`・`X-Content-Type-Options: nosniff`・`Referrer-Policy: no-referrer` を付ける。`Server` ヘッダーに Python の版を出さない。症状名・メモは `textContent` で入れる。HTML に `style=""` や `onclick=""` を書くと CSP で止まるので、class か JS の `el.style` を使う
- **重い処理・大きな入力**：POST の本文は 10KB まで（超えたら 413）。ローカル LLM の読み取りは同時に1つ（2つ目は 429）。黙った接続は15秒で切る
- **秘密情報**：`.env`（パスワード・座標）は git に入れない。パスワードがダミー（`change-me`）のままなら起動しない。DB のコンテナには `POSTGRES_USER`・`POSTGRES_PASSWORD`・`POSTGRES_DB` だけを渡す（座標は渡さない）
- **データ**：DB は Docker のボリュームにあり、リポジトリには入らない。書き出した SQL・JSON・CSV なども `.gitignore` 済み
- **エラー**：天気が取れなかったときは、例外の種類の名前だけを返す（URL に入った座標などを出さない）
- **版の固定**：`psycopg` と Postgres のイメージ（digest）を固定している。上げるときは、まとめて書き換えて動作確認する
- **音声**：🎤 はブラウザの音声認識を使う（上の「ローカル LLM（Ollama）の用意」を参照）

まだ決めていないこと（Lambda・RDS に移す前の前提、座標の保存、Mac の中のデータの暗号化とバックアップ）は [`TODO.md`](TODO.md) の「要相談」にまとめている。

## 構成の選択肢（未決定）

| 案 | 流れ | 良い点 | 気になる点 |
|---|---|---|---|
| Claude Code 経由 | Duet に話す → Mac 上の Claude Code が Open-Meteo を取得して `psql` で INSERT | 追加のサーバーが要らない。すぐ試せる | 毎回 Claude Code のセッションが要る。手順がプロンプト頼み |
| MCP サーバー | Mac 上に小さな MCP サーバー（ツール「症状を記録する」）を置き、Duet から呼ぶ | 記録の手順がコードで固定され、毎回同じ形で入る | サーバーの常駐と、Duet から Mac へ届く経路の用意が要る |

方針：MCP サーバーの形で進める（`mcp_server.py`）。claude.ai のカスタムコネクタから呼ぶ形にする（まずは Mac の上で動かしてトンネルで届け、必要なら AWS に移す）。進め方は [`TODO.md`](TODO.md) の「ロードマップ」
