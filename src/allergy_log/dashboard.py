"""症状と天気を見るための、ローカル専用の小さなダッシュボード。

使い方:
    PYTHONPATH=src .venv/bin/python -m allergy_log.dashboard      # http://127.0.0.1:8765
127.0.0.1 だけで待ち受ける（LAN からは見えない）。標準ライブラリの http.server と psycopg だけで動く。
"""
from __future__ import annotations

import json
import os
import urllib.error
from datetime import date, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.rows import dict_row

from .config import TZ, get_config, load_dotenv, parse_jst, today_jst
from .parse import ModelNotFound, parse_text
from .record import check_recorded_at, record_symptom, validate
from .repository import connect

load_dotenv()  # DASHBOARD_PORT を .env でも変えられるように、読む前に読み込む

HOST = "127.0.0.1"
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))
HTML = Path(__file__).with_name("dashboard.html")
# DNS リバインディング対策：この名前で来たリクエストだけに答える
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
# 書き込み（POST）は、この画面から来たものだけ受ける（ほかのサイトから勝手に記録されないように）
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}

# 画面（今日のカードと毎日の表）で使う列だけを返す
DAILY_SQL = """
WITH days AS (
    SELECT generate_series(%(start)s::date, %(today)s::date, interval '1 day')::date AS day
),
items AS (  -- 日ごと・症状ごとの、いちばん重い段階
    SELECT day, jsonb_object_agg(symptom, lv) AS levels
    FROM (SELECT (l.recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day, i.symptom, max(i.level) AS lv
          FROM symptom_items i JOIN symptom_logs l ON l.id = i.symptom_log_id
          GROUP BY 1, 2) x
    GROUP BY day
)
SELECT d.day, it.levels, w.precipitation_sum,
       w.at7_weather_code, w.at7_weather_text, w.at7_temperature, w.at7_humidity, w.at7_wind_speed,
       w.at7_wind_direction, beaufort(w.at7_wind_speed) AS at7_beaufort, w.at7_pm2_5,
       -- その日のうちに取った値は予報（あとの取得で確定値に上書きされる）。接続のタイムゾーンは日本時間
       w.fetched_at < (d.day + 1)::timestamptz AS day_is_forecast,              -- 雨（1日）
       w.fetched_at < (d.day + time '07:00')::timestamptz AS at7_is_forecast   -- 朝7時の値
FROM days d
LEFT JOIN items it ON it.day = d.day
LEFT JOIN daily_weather w ON w.date = d.day
ORDER BY d.day
"""

# day は日本時間の日付（画面で「今日の記録か」を見分けるのに使う）
RECENT_SQL = """
SELECT id, recorded_at, (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day, levels, max_level, medication_status, note,
       weather_text, temperature, humidity, wind_speed, wind_dir_16, pm2_5
FROM symptom_with_weather
ORDER BY recorded_at DESC
LIMIT 4
"""


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    raise TypeError(type(o))


def summary(conn, period: str) -> dict:
    """period: "month"（今月1日から）か、日数（"14"・"30"・"90"）。"""
    today = today_jst()
    if period == "month":
        start = today.replace(day=1)
    else:
        start = date.fromordinal(today.toordinal() - (max(7, min(365, int(period))) - 1))
    days = (today - start).days + 1
    with conn.cursor(row_factory=dict_row) as cur:
        daily = cur.execute(DAILY_SQL, {"start": start, "today": today}).fetchall()
        recent = cur.execute(RECENT_SQL).fetchall()
        names = [r["symptom"] for r in cur.execute(
            "SELECT symptom FROM symptom_items GROUP BY 1 ORDER BY count(*) DESC, 1").fetchall()]
    return {"days": days, "daily": daily, "recent": recent, "symptoms": names}


