"""症状の記録と、天気・症状の一覧を、MCP の道具（tool）として出すサーバー。

claude.ai のカスタムコネクタから使うための土台（段階5でつなぐ）。今はローカルで試験する。
話しかけた文の読み取りは、呼び出す側の Claude が行う（ここではローカル LLM を使わない）。

使い方（試験）:
    PYTHONPATH=src .venv/bin/python -m allergy_log.mcp_server          # stdio（既定）
    PYTHONPATH=src .venv/bin/python -m allergy_log.mcp_server --http   # Streamable HTTP（http://127.0.0.1:8766/mcp）
--http の代わりに環境変数 MCP_TRANSPORT=http でもよい。ポートは .env の MCP_PORT（既定 8766）。
stdout は MCP のやり取りだけに使う（stdio のとき）。ログやエラーは stderr に出す（print しない）。

中身の処理は MCP に依存しない関数（do_record・known_symptoms・records など）にし、道具はそれを呼ぶだけにする。
読み書きは、いつも1人（user_id）の分だけ。.env の ALLERGY_LOG_USER_ID（または users の1人だけの人）。
HTTP では、.env の MCP_API_KEY を `Authorization: Bearer <鍵>` で送ってきた要求だけを通す（段階4。鍵の持ち主＝この人）。
"""
from __future__ import annotations

import hmac
import json
import math
import os
import sys
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

import psycopg
from pydantic import Field, StrictInt

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations

from . import repository
from .repository import known_symptoms
from .config import TZ, Config, get_config, parse_jst
from .dashboard import summary
from .record import MEDICATION_STATUSES, check_recorded_at, record_symptom, validate

MAX_NAME = 30    # 症状名の長さの上限（画面と同じ）
MAX_NOTE = 200   # メモの長さの上限（画面と同じ）
HTTP_HOST = "127.0.0.1"  # HTTP はこのアドレスだけで待ち受ける（LAN からは繋がらない）
HTTP_PATH = "/mcp"
DEFAULT_MCP_PORT = 8766  # ダッシュボード（8765）の隣
MIN_DAYS, MAX_DAYS = 7, 365  # get_records の日数（dashboard.summary と同じ範囲）
LEVEL_WORDS = ("なし", "ちょっと", "ひどい")
# 風向（度）→ 16方位。DB のビュー symptom_with_weather の wind_dir_16 と同じ並び
DIRS_16 = ("北", "北北東", "北東", "東北東", "東", "東南東", "南東", "南南東",
           "南", "南南西", "南西", "西南西", "西", "西北西", "北西", "北北西")


# ---- MCP に依存しない関数（テストしやすいように、ここに中身を置く） ----

def dir16(degrees: float | Decimal | None) -> str | None:
    """風向（度）を16方位にする。SQL の round と同じく、ちょうど半分は切り上げる。"""
    if degrees is None:
        return None
    return DIRS_16[math.floor(float(degrees) / 22.5 + 0.5) % 16]


def num(value: Any) -> Any:
    """Decimal を float に（JSON にそのまま入れられる形にする）。"""
    return float(value) if isinstance(value, Decimal) else value


def clean_items(items: Any) -> dict[str, int]:
    """{症状: 段階} を確かめて、名前の前後の空白を除く。空・形の崩れ・段階の範囲外は ValueError。"""
    if not isinstance(items, dict):
        raise ValueError("items は {症状: 段階(0〜2)} の形で渡す")
    cleaned: dict[str, int] = {}
    for name, level in items.items():
        key = str(name).strip()
        if not key:
            raise ValueError("症状名が空です")
        if len(key) > MAX_NAME:
            raise ValueError(f"症状名は {MAX_NAME} 文字まで: {key[:MAX_NAME]}…")
        cleaned[key] = level
    if not cleaned:
        raise ValueError("症状が1つもありません（症状がない日は「なし」= 0 で記録する）")
    validate(cleaned, "unknown")
    return cleaned


def clean_note(note: str | None) -> str | None:
    if note is None:
        return None
    note = str(note).strip()
    if len(note) > MAX_NOTE:
        raise ValueError(f"メモは {MAX_NOTE} 文字まで")
    return note or None


