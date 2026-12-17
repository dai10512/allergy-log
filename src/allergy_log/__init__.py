"""アレルギー・花粉の症状記録。

- config:     環境変数から設定を読む（ローカルは .env、Lambda なら環境変数や Secrets Manager）
- weather:    Open-Meteo から現在の気象と PM2.5 を取る（DB に依存しない）
- repository: Postgres への書き込み（API に依存しない）
- record:     上の2つをつなぐ「症状を記録する」処理。CLI・Lambda・MCP サーバーから同じ関数を呼ぶ
"""