class Handler(BaseHTTPRequestHandler):
    database_url = ""
    latitude = 0.0
    longitude = 0.0

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            self._send(403, b"forbidden", "text/plain")
            return
        url = urlparse(self.path)
        if url.path == "/":
            self._send(200, HTML.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/summary":
            period = parse_qs(url.query).get("period", ["month"])[0]
            if period != "month" and not period.isdigit():
                period = "month"
            try:
                with connect(self.database_url, connect_timeout=5) as conn:
                    data = summary(conn, period)
            except psycopg.Error as e:
                msg = {"error": "DB に繋がりません（docker compose up -d を確かめる）", "detail": type(e).__name__}
                self._send(500, json.dumps(msg, ensure_ascii=False).encode(), "application/json; charset=utf-8")
                return
            body = json.dumps(data, ensure_ascii=False, default=_json_default).encode()
            self._send(200, body, "application/json; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False, default=_json_default).encode(),
                   "application/json; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        # Host・Origin・Content-Type をすべて確かめる（DNS リバインディングと CSRF の対策）
        if (self.headers.get("Host") not in ALLOWED_HOSTS
                or self.headers.get("Origin") not in ALLOWED_ORIGINS
                or not (self.headers.get("Content-Type") or "").startswith("application/json")):
            self._send(403, b"forbidden", "text/plain")
            return
        try:
            # 負の値だと rfile.read(-1) が終わりまで待ち続けるので、0 以上にそろえる
            length = max(0, min(int(self.headers.get("Content-Length") or 0), 10_000))
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"error": "JSON が読めません"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "JSON のオブジェクトで送ってください"})
        path = urlparse(self.path).path
        try:
            with connect(self.database_url, connect_timeout=5) as conn:
                if path == "/api/parse":
                    text = str(body.get("text", "")).strip()[:500]
                    if not text:
                        return self._json(400, {"error": "文が空です"})
                    known = [r[0] for r in conn.execute(
                        "SELECT symptom FROM symptom_items GROUP BY 1 ORDER BY count(*) DESC").fetchall()]
                    try:
                        parsed = parse_text(text, known)
                    except ModelNotFound as e:
                        return self._json(503, {"error": f"ローカル LLM のモデル {e} がありません。ollama pull {e} を実行する"})
                    except urllib.error.HTTPError as e:  # OSError の仲間なので、繋がらないときより先に分ける
                        return self._json(502, {"error": f"ローカル LLM（Ollama）がエラーを返しました（HTTP {e.code}）"})
                    except OSError:
                        return self._json(503, {"error": "ローカル LLM（Ollama）に繋がりません（または時間切れ）。ollama serve を確かめる"})
                    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                        return self._json(502, {"error": "読み取りに失敗しました。言い方を変えて、もう一度試してください"})
                    recorded = datetime.now(TZ) - timedelta(minutes=parsed.pop("minutes_ago"))
                    return self._json(200, {**parsed, "recorded_at": recorded.replace(second=0, microsecond=0)})
                if path == "/api/record":
                    raw_items = body.get("items") or {}
                    if not isinstance(raw_items, dict):
                        return self._json(400, {"error": "items は {症状: 段階} の形で送ってください"})
                    items = {str(k).strip()[:30]: v for k, v in raw_items.items() if str(k).strip()}
                    med = body.get("medication_status", "unknown")
                    try:
                        validate(items, med)
                        if not items:
                            raise ValueError("症状が1つもありません")
                        recorded_at = parse_jst(str(body["recorded_at"])) if body.get("recorded_at") else None
                        check_recorded_at(recorded_at)
                    except (ValueError, TypeError) as e:
                        return self._json(400, {"error": str(e)})
                    note = (str(body.get("note")).strip()[:200] or None) if body.get("note") else None
                    result = record_symptom(conn, items=items, medication_status=med, note=note,
                                            recorded_at=recorded_at, latitude=self.latitude, longitude=self.longitude)
                    return self._json(200, result)
        except psycopg.Error as e:
            return self._json(500, {"error": "DB に繋がりません（docker compose up -d を確かめる）", "detail": type(e).__name__})
        self._send(404, b"not found", "text/plain")

    def log_message(self, fmt, *args) -> None:  # アクセスログは出さない
        pass


def main() -> None:
    cfg = get_config()
    Handler.database_url = cfg.database_url
    Handler.latitude, Handler.longitude = cfg.latitude, cfg.longitude
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"dashboard: http://{HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
