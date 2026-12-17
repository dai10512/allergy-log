# allergy-log

アレルギー・花粉の症状を記録し、住んでいる地域（座標は `.env` の `LOCATION_LAT`・`LOCATION_LON`。git には入れない）の天気・湿度・風・PM2.5・花粉との関係を見て、原因の当たりをつける個人用アプリ。

## 起動・停止

前提：Docker Desktop が起動していること。

```sh
cp env.example .env           # 初回だけ。パスワードを変える（.env は git に入れない）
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

動作確認：`docker compose exec -T db psql -U allergy -d allergy_log < db/tests/smoke.sql`（1件入れて読み、取り消す）

## テーブル

- `symptom_logs`：症状（`recorded_at`・`symptoms text[]`・`severity 1〜5`・`note`）と、薬を飲む前か後か（`medication_status` = before / after / none / unknown、任意で `medicine_name`・`medicine_taken_at`）
- `symptom_items`：症状ごとの3段階（`level` 0=なし 1=ちょっと 2=ひどい）。1回の記録に、目のかゆみ・鼻づまりなどを1行ずつ。**全体の重さ `severity`（1〜5）は旧方式で任意**。これからは3段階を主に使う
  - 既存の DB には `docker compose exec -T db psql -U allergy -d allergy_log -1 -f /dev/stdin < db/init/002_symptom_items.sql` を1回流す
  - 記録の例：`PYTHONPATH=src .venv/bin/python -m allergy_log.record --items "目のかゆみ=ひどい,鼻づまり=ちょっと" --medication before --recorded-at 2026-12-17T08:00+09:00`（過去の時刻なら、その時刻の天気を取る）
- `hourly_weather`：1時間ごとの天気（0〜24時をそのまま。雨・湿度・風・気圧・PM2.5 など）。日ごとの集計や「何時から何時まで」の区切りは、ここから後で決め直せる。`daily.py` が日ごとの天気と一緒に貯める。既存の DB には `db/init/004_hourly_weather.sql` を1回流す
- `daily_weather` の朝7時の値（`at7_*`）：症状は7時半ごろに出ることが多いので、画面の天気は朝7時を基準にする（雨だけ1日の合計）。風力は `beaufort(m/s)` で求める。既存の DB には `db/init/003_daily_at7.sql` を1回流す
- `daily_weather`：症状と関係なく、日ごとの天気（雨量・湿度の平均・PM2.5 の平均など）。前日・2日前との比較用
- `weather_snapshots`：記録時点の気象（症状1件に1件）。天気コード（WMO）・気温・湿度・風速（m/s）・風向（度）・気圧・PM2.5・PM10・花粉（jsonb）・API の応答そのもの（`raw`）
- `symptom_with_weather`：上の2つを結合したビュー。風向を16方位に丸めた `wind_dir_16` 付き

データの取り先：天気・PM2.5 は Open-Meteo（キー不要。Forecast API と Air Quality API）。花粉は Google Pollen API（キーと課金が必要）なので、今は列だけ用意している。

## 集計 SQL の例

症状ごとに、段階（なし／ちょっと／ひどい）別の気象の平均を見る：

```sql
SELECT i.symptom,
       (ARRAY['なし','ちょっと','ひどい'])[i.level + 1] AS 段階,
       count(*)                       AS 回数,
       round(avg(w.humidity), 0)      AS 平均湿度,
       round(avg(w.wind_speed), 1)    AS 平均風速,
       round(avg(w.pm2_5), 1)         AS 平均PM25
FROM symptom_items i
JOIN symptom_with_weather w ON w.id = i.symptom_log_id
GROUP BY i.symptom, i.level
ORDER BY i.symptom, i.level;
```

風向き別に、症状の回数といちばん重い段階の平均（0〜2）を見る（特定の方角の風で悪化するか）：

```sql
SELECT wind_dir_16,
       count(*)                  AS 回数,
       round(avg(max_level), 1)  AS 平均の段階