def parse_recorded_at(text: str | None, now: datetime | None = None) -> datetime | None:
    """ISO 8601 の時刻を読む（時差がなければ日本時間）。空なら None（= 今）。未来・1年より前は ValueError。"""
    if text is None or not str(text).strip():
        return None
    try:
        dt = parse_jst(str(text).strip())
    except ValueError:
        raise ValueError(f"時刻は ISO 8601 で渡す（例: 2026-12-17T08:30）: {text}") from None
    check_recorded_at(dt, now)
    return dt


def do_record(conn, cfg: Config, *, user_id: int, items: Any, medication_status: str = "unknown",
              note: str | None = None, recorded_at: str | None = None) -> dict[str, Any]:
    """入力を確かめて、user_id の人の分として1件記録し、保存した内容と天気の要約を返す。"""
    cleaned = clean_items(items)
    if medication_status not in MEDICATION_STATUSES:
        raise ValueError(f"medication_status は {'/'.join(MEDICATION_STATUSES)}: {medication_status}")
    at = parse_recorded_at(recorded_at)
    result = record_symptom(conn, user_id=user_id, items=cleaned, medication_status=medication_status,
                            note=clean_note(note), recorded_at=at,
                            latitude=cfg.latitude, longitude=cfg.longitude)
    log_id = result["symptom_log_id"]
    saved_at = conn.execute("SELECT recorded_at FROM symptom_logs WHERE id = %s AND user_id = %s",
                            (log_id, user_id)).fetchone()[0]
    out: dict[str, Any] = {
        "id": log_id,
        "recorded_at": saved_at.astimezone(TZ).isoformat(timespec="minutes"),
        "levels": {k: f"{v}（{LEVEL_WORDS[v]}）" for k, v in cleaned.items()},
        "medication_status": medication_status,
        "note": clean_note(note),
    }
    w = result.get("weather")
    if w:
        out["weather"] = {
            "observed_at": w["observed_at"].isoformat() if isinstance(w["observed_at"], datetime)
            else w["observed_at"],
            "weather": w["weather_text"], "temperature_c": num(w["temperature"]),
            "humidity_pct": num(w["humidity"]), "wind_speed_ms": num(w["wind_speed"]),
            "wind_dir": dir16(w["wind_direction"]), "pm2_5": num(w["pm2_5"]),
        }
    else:
        out["weather_error"] = result.get("weather_error")
    return out


def compact_day(row: dict[str, Any]) -> dict[str, Any]:
    """dashboard.summary の日ごとの行を、短い JSON にする。値がない項目は入れない。"""
    day = row["day"]
    out: dict[str, Any] = {"date": day.isoformat() if isinstance(day, date) else day}
    at7 = {
        "weather": row.get("at7_weather_text"),
        "temperature_c": num(row.get("at7_temperature")),
        "humidity_pct": num(row.get("at7_humidity")),
        "wind_speed_ms": num(row.get("at7_wind_speed")),
        "wind_dir": dir16(row.get("at7_wind_direction")),
        "beaufort": row.get("at7_beaufort"),
        "pm2_5": num(row.get("at7_pm2_5")),
    }
    at7 = {k: v for k, v in at7.items() if v is not None}
    if at7:
        out["at7"] = at7
    if row.get("precipitation_sum") is not None:
        out["rain_day_mm"] = num(row["precipitation_sum"])
    forecast = [k for k, flag in (("at7", row.get("at7_is_forecast")), ("rain_day", row.get("day_is_forecast")))
                if flag]
    if forecast:
        out["forecast"] = forecast  # 予報の値（あとで確定値に置き換わる）
    if row.get("levels"):
        out["levels"] = row["levels"]
    return out


def compact_record(row: dict[str, Any]) -> dict[str, Any]:
    """dashboard.summary の最近の記録を、短い JSON にする。"""
    rec = {
        "id": row["id"],
        "recorded_at": row["recorded_at"].astimezone(TZ).isoformat(timespec="minutes")
        if isinstance(row["recorded_at"], datetime) else row["recorded_at"],
        "levels": row.get("levels"),
        "medication_status": row.get("medication_status"),
        "note": row.get("note"),
        "weather": row.get("weather_text"),
        "temperature_c": num(row.get("temperature")),
        "humidity_pct": num(row.get("humidity")),
        "wind_speed_ms": num(row.get("wind_speed")),
        "wind_dir": row.get("wind_dir_16"),
        "pm2_5": num(row.get("pm2_5")),
    }
    return {k: v for k, v in rec.items() if v is not None}


