# 画面の AI が使う内部の道具（スキル）一覧

`/app` の「AI に聞く」で、Amazon Bedrock の Claude が使う道具の一覧。実装は `src/allergy_log/agent.py`。
`summarize_trends` と `compare_conditions` は、claude.ai の Claude にも MCP の道具として出している（下の「MCP でも使う道具」）。
例の値は、どれも架空の記録で実際に動かした結果（`…` は省略）。

Swagger UI で見て試すとき（手元だけ・架空の記録）：`PYTHONPATH=src .venv/bin/python evals/tools_ui.py` → <http://127.0.0.1:8765/docs>

## API との違い

道具は、API ではない。サーバーの中の Python の関数で、URL を持たない。形（名前と JSON を渡すと、JSON が返る）が API に似ている。

| 種類 | 呼ぶ人 | 呼び方 | 例 |
|---|---|---|---|
| 画面の API | ブラウザ | HTTP（URL がある） | `GET /app/api/summary`、`POST /app/api/analysis` |
| **内部の道具（この一覧）** | 画面の AI（Bedrock の Claude） | AI が「この道具を、この引数で」と返し、サーバーが関数を実行する。URL はない | `summarize_trends` |
| MCP の道具 | claude.ai の Claude | HTTP の `/mcp` を通す | `record_symptom`、`get_records`、`summarize_trends` |

つながり：ブラウザが `POST /app/api/analysis` に質問を送る → サーバーが AI に質問と道具の一覧を渡す → AI が選んだ道具をサーバーが実行し、JSON を AI に返す → AI が答えの文章を書く。

## 一覧

| 道具 | できること | リクエスト（引数） | レスポンス（主な中身） |
|---|---|---|---|
| `summarize_trends` | 期間の傾向を、目・鼻・全体でまとめる<br>「この期間の傾向をまとめて」 | なし（画面で選んだ期間の全部を使う） | 目・鼻・全体ごとの平均と日数、前半と後半、重くなりやすかった条件（差の大きい順） |
| `read_records` | 日ごとの症状と天気を読む<br>「最近1週間はどんな感じだった？」 | `from_day`・`to_day`（どちらも省ける） | 日ごとの症状の段階・天気・雨・花粉 |
| `compare_conditions` | 条件に合う日と合わない日を比べる<br>「湿度が高くて風も強い日は、鼻がつらい？」 | `symptom`・`conditions`（1〜4個。両方とも必須） | 合う日・合わない日それぞれの日数と平均 |
| `weather_before_records` | 記録の前24時間の雨と湿度を見る<br>「雨がやんで何時間後がつらい？」 | なし（画面で選んだ期間の全部を使う） | 雨がやんでからの時間ごとの平均、記録ごとの雨と湿度 |

全部に共通すること：

- 読み取りだけ。本人の、画面で選んだ期間の記録だけを見る（だれの記録かは、サーバーがログインから決める）
- メモ・薬・場所・記録の id は返さない
- 平均（`average`）は 0＝なし・1＝少しある・2＝つらい
- 引数を間違えると、データの代わりに直し方の文を返し、AI が呼び直す（例：「from_day は YYYY-MM-DD の形で渡してください」）

## MCP でも使う道具

画面で聞いても claude.ai で聞いても同じ数字になるように、計算は `agent.py` の1か所だけに置き、`mcp_server.py` はそれを呼ぶ。MCP から Bedrock は呼ばない（答えの文章は claude.ai の Claude が書く）。

| 画面の AI の道具 | MCP の道具 | 違い |
|---|---|---|
| `summarize_trends`・`compare_conditions` | 同じ名前 | 期間を引数で選ぶ：`days`（7〜365、既定30）か `this_month`（今月1日から）。結果に、見た期間・症状名・花粉の種類・花粉の出典も入る |
| `weather_before_records` | `get_weather_before` | 雨がやんでからの時間ごとの平均は同じ計算。MCP は1時間ごとの値と場所も返す。期間は `days`（7〜90、既定14） |
| `read_records` | `get_records` | 別の作り（最近の記録のメモ・場所・id も返す） |

