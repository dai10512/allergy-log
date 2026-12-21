"""症状と天気を見るための、ローカル専用の小さなダッシュボード。

使い方:
    PYTHONPATH=src .venv/bin/python -m allergy_log.dashboard      # http://127.0.0.1:8765
127.0.0.1 だけで待ち受ける（LAN からは見えない）。標準ライブラリの http.server と psycopg だけで動く。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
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
from . import repository
from .area import AreaError
from .record import check_recorded_at, record_place, record_symptom, validate
from .repository import connect, known_symptoms, resolve_user_id

load_dotenv()  # DASHBOARD_PORT を .env でも変えられるように、読む前に読み込む

HOST = "127.0.0.1"
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))
HTML = Path(__file__).with_name("dashboard.html")
# DNS リバインディング対策：この名前で来たリクエストだけに答える
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
# 書き込み（POST）は、この画面から来たものだけ受ける（ほかのサイトから勝手に記録されないように）
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}
MAX_BODY = 10_000  # POST の本文の上限（バイト）。超えたら 413
# ローカル LLM の読み取りは重いので、同時に1つだけ（連打や別タブで Mac が固まらないように）
LLM_SLOT = threading.Semaphore(1)

# すべての応答に付ける安全のためのヘッダー
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",              # ほかのサイトの枠（iframe）に入れさせない
    "X-Content-Type-Options": "nosniff",    # Content-Type を勝手に読み替えさせない
    "Referrer-Policy": "no-referrer",
}
# 画面以外（JSON・エラー）の応答の CSP：何も読み込ませない
BASE_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def _sha256(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def page() -> tuple[bytes, str]:
    """dashboard.html と、その CSP を返す。

    HTML の中の <script> と <style>（1つずつ）のハッシュだけを許すので、それ以外のスクリプトや style="" は動かない。
    毎回 HTML から計算するので、HTML を直してもずれない。
    """
    from .signup import FAVICON  # Web 版と同じロゴをタブのアイコンにする（starlette を読むので、使うときだけ）
    text = HTML.read_text(encoding="utf-8").replace("{FAVICON}", FAVICON)
    body = text.encode("utf-8")
    hashes = {}
    for tag in ("script", "style"):
        found = re.findall(rf"<{tag}>(.*?)</{tag}>", text, re.S)
        if len(found) != 1 or re.search(rf"<{tag}[\s>]", text.replace(f"<{tag}>", "", 1)):
            raise RuntimeError(f"dashboard.html の <{tag}> は1つだけにする（CSP のハッシュが合わなくなるため）")
        hashes[tag] = _sha256(found[0])
    csp = ("default-src 'none'; "
           f"script-src {hashes['script']}; style-src {hashes['style']}; "
           "connect-src 'self'; img-src 'self' data:; "
           "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
    return body, csp

# 画面（今日のカードと毎日の表）で使う列だけを返す。症状は %(user_id)s の人の分だけ、天気はその人の住まい（users.area_id）の分
DAILY_SQL = """
WITH days AS (
    SELECT generate_series(%(start)s::date, %(today)s::date, interval '1 day')::date AS day
),
items AS (  -- 日ごと・症状ごとの、いちばん重い段階
    SELECT day, jsonb_object_agg(symptom, lv) AS levels
    FROM (SELECT (l.recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day, i.symptom, max(i.level) AS lv  -- max は NULL（値なし）を除く。全部 NULL なら NULL
          FROM symptom_items i JOIN symptom_logs l ON l.id = i.symptom_log_id
          WHERE l.user_id = %(user_id)s
          GROUP BY 1, 2) x
    GROUP BY day
)
SELECT d.day, it.levels, w.precipitation_sum,
       w.at7_weather_code, w.at7_weather_text, w.at7_temperature, w.at7_humidity, w.at7_wind_speed,
       w.at7_wind_direction, beaufort(w.at7_wind_speed) AS at7_beaufort, w.at7_pm2_5, w.at7_dust,
       -- その日のうちに取った値は予報（あとの取得で確定値に上書きされる）。接続のタイムゾーンは日本時間
       w.fetched_at < (d.day + 1)::timestamptz AS day_is_forecast,              -- 雨（1日）
       w.fetched_at < (d.day + time '07:00')::timestamptz AS at7_is_forecast   -- 朝7時の値
FROM days d
LEFT JOIN items it ON it.day = d.day
LEFT JOIN daily_weather w ON w.date = d.day
    AND w.area_id = (SELECT area_id FROM users WHERE id = %(user_id)s)
ORDER BY d.day
"""

# day は日本時間の日付（画面で「今日の記録か」を見分けるのに使う）
RECENT_SQL = """
SELECT id, recorded_at, (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day, levels, max_level, medication_status, note,
       place, area_id, weather_text, temperature, humidity, wind_speed, wind_dir_16, pm2_5, dust
FROM symptom_with_weather
WHERE user_id = %(user_id)s
ORDER BY recorded_at DESC
LIMIT 4
"""


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    raise TypeError(type(o))


def summary(conn, user_id: int, period: str) -> dict:
    """user_id の人の症状と、その人の住まいの天気を返す。period: "month"（今月1日から）か、日数（"14"・"30"・"90"）。"""
    today = today_jst()
    if period == "month":
        start = today.replace(day=1)
    else:
        start = date.fromordinal(today.toordinal() - (max(7, min(365, int(period))) - 1))
    days = (today - start).days + 1
    with conn.cursor(row_factory=dict_row) as cur:
        daily = cur.execute(DAILY_SQL, {"start": start, "today": today, "user_id": user_id}).fetchall()
        recent = cur.execute(RECENT_SQL, {"user_id": user_id}).fetchall()
    daily = [repository.localize_row(r) for r in daily]  # 段階を言葉に（DB は enum）
    recent = [repository.localize_row(r) for r in recent]
    names = known_symptoms(conn, user_id)
    return {"days": days, "daily": daily, "recent": recent, "symptoms": names}


class Handler(BaseHTTPRequestHandler):
    database_url = ""
    latitude: float | None = None  # 既定の地点（.env）。記録の地点は record.record_place で決める
    longitude: float | None = None
    user_id: int | None = None  # .env の ALLERGY_LOG_USER_ID。None なら users の1人だけの人（resolve_user_id）
    timeout = 15  # 送ってこない・遅い接続で、スレッドが居座り続けないように（秒）
    # Server ヘッダーに Python の版を出さない
    server_version = "allergy-log"
    sys_version = ""

    def version_string(self) -> str:
        return self.server_version

    def end_headers(self) -> None:
        # send_error（501 など）の応答にも付くように、ここで足す
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Security-Policy", self.__dict__.pop("_csp", BASE_CSP))
        super().end_headers()

    def _send(self, status: int, body: bytes, ctype: str, csp: str = BASE_CSP) -> None:
        self._csp = csp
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
            body, csp = page()
            self._send(200, body, "text/html; charset=utf-8", csp)
        elif url.path == "/api/summary":
            period = parse_qs(url.query).get("period", ["month"])[0]
            if period != "month" and not period.isdigit():
                period = "month"
            try:
                with connect(self.database_url, connect_timeout=5) as conn:
                    data = summary(conn, resolve_user_id(conn, self.user_id), period)
            except LookupError as e:  # 人が決まらない（.env の ALLERGY_LOG_USER_ID を確かめる）
                self._send(500, json.dumps({"error": str(e)}, ensure_ascii=False).encode(),
                           "application/json; charset=utf-8")
                return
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
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "Content-Length が読めません"})
        if length > MAX_BODY:  # 途中で切って読むと別の中身になるので、まるごと断る
            self.close_connection = True  # 読まなかった本文が次のリクエストに混ざらないように
            return self._json(413, {"error": f"送る内容が大きすぎます（{MAX_BODY // 1000}KB まで）"})
        try:
            # 負の値だと rfile.read(-1) が終わりまで待ち続けるので、0 以上にそろえる
            body = json.loads(self.rfile.read(max(0, length)) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"error": "JSON が読めません"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "JSON のオブジェクトで送ってください"})
        path = urlparse(self.path).path
        try:
            with connect(self.database_url, connect_timeout=5) as conn:
                user_id = resolve_user_id(conn, self.user_id)  # 画面は、この人として読み書きする（段階6でログインに替える）
                if path == "/api/parse":
                    text = str(body.get("text", "")).strip()[:500]
                    if not text:
                        return self._json(400, {"error": "文が空です"})
                    known = known_symptoms(conn, user_id)
                    if not LLM_SLOT.acquire(blocking=False):
                        return self._json(429, {"error": "読み取り中です。終わってから、もう一度試してください"})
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
                    finally:
                        LLM_SLOT.release()
                    recorded = datetime.now(TZ) - timedelta(minutes=parsed.pop("minutes_ago"))
                    return self._json(200, {**parsed, "recorded_at": recorded.replace(second=0, microsecond=0)})
                if path == "/api/record":
                    raw_items = body.get("items") or {}
                    if not isinstance(raw_items, dict):
                        return self._json(400, {"error": "items は {症状: 段階} の形で送ってください"})
                    med = body.get("medication_status", "before")
                    try:
                        items = {str(k).strip()[:30]: repository.level_from_word(v)  # 言葉 → DB の値。数字は ValueError
                                 for k, v in raw_items.items() if str(k).strip()}
                        validate(items, med)
                        if not items:
                            raise ValueError("症状が1つもありません")
                        recorded_at = parse_jst(str(body["recorded_at"])) if body.get("recorded_at") else None
                        check_recorded_at(recorded_at)
                    except (ValueError, TypeError) as e:
                        return self._json(400, {"error": str(e)})
                    note = (str(body.get("note")).strip()[:200] or None) if body.get("note") else None
                    place = str(body.get("place") or "").strip()  # 答えた場所。空なら住まい
                    try:
                        area, loc = record_place(conn, user_id, self, place)
                    except AreaError as e:
                        if e.candidates:
                            msg = f"場所が1つに決まりません。候補から選んで入れ直す：{'、'.join(e.candidates)}"
                        else:
                            msg = "場所が見つかりません。市区町村の名前で入れる（例：那覇市）。空なら住まいで記録"
                        return self._json(400, {"error": msg})
                    except (OSError, LookupError, ValueError):  # 住所検索に繋がらない・応答が壊れている
                        conn.rollback()
                        return self._json(502, {"error": "場所の位置を取れませんでした。少し待つか、場所を空にして記録する"})
                    result = record_symptom(conn, user_id=user_id, items=items, medication_status=med, note=note,
                                            recorded_at=recorded_at, area_id=area.id if area else None,
                                            latitude=loc[0] if loc else None, longitude=loc[1] if loc else None)
                    result["place"] = area.name if area else None
                    return self._json(200, result)
        except LookupError as e:
            return self._json(500, {"error": str(e)})
        except psycopg.Error as e:
            return self._json(500, {"error": "DB に繋がりません（docker compose up -d を確かめる）", "detail": type(e).__name__})
        self._send(404, b"not found", "text/plain")

    def log_message(self, fmt, *args) -> None:  # アクセスログは出さない
        pass


def main() -> None:
    cfg = get_config()
    Handler.database_url = cfg.database_url
    Handler.latitude, Handler.longitude = cfg.latitude, cfg.longitude
    Handler.user_id = cfg.user_id
    page()  # <script>・<style> の数がおかしければ、起動の時点で止める
    from .db_init import warn_pending_in_background  # 流していない SQL があればログに警告（起動は止めない）
    warn_pending_in_background(cfg.database_url)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"dashboard: http://{HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
