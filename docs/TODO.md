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

## 要相談（まだ手を付けていない）

- [ ] **自動起動（launchd）**：日ごとの天気の取得（`daily.py` を1日1回）・ダッシュボード・Ollama を、Mac の起動時やログイン時に自動で上げるか。プロジェクトの外（`~/Library/LaunchAgents`）に置くことになる
- [ ] **今日の雨（1日）・最高気温は予報の値**：その日のうちに取ると予報で、あとの取得で確定値に上書きされる。取得する時刻（例：翌朝にもう一度取る）を決めるか、画面で今日の分に「予報」と書くか
- [ ] **Lambda への移行の時期と形**：`lambda_handler.py` は Function URL の形（`body` の JSON を読む・`statusCode` と `body` で返す）になっておらず、`items` が空でも通ってしまう。移すときに直す
- [ ] **GitHub に上げる時期**：上げる前に、`.env`・座標・データが入っていないかを確かめる
