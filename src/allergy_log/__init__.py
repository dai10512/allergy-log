"""アレルギー・花粉の症状記録。

- config:     環境変数から設定を読む（ローカルは .env、Lambda なら環境変数や Secrets Manager）
- weather:    Open-Meteo から気象と PM2.5 を取る（現在・過去の時刻・日ごと・1時間ごと。DB に依存しない）
- repository: Postgres への接続と書き込み（API に依存しない）
- record:     上の2つをつなぐ「症状を記録する」処理。CLI・Lambda・MCP サーバーから同じ関数を呼ぶ
- parse:      話しかけた文を、ローカル LLM（Ollama）で記録の形に読み取る
- daily:      日ごとと1時間ごとの天気を、住まいの地域ごとに daily_weather・hourly_weather に貯める（1日1回）
- area:       住まい・記録の場所（市区町村か、その中の地名まで）を名前から決め、座標を引く
- dashboard:  ローカル専用の画面（話しかけて記録・今日・毎日の天気と症状の表）
- mcp_server: 記録と一覧を MCP の道具として出す（claude.ai から使うための土台。今は stdio で試験だけ）
"""