def clamp_days(days: int) -> int:
    return max(MIN_DAYS, min(MAX_DAYS, int(days)))


def records(conn, user_id: int, days: int = 14) -> dict[str, Any]:
    """直近 days 日（7〜365）の、日ごとの天気と、user_id の人の症状・最近の記録を返す。"""
    days = clamp_days(days)
    s = summary(conn, user_id, str(days))
    daily = [compact_day(r) for r in s["daily"]]
    return {
        "from": daily[0]["date"] if daily else None,
        "to": daily[-1]["date"] if daily else None,
        "legend": ("levels は症状ごとのその日いちばん重い段階（0=なし 1=ちょっと 2=ひどい）。記録のない日は levels なし。"
                   "at7 は朝7時の天気（風向は吹いてくる方角・beaufort は風力 0〜12）、rain_day_mm は1日の雨量。"
                   "forecast に入っている項目は予報の値"),
        "daily": daily,
        "recent": [compact_record(r) for r in s["recent"]],
        "symptoms": s["symptoms"],
    }


# ---- MCP の道具（上の関数を呼ぶだけ） ----

_config: Config | None = None


def _cfg() -> Config:
    global _config
    if _config is None:
        _config = get_config()
    return _config


def _connect():
    return repository.connect(_cfg().database_url, connect_timeout=5)


def _user_id(conn) -> int:
    """道具を呼んだ人（users.id）。.env の ALLERGY_LOG_USER_ID（なければ users の1人だけの人）。

    HTTP では、鍵（MCP_API_KEY）を確かめた要求だけがここに来る（ApiKeyMiddleware）。鍵は1本で、持ち主はこの人。
    複数の人で使うようになったら、OAuth に替えて、ログインした人（IdP の subject を users に結び付けたもの）を返す。
    """
    try:
        return repository.resolve_user_id(conn, _cfg().user_id)
    except LookupError as e:
        raise ToolError(str(e)) from None


def _db_error(e: psycopg.Error) -> ToolError:
    # 接続先や SQL を外に出さないよう、種類の名前だけを返す
    return ToolError(f"DB に繋がりません（{type(e).__name__}）。記録用の DB が動いているか確かめる")


mcp = MCPServer(
    name="allergy-log",
    instructions=("アレルギー・花粉の症状を記録し、その時点の天気（気温・湿度・風・PM2.5）と並べて見るための道具。"
                  "ユーザーが症状を話したら record_symptom で記録する。症状名は list_symptoms の既存の名前にそろえる。"
                  "原因の当たりをつけるときは get_records で日ごとの天気と症状を読む。"),
)

RECORD_DESCRIPTION = """\
ユーザーのアレルギー・花粉の症状を1件記録し、その時刻の天気（気温・湿度・風・PM2.5）も自動で保存する。

- ユーザーの話（例：「目がすごくかゆい、鼻はちょっと詰まってる、薬はまだ」）から、症状ごとの段階を読み取って items に入れる
- 段階：0=なし（その症状が出ていない）、1=ちょっと（軽い・少し）、2=ひどい（すごく・強い）
- 症状名は、先に list_symptoms で既存の名前を見て、意味が同じならその名前を使う（例：「目がかゆい」→ 既存の「目のかゆみ」）。新しい症状だけ新しい名前にする
- medication_status：薬を飲む前（「薬はまだ」「これから飲む」）= before、飲んだ後 = after、飲んでいない・飲まない = none、話に出てこない = unknown
- recorded_at：「30分前」「今朝8時ごろ」など過去の話なら、その時刻を ISO 8601（例：2026-12-17T08:00、時差なしは日本時間）で渡す。今なら省略する。未来や1年より前は記録できない
- 症状や段階があいまいなときだけ、記録する前にユーザーに確かめる。はっきりしていれば確かめずに記録してよい
- 戻り値：保存した id・時刻・段階と、天気の要約（取れなかったときは weather_error。症状は保存済み）"""