## リクエストとレスポンスの例

### summarize_trends

リクエスト

```json
{}
```

レスポンス

```json
{
  "days_with_records": 60,
  "目": {
    "symptoms": ["目"],
    "days": 60, "average": 0.93,
    "levels": { "なし": 32, "少しある": 0, "つらい": 28 },
    "first_half": { "days": 30, "average": 1.27, … },
    "second_half": { "from": "2026-10-31", "days": 30, "average": 0.6, … },
    "related": [
      {
        "worse_when": "スギの花粉が多い日（指数3以上）",
        "worse": { "days": 28, "average": 2.0, … },
        "compared_with": "スギの花粉が少ない日（指数3未満）",
        "others": { "days": 32, "average": 0.0, … },
        "difference": 2.0
      }, …
    ],
    "no_clear_difference": ["気温が15.7℃以上の日", …],
    "too_few_days": []
  },
  "鼻": { … },
  "全体": { … },
  "each_symptom": { … }, …
}
```

### read_records

リクエスト

```json
{ "from_day": "2026-10-05", "to_day": "2026-10-05" }
```

レスポンス

```json
{
  "days_with_records": 1,
  "days": [
    {
      "day": "2026-10-05",
      "levels": { "鼻": "つらい", "目": "つらい", "頭痛": "なし", "のど": "少しある" },
      "temp_c": 13.8, "humidity": 83.0, "wind_ms": 11.1, "wind_from_deg": 357.0,
      "pm2_5": 28.0, "dust": 3.3, "rain_mm": 2.4, "weather": "くもり",
      "pollen": { "樹木": 5, "スギ": 5 }
    }
  ]
}
```

### compare_conditions

リクエスト（湿度75%以上で、風速7m/s以上の日）

```json
{
  "symptom": "鼻",
  "conditions": [
    { "field": "humidity", "min": 75 },
    { "field": "wind_ms", "min": 7 }
  ]
}
```

| 条件の項目 | 意味 |
|---|---|
| `field`（必須） | `temp_c`・`humidity`・`wind_ms`・`wind_from_deg`・`pm2_5`・`dust`・`rain_mm`・`pollen` のどれか |
| `min`・`max` | この値以上・以下。少なくとも片方が要る |
| `pollen_name` | 花粉の種類（例：スギ）。省くと、いちばん高い種類 |
| `days_before` | 何日前の値で見るか（0〜3。省くと当日） |

レスポンス

```json
{
  "symptom": "鼻",
  "matched": { "days": 14, "average": 2.0, "levels": { "なし": 0, "少しある": 0, "つらい": 14 } },
  "others": { "days": 46, "average": 0.0, "levels": { "なし": 46, "少しある": 0, "つらい": 0 } },
  "days_without_weather": 0,
  "matched_days": ["2026-10-11", "2026-10-12", …]
}
```

### weather_before_records

リクエスト

```json
{}
```

レスポンス

```json
{
  "averages_by_hours_since_rain": {
    "頭痛": {
      "雨がやんで6時間未満": { "records": 27, "average": 2.0, … },
      "6〜12時間": { "records": 13, "average": 0.0, … },
      "12時間以上": { "records": 13, "average": 0.0, … },
      "24時間以内に雨なし": { "records": 7, "average": 0.0, … }
    }, …
  },
  "records_total": 60,
  "records": [
    {
      "recorded_at": "2026-10-01T09:00+09:00",
      "levels": { "鼻": "つらい", "目": "なし", "頭痛": "つらい", "のど": "少しある" },
      "rain_total_mm": 4.0, "hours_since_rain": 2.0,
      "humidity_average": 60, "humidity_latest": 60
    }, …
  ], …
}
```