FROM symptom_with_weather
WHERE wind_dir_16 IS NOT NULL
GROUP BY wind_dir_16
ORDER BY 回数 DESC;
```

前日・2日前の天気と並べる（「雨の次の日に出る」のような時間のずれを見る）。`daily_weather` に日ごとの天気を貯めておく必要がある（`PYTHONPATH=src .venv/bin/python -m allergy_log.daily` を1日1回）：

```sql
WITH symptom_days AS (
    SELECT (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day,
           max(max_level) AS いちばん重い段階,
           bool_or(medication_status = 'before') AS 薬の前の記録あり
    FROM symptom_with_weather
    GROUP BY 1
)
SELECT s.day, s.いちばん重い段階, s.薬の前の記録あり,
       d0.weather_text AS 当日, d0.precipitation_sum AS 当日の雨mm,
       d1.weather_text AS 前日, d1.precipitation_sum AS 前日の雨mm, d1.humidity_mean AS 前日の湿度,
       d2.weather_text AS 二日前, d2.precipitation_sum AS 二日前の雨mm
FROM symptom_days s
LEFT JOIN daily_weather d0 ON d0.date = s.day
LEFT JOIN daily_weather d1 ON d1.date = s.day - 1
LEFT JOIN daily_weather d2 ON d2.date = s.day - 2
ORDER BY s.day DESC;
```

症状がない日も含めて「前日に雨が降った日は、症状が出やすいか」を見る：

```sql
SELECT (d1.precipitation_sum >= 1)          AS 前日に雨,
       count(*)                             AS 日数,
       count(s.day)                         AS 症状が出た日数,
       round(100.0 * count(s.day) / count(*), 0) AS 割合
FROM daily_weather d0
JOIN daily_weather d1 ON d1.date = d0.date - 1
LEFT JOIN (SELECT DISTINCT (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day FROM symptom_logs) s
       ON s.day = d0.date
GROUP BY 1;
```

薬の影響を分けたいときは、`WHERE medication_status IN ('before', 'none')` で、飲む前の記録だけに絞る。

## 記録する（Python）

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
PYTHONPATH=src .venv/bin/python -m allergy_log.record --items "目のかゆみ=ひどい,鼻づまり=ちょっと" --medication before --note "朝から"
```

`src/allergy_log/` の分け方：

| ファイル | 役割 | 依存 |
|---|---|---|
| `config.py` | 環境変数（ローカルは `.env`）から DB の接続先と地点を読む | なし |
| `weather.py` | Open-Meteo から現在の気象と PM2.5 を取る | 標準ライブラリだけ |
| `repository.py` | Postgres への INSERT | psycopg |
| `record.py` | 上をつなぐ `record_symptom()` と CLI | 上の3つ |
| `daily.py` | 日ごとの天気を `daily_weather` に貯める（1日1回） | 上の3つ |
| `dashboard.py` / `dashboard.html` | グラフで見るローカル専用の画面 | psycopg |
| `lambda_handler.py` | Lambda に載せるときの入り口の見本（今は使わない） | `record.py` |

## ダッシュボード（グラフで見る）

```sh
PYTHONPATH=src .venv/bin/python -m allergy_log.dashboard   # http://127.0.0.1:8765
```

- 日ごとの3段グラフ（症状の重さ／雨量と湿度／PM2.5 と最高気温）、風向き別の症状、最近の記録
- 期間は 2週間・30日・90日 を切り替えられる。ライト・ダークの両方に対応
- 127.0.0.1 だけで待ち受ける。外部のライブラリや CDN は使わない（グラフは SVG で描く）
- 過去の天気をまとめて入れるときは `PYTHONPATH=src .venv/bin/python -m allergy_log.daily --past-days 30`（最大92日。それより前は `--since 2025-12-01`）

## Lambda への移行の考え方

- `record_symptom()` は接続を引数で受け取るので、CLI・Lambda・MCP サーバーのどこからでも同じ処理を呼べる
- 設定は環境変数だけから読む。Lambda では `DATABASE_URL`・`LOCATION_LAT`・`LOCATION_LON` を設定する（パスワードは Secrets Manager か SSM に置く）
- DB は Mac の Docker から RDS / Aurora Serverless などへ移す。スキーマは `db/init/*.sql` をそのまま流せる
- Lambda から DB に繋ぐ数が増えるなら RDS Proxy を挟む
- 気象の取得（`weather.py`）だけを、別の Lambda で毎時動かす形にも切り出せる（症状がない日との比較用）

## GitHub に上げる前の確認

- `.env`（パスワード・地点の座標）は `.gitignore` 済み。ひな形は `env.example`
- データは Docker のボリュームにあり、リポジトリには入らない

## 構成の選択肢（未決定）

| 案 | 流れ | 良い点 | 気になる点 |
|---|---|---|---|
| Claude Code 経由 | Duet に話す → Mac 上の Claude Code が Open-Meteo を取得して `psql` で INSERT | 追加のサーバーが要らない。すぐ試せる | 毎回 Claude Code のセッションが要る。手順がプロンプト頼み |
| MCP サーバー | Mac 上に小さな MCP サーバー（ツール「症状を記録する」）を置き、Duet から呼ぶ | 記録の手順がコードで固定され、毎回同じ形で入る | サーバーの常駐と、Duet から Mac へ届く経路の用意が要る |