# 関数名は record.record_symptom とぶつからないように変え、道具の名前は name で record_symptom にする
@mcp.tool(
    name="record_symptom",
    title="症状を記録する",
    description=RECORD_DESCRIPTION,
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                openWorldHint=True),
)
def record_symptom_tool(
    items: Annotated[dict[str, StrictInt], Field(
        description="症状ごとの段階。例: {\"目のかゆみ\": 2, \"鼻づまり\": 1}。0=なし 1=ちょっと 2=ひどい")],
    medication_status: Annotated[Literal["before", "after", "none", "unknown"], Field(
        description="薬を飲む前(before)・飲んだ後(after)・飲んでいない(none)・不明(unknown)")] = "unknown",
    note: Annotated[str | None, Field(description="メモ（任意・200文字まで）。症状の補足や、いた場所など")] = None,
    recorded_at: Annotated[str | None, Field(
        description="症状が出た時刻（ISO 8601。時差なしは日本時間）。省略すると今")] = None,
) -> dict[str, Any]:
    try:
        with _connect() as conn:
            return do_record(conn, _cfg(), user_id=_user_id(conn), items=items, medication_status=medication_status,
                             note=note, recorded_at=recorded_at)
    except ValueError as e:
        raise ToolError(str(e)) from None
    except psycopg.Error as e:
        raise _db_error(e) from None


@mcp.tool(
    title="記録した症状名の一覧",
    description=("これまでに記録した症状名を、よく使う順に返す。record_symptom の前に呼び、"
                 "同じ症状を同じ名前で記録する（表記ゆれで別の症状にしない）ために使う。"),
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
)
def list_symptoms() -> dict[str, Any]:
    try:
        with _connect() as conn:
            return {"symptoms": known_symptoms(conn, _user_id(conn))}
    except psycopg.Error as e:
        raise _db_error(e) from None


@mcp.tool(
    title="天気と症状の記録を見る",
    description=("直近 days 日（7〜365、既定14）の、日ごとの天気（朝7時の天気・気温・湿度・風速・16方位の風向・風力・PM2.5、"
                 "1日の雨量）と、症状ごとのその日いちばん重い段階（0=なし 1=ちょっと 2=ひどい）、最近の記録数件を返す。"
                 "症状と天気の関係（雨の翌日・湿度・風向き・PM2.5 など）を分析したり、最近の様子をまとめたりするときに使う。"
                 "forecast に入っている値は予報で、あとで確定値に置き換わる。"),
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
)
def get_records(
    days: Annotated[int, Field(description="さかのぼる日数（7〜365。範囲外は端にそろえる）")] = 14,
) -> dict[str, Any]:
    try:
        with _connect() as conn:
            return records(conn, _user_id(conn), days)
    except psycopg.Error as e:
        raise _db_error(e) from None


# ---- 起動（stdio か Streamable HTTP か） ----

def use_http(argv: list[str], env: Mapping[str, str]) -> bool:
    """--http か MCP_TRANSPORT=http なら HTTP で動かす。どちらもなければ stdio。"""
    if "--http" in argv:
        return True
    transport = env.get("MCP_TRANSPORT", "stdio").strip().lower()
    if transport not in ("stdio", "http"):
        raise SystemExit(f"MCP_TRANSPORT は stdio か http: {transport}")
    return transport == "http"


def parse_port(text: str | None, default: int = DEFAULT_MCP_PORT) -> int:
    """MCP_PORT を読む。空なら既定値。数字でない・範囲外なら止める。"""
    if text is None or not text.strip():
        return default
    try:
        port = int(text.strip())
    except ValueError:
        raise SystemExit(f"MCP_PORT は 1〜65535 の数字: {text}") from None
    if not 1 <= port <= 65535:
        raise SystemExit(f"MCP_PORT は 1〜65535 の数字: {text}")
    return port


def transport_security(port: int) -> TransportSecuritySettings:
    """DNS リバインディング対策。Host は 127.0.0.1・localhost のこのポートだけ、Origin も同じだけを許す。

    SDK は 127.0.0.1 で待ち受けると、どのポートでも通す設定（127.0.0.1:*）を自動で入れるので、ポートまで絞って渡す。
    Origin がない要求（ブラウザ以外のクライアント）は SDK が通す。段階5で公開するときは、公開する名前（トンネルのホスト名）を足す。
    """
    hosts = [f"127.0.0.1:{port}", f"localhost:{port}"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[f"http://{h}" for h in hosts],
    )


MIN_API_KEY_LEN = 32  # 鍵の長さの下限。secrets.token_urlsafe(32) なら 43 文字
DUMMY_API_KEYS = ("change-me", "your-key-here")


def parse_api_key(text: str | None) -> str:
    """MCP_API_KEY を読む。HTTP で動かすときは必須。ない・短い・ダミーなら起動しない（鍵の中身はメッセージに出さない）。"""
    key = (text or "").strip()
    how = ('.env に MCP_API_KEY を書く（作り方: python3 -c "import secrets; print(secrets.token_urlsafe(32))"）')
    if not key:
        raise SystemExit(f"HTTP で動かすには鍵が要ります。{how}")
    if key.lower() in DUMMY_API_KEYS:
        raise SystemExit(f"MCP_API_KEY が見本のダミーのままです。{how}")
    if len(key) < MIN_API_KEY_LEN:
        raise SystemExit(f"MCP_API_KEY が短すぎます（{MIN_API_KEY_LEN} 文字以上）。{how}")
    if any(c.isspace() for c in key):
        raise SystemExit("MCP_API_KEY に空白を入れない")
    return key


def bearer_ok(authorization: bytes | None, key: str) -> bool:
    """Authorization ヘッダーが `Bearer <鍵>` で、鍵が一致するか。比べるのにかかる時間で鍵を推測されないよう hmac で比べる。"""
    if not authorization:
        return False
    scheme, _, token = authorization.decode("latin-1").strip().partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(token.strip().encode("latin-1", "replace"), key.encode())


class ApiKeyMiddleware:
    """HTTP の要求をすべて、鍵（Bearer）を確かめてから MCP に渡す。合わなければ 401 で断る。

    SDK の token_verifier・AuthSettings（OAuth 向け。認可サーバーの URL などが要る）は使わず、固定の鍵1本だけを見る。
    401 は中身を何も返さない（どこが違うのかを教えない）。鍵の値はログに出さない。
    """

    def __init__(self, app, key: str):
        self.app = app
        self.key = key

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan などは、そのまま通す
            await self.app(scope, receive, send)
            return
        auth = dict(scope.get("headers") or []).get(b"authorization")
        if bearer_ok(auth, self.key):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"error": "unauthorized"}).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", b'Bearer realm="allergy-log"'), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})


def run_http(port: int, key: str) -> None:
    # stateless_http=True：要求ごとに完結させ、セッションをサーバーに持たない（道具は1回の呼び出しで終わるものだけなので要らない）。
    #   再起動しても繋ぎ直しが要らず、段階5以降にトンネルの先や Lambda などで複数台・使い捨てで動かしても、そのまま通る。
    # json_response=True：応答を SSE のストリームでなく、ふつうの JSON 1つで返す（途中経過の通知を使わないため。curl でも読める）。
    # 認証（段階4）：SDK の app の外側に ApiKeyMiddleware を挟み、鍵のない要求は MCP（Host・Origin の確かめを含む）まで届かせない。
    #   mcp.run は app を差し込めないので、SDK の run_streamable_http_async と同じ形で uvicorn を自分で起動する。
    import uvicorn

    app = mcp.streamable_http_app(streamable_http_path=HTTP_PATH, stateless_http=True, json_response=True,
                                  transport_security=transport_security(port), host=HTTP_HOST)
    print(f"MCP（Streamable HTTP・鍵あり）: http://{HTTP_HOST}:{port}{HTTP_PATH}", file=sys.stderr)
    uvicorn.run(ApiKeyMiddleware(app, key), host=HTTP_HOST, port=port, log_level="info",
                server_header=False)


def main() -> None:
    _cfg()  # 設定がおかしければ、起動の時点で止める（メッセージは stderr に出る）。.env もここで読み込まれる
    if use_http(sys.argv[1:], os.environ):
        run_http(parse_port(os.environ.get("MCP_PORT")), parse_api_key(os.environ.get("MCP_API_KEY")))
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
