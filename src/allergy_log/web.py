"""ブラウザで見る記録のページ（/app）。Cognito（Google）でログインした本人の記録だけを出す。

画面は1つだけ：記録の一覧（記録ごとの天気・花粉つき）と、傾向（毎日の推移・天気ごとの症状の重さ）。
記録の入力・直し・削除はない（それは Claude から MCP の道具で行う）。

画面と役目（認可コード + PKCE。シークレットなしの Web 用アプリクライアント COGNITO_WEB_CLIENT_ID）:
- ログイン画面 GET /app/welcome：入口。「登録済みの方（Google でログイン）」と「はじめての方（新規登録）」を分けて並べる
- 新規登録 GET・POST /app/signup：Google でログインする前に、規約に同意してもらう。同意したら、この手続きの
  code_challenge を pending_consents に残して Cognito へ（claude.ai の入口 /authorize と同じ仕組み。signup.py）
- ログイン GET /app/login：同意なしで Cognito へ（登録済みの人）
- GET /app/callback：state を確かめ、code と code_verifier でトークンを取り、signup.finish_login で行き先を決める
  - 新規登録の同意と結び付いた・今の版に同意済み → Cookie を入れて /app
  - 登録済みで、前の版にしか同意していない → Cookie を入れて /app/consent
  - 未登録（同意せずにログインした・退会済み）→ できたばかりの Cognito のユーザーを消し、新規登録へ案内する（Cookie は入れない）
- 規約への同意 GET・POST /app/consent：規約を改めたあとの同意のし直しだけ。登録済みの人にしか出さず、アカウントは作らない
- POST /app/logout：Cookie を消し、Cognito のログアウトを通して /app/signed-out へ

アカウントを作るのは signup.finish_login だけ（ログインの前に同意した人だけ）。claude.ai の入口とこのページで、決め方は同じ。
Cookie のトークンは、毎回 JWKS で確かめる（サーバーには何も残さない）。POST は Origin を確かめる。
トークン・認可コード・code_verifier・username はログに出さない。
"""
from __future__ import annotations

import base64
import hashlib
import html as h
import json
import logging
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import anyio
from psycopg.rows import dict_row
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from . import before, pollen, repository, signup
from .weather import weather_text
from .agent import Toolbox
from .analysis import MAX_QUESTION, AnalysisError, Analyzer
from .auth import CognitoSettings, CognitoTokenVerifier
from .dashboard import _json_default, summary
from .oauth_dcr import DcrSettings

log = logging.getLogger(__name__)

APP_PATH = "/app"
WELCOME_PATH = "/app/welcome"
SIGNUP_PATH = "/app/signup"
LOGIN_PATH = "/app/login"
CALLBACK_PATH = "/app/callback"
CONSENT_PATH = "/app/consent"
LOGOUT_PATH = "/app/logout"
SIGNED_OUT_PATH = "/app/signed-out"
API_PATH = "/app/api/summary"
ANALYSIS_PATH = "/app/api/analysis"   # POST。Bedrock の Claude に傾向を聞く（BEDROCK_MODEL_ID があるときだけ）
SESSION_COOKIE = "__Host-al_session"   # __Host-：Secure・Path=/・Domain なしでしか置けない（ほかのサブドメインから上書きさせない）
EMAIL_COOKIE = "__Host-al_email"       # 画面の左下に出す、ログイン中の人のメールアドレス（表示だけに使う）
LOGIN_COOKIE = "__Host-al_login"       # ログインの途中の state と code_verifier
LOGIN_MINUTES = 10
PERIODS = ("month", "14", "30", "90")
RECORDS_LIMIT = 1000                   # 1回に返す記録の上限（365日でも足りる数。超えたら records_truncated）
HTML = Path(__file__).with_name("web.html")

# 仕様の画面（/docs。手元だけ）に載せる、画面の API の説明
_PERIOD = {"name": "period", "in": "query", "description": "期間（今月・14日・30日・90日）",
           "schema": {"type": "string", "enum": list(PERIODS), "default": "month"}}
_ERRORS = {400: {"description": "期間・質問の形が違う"}, 401: {"description": "ログインしていない"},
           503: {"description": "記録を読めない・AI が使えない"}}
API_SPECS = {
    API_PATH: {"tags": ["画面の API"], "summary": "画面に出す記録・天気・花粉",
               "openapi_extra": {"parameters": [_PERIOD]}, "responses": _ERRORS},
    ANALYSIS_PATH: {
        "tags": ["画面の API"], "summary": "AI に聞く",
        "description": "答えは1行に1つの JSON（step＝使った道具、answer＝答え、error＝誤り）で、できた分から届く",
        "openapi_extra": {"parameters": [_PERIOD], "requestBody": {"content": {"application/json": {
            "schema": {"type": "object", "properties": {"question": {"type": "string", "maxLength": MAX_QUESTION}}},
            "example": {"question": "この期間の傾向をまとめて"}}}}},
        "responses": {**_ERRORS, 403: {"description": "ほかのサイトから呼ばれた"}}},
}
STATE_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
NO_STORE = {"Cache-Control": "no-store"}
BASE_HEADERS = {"X-Frame-Options": "DENY", "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff"}

# 期間の中の記録すべて（新しい順）。天気は記録したときのもの（weather_snapshots）
RECORDS_SQL = """
SELECT id, recorded_at, (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day, levels, max_level, note,
       place, area_id, weather_code, weather_text, temperature, humidity, wind_speed, wind_dir_16, pm2_5, dust
FROM symptom_with_weather
WHERE user_id = %(user_id)s AND recorded_at >= %(start)s::date::timestamptz
ORDER BY recorded_at DESC
LIMIT %(limit)s
"""

# 期間に関係なく、記録が1件でもあるか
ANY_RECORD_SQL = "SELECT EXISTS (SELECT 1 FROM symptom_logs WHERE user_id = %(user_id)s) AS found"


@dataclass(frozen=True)
class WebSettings:
    client_id: str      # Cognito の Web 用アプリクライアント（シークレットなし）
    login_domain: str   # https://<名前>.auth.<region>.amazoncognito.com
    origin: str         # このサーバーの origin（https://...。末尾の / なし）

    @property
    def redirect_uri(self) -> str:
        return self.origin + CALLBACK_PATH

    @property
    def logout_uri(self) -> str:
        return self.origin + SIGNED_OUT_PATH


def parse_web_settings(env: Mapping[str, str], dcr: DcrSettings | None) -> WebSettings | None:
    """COGNITO_WEB_CLIENT_ID がなければ None（/app を出さない）。DCR の窓口（ログインのドメインと origin）が要る。"""
    client_id = (env.get("COGNITO_WEB_CLIENT_ID") or "").strip()
    if not client_id:
        return None
    if not re.fullmatch(r"[a-z0-9]{1,128}", client_id):
        raise SystemExit(f"COGNITO_WEB_CLIENT_ID はアプリクライアント ID（英小文字と数字）: {client_id}")
    if dcr is None:
        raise SystemExit("COGNITO_WEB_CLIENT_ID を使うときは COGNITO_PUBLIC_CLIENT_ID・COGNITO_LOGIN_DOMAIN も要ります")
    return WebSettings(client_id=client_id, login_domain=dcr.login_domain, origin=dcr.issuer.rstrip("/"))


# ---- データ ----

class _HideQuery(logging.Filter):
    """uvicorn のアクセスログから、URL の ? 以降（/app/callback の code・state など）を消す。"""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            record.args = (*args[:2], args[2].split("?", 1)[0] + "?…", *args[3:])
        return True


def hide_query_in_access_log() -> None:
    lg = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _HideQuery) for f in lg.filters):
        lg.addFilter(_HideQuery())


MAX_QUESTION_BODY = 4096  # 質問の本文（JSON）の大きさの上限（バイト）
# 座標のない「既定の地点」の記録は、天気なしになる（この画面は .env の座標を持たない）
NO_DEFAULT_PLACE = SimpleNamespace(latitude=None, longitude=None)


async def _question(request: Request) -> str:
    """本文 {"question": "..."} の質問。本文がなければ空（傾向を聞いたとみなす）。形が違えば ValueError。"""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_QUESTION_BODY:
            raise ValueError(f"質問は {MAX_QUESTION} 字までにしてください")
    if not body:
        return ""
    try:
        question = json.loads(body).get("question", "")
    except (ValueError, AttributeError):
        question = None
    if not isinstance(question, str):
        raise ValueError("質問の形が違います")
    if len(question.strip()) > MAX_QUESTION:
        raise ValueError(f"質問は {MAX_QUESTION} 字までにしてください")
    return question


def page_data(conn, user_id: int, period: str) -> dict:
    """画面の分：日ごとの症状と住まいの天気（summary）、期間の中の記録すべて、日ごと・記録ごとの花粉、住まいの名前。"""
    data = summary(conn, user_id, period)
    data.pop("recent", None)  # この画面では使わない
    start = data["daily"][0]["day"]
    with conn.cursor(row_factory=dict_row) as cur:
        records = cur.execute(RECORDS_SQL, {"user_id": user_id, "start": start, "limit": RECORDS_LIMIT + 1}).fetchall()
    data["records_truncated"] = len(records) > RECORDS_LIMIT
    data["records"] = [repository.localize_row(r) for r in records[:RECORDS_LIMIT]]  # 段階を言葉に（DB は enum）
    # 選んだ期間に限らず、1件でも記録があるか（はじめの一歩のカードを出すかどうか）
    if data["records"]:
        data["has_any_record"] = True
    else:
        with conn.cursor(row_factory=dict_row) as cur:
            row = cur.execute(ANY_RECORD_SQL, {"user_id": user_id}).fetchone()
        data["has_any_record"] = bool(row and row["found"])
    home = repository.user_area(conn, user_id)
    data["home_area"] = home.name if home else None
    attach_pollen(conn, home, data)
    attach_morning(conn, home, data)
    return data


# 朝（7時の前後2時間＝5〜9時の5つの正時）の天気の重みつき平均。日ごとの表で、その時間に記録がない日に使う
# 7時に近いほど重くする：7時は3、6時・8時は2、5時・9時は1（前後1時間と、1〜2時間では意味合いが違うため）
# 風向きは角度をそのまま平均すると北をまたいで狂うので、向きの単位ベクトルの平均から角度に戻す。天気は平均できないので7時の値
MORNING_SQL = """
WITH h AS (
    SELECT (time AT TIME ZONE 'Asia/Tokyo')::date AS day,
           3 - abs(extract(hour FROM time AT TIME ZONE 'Asia/Tokyo') - 7) AS w,
           extract(hour FROM time AT TIME ZONE 'Asia/Tokyo') AS hour,
           temperature, humidity, wind_speed, wind_direction, pm2_5, dust, weather_code
    FROM hourly_weather
    WHERE area_id = %(area_id)s
      AND (time AT TIME ZONE 'Asia/Tokyo')::date BETWEEN %(start)s AND %(end)s
      AND extract(hour FROM time AT TIME ZONE 'Asia/Tokyo') BETWEEN 5 AND 9
)
SELECT day,
       round(sum(w * temperature) / nullif(sum(w) FILTER (WHERE temperature IS NOT NULL), 0), 1) AS temperature,
       round(sum(w * humidity) / nullif(sum(w) FILTER (WHERE humidity IS NOT NULL), 0)) AS humidity,
       round(sum(w * wind_speed) / nullif(sum(w) FILTER (WHERE wind_speed IS NOT NULL), 0), 1) AS wind_speed,
       CASE WHEN count(wind_direction) > 0 THEN
         -- 剰余は mod() で書く（パーセント記号は psycopg が値の置き換えの印と取り違える。コメントの中でも）。丸めて 360 になったら 0 にする
         mod(round(mod((degrees(atan2(sum(w * sin(radians(wind_direction))), sum(w * cos(radians(wind_direction))))) + 360)::numeric, 360)), 360)
       END AS wind_direction,
       round(sum(w * pm2_5) / nullif(sum(w) FILTER (WHERE pm2_5 IS NOT NULL), 0), 1) AS pm2_5,
       round(sum(w * dust) / nullif(sum(w) FILTER (WHERE dust IS NOT NULL), 0), 1) AS dust,
       max(weather_code) FILTER (WHERE hour = 7) AS weather_code
FROM h
GROUP BY day
"""


def attach_morning(conn, home, data: dict) -> None:
    """日ごとに am: {5〜9時の平均} を付ける。住まいがない・読めない（012 を流す前の DB など）ときは付けない。"""
    if not home or not data["daily"]:
        return
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(MORNING_SQL, {"area_id": home.id, "start": data["daily"][0]["day"],
                                             "end": data["daily"][-1]["day"]}).fetchall()
    except Exception:  # noqa: BLE001
        log.warning("朝の平均の天気を読めませんでした。7時の値だけで出します", exc_info=True)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return
    by_day = {str(r["day"]): r for r in rows}
    for d in data["daily"]:
        if r := by_day.get(str(d["day"])):
            d["am"] = {**{k: v for k, v in r.items() if k != "day"}, "weather_text": weather_text(r.get("weather_code"))}


def attach_pollen(conn, home, data: dict) -> None:
    """日ごと（住まい）と記録ごと（答えた場所）に pollen: {types, plants} を付ける。取れなければ付けない。"""
    try:
        pairs = [(home.id, d["day"]) for d in data["daily"]] if home else []
        pairs += [(r["area_id"], r["day"]) for r in data["records"] if r["area_id"] is not None]
        by_day = repository.pollen_by_day(conn, pairs)
    except Exception:  # noqa: BLE001  010 をまだ流していない DB など。花粉なしで出す
        log.warning("花粉を読めませんでした。花粉なしで出します", exc_info=True)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return
    found = False
    if home:
        for d in data["daily"]:
            if p := pollen.compact(by_day.get((home.id, d["day"]), [])):
                d["pollen"], found = p, True
    for r in data["records"]:
        if p := pollen.compact(by_day.get((r["area_id"], r["day"]), [])):
            r["pollen"], found = p, True
    if found:
        data["pollen_source"] = pollen.ATTRIBUTION


# ---- 画面 ----

def _sha256(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


# Cognito は Google でのログインを、そのまま Google の画面へ転送する。
# ブラウザ（Chrome など）は form-action を転送先にも当てるので、Google も許さないとボタンを押しても何も起きない
GOOGLE_LOGIN = "https://accounts.google.com"


def page(s: WebSettings) -> tuple[str, str]:
    """web.html と、その CSP。<script> と <style>（1つずつ）のハッシュだけを許す（style="" も外のスクリプトも動かない）。"""
    text = HTML.read_text(encoding="utf-8").replace("{FAVICON}", signup.FAVICON).replace("{LOGO}", signup.LOGO_SVG)
    hashes = {}
    for tag in ("script", "style"):
        found = re.findall(rf"<{tag}>(.*?)</{tag}>", text, re.S)
        if len(found) != 1 or re.search(rf"<{tag}[\s>]", text.replace(f"<{tag}>", "", 1)):
            raise RuntimeError(f"web.html の <{tag}> は1つだけにする（CSP のハッシュが合わなくなるため）")
        hashes[tag] = _sha256(found[0])
    csp = ("default-src 'none'; "
           f"script-src {hashes['script']}; style-src {hashes['style']}; connect-src 'self'; img-src data:; "
           # ログアウトのフォームは、このサーバーから Cognito のログアウトへ転送する（転送先にも form-action が効くブラウザがある）
           f"frame-ancestors 'none'; base-uri 'none'; form-action 'self' {s.login_domain}")
    return text, csp


def _html(body: str, status: int = 200, csp: str | None = None) -> HTMLResponse:
    headers = {**BASE_HEADERS, **NO_STORE,
               "Content-Security-Policy": csp or "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; "
                                                 "base-uri 'none'; form-action 'none'"}
    return HTMLResponse(body, status_code=status, headers=headers)


def message_page(title: str, message: str, link: tuple[str, str] | None = None) -> str:
    extra = f'<p><a href="{h.escape(link[0])}">{h.escape(link[1])}</a></p>' if link else ""
    return signup._page(title, f"<h1>{h.escape(title)}</h1><p>{h.escape(message)}</p>{extra}", brand=True)


def welcome_page() -> str:
    """ログイン画面（入口）。ログインと新規登録を分ける（ログインからは登録しない）。"""
    return signup._page("allergy-log", f"""
<h1>ようこそ</h1>
<p>記録は Claude（claude.ai）に話して行い、このページで見返せます。</p>
<div class="section"><h2>登録済みの方</h2>
<form method="get" action="{LOGIN_PATH}"><button type="submit">Google でログイン</button></form></div>
<div class="section"><h2>はじめての方</h2>
<form method="get" action="{SIGNUP_PATH}"><button type="submit" class="sub">新規登録</button></form>
<p><small>Google でログインする前に、利用規約とプライバシーポリシーへの同意をお願いしています。
登録していない Google アカウントでログインしても、登録はされません。</small></p></div>
<p class="links"><small><a href="{signup.TERMS_PATH}">利用規約</a> ・ <a href="{signup.PRIVACY_PATH}">プライバシーポリシー</a></small></p>""", brand=True)


# ---- ログイン ----

def make_pkce() -> tuple[str, str, str]:
    """(state, code_verifier, code_challenge)。"""
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)  # 64 文字（RFC 7636 の 43〜128）
    return state, verifier, signup.challenge_of(verifier)


def authorize_url(s: WebSettings, state: str, challenge: str) -> str:
    params = {"response_type": "code", "client_id": s.client_id, "redirect_uri": s.redirect_uri, "scope": "openid",
              "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
              "identity_provider": signup.IDENTITY_PROVIDER}
    return f"{s.login_domain}/oauth2/authorize?{urlencode(params)}"


def logout_url(s: WebSettings) -> str:
    return f"{s.login_domain}/logout?{urlencode({'client_id': s.client_id, 'logout_uri': s.logout_uri})}"


def parse_login_cookie(value: str | None) -> tuple[str, str] | None:
    """「state.code_verifier」→ (state, verifier)。形が違えば None。"""
    if not value or value.count(".") != 1:
        return None
    state, verifier = value.split(".")
    if not STATE_RE.match(state) or not signup.VERIFIER_RE.match(verifier):
        return None
    return state, verifier


def exchange_code(s: WebSettings, code: str, verifier: str,
                  post: Callable[[str, bytes, Mapping[str, str]], tuple[int, bytes, str]] = signup.post_cognito) -> dict:
    """認可コードをトークンに替える。だめなら ValueError（中身はログに出さない）。"""
    body = urlencode({"grant_type": "authorization_code", "client_id": s.client_id, "code": code,
                      "redirect_uri": s.redirect_uri, "code_verifier": verifier}).encode()
    status, raw, _ = post(f"{s.login_domain}/oauth2/token", body, {"Content-Type": "application/x-www-form-urlencoded"})
    if status != 200:
        raise ValueError(f"トークンを取れませんでした（{status}）")
    tokens = json.loads(raw)
    if not isinstance(tokens.get("access_token"), str):
        raise ValueError("access_token がありません")
    return tokens


def email_of(id_token: object, sub: str) -> str | None:
    """ID トークンからメールアドレスを取る（画面に出すだけ）。取れなければ None。

    トークンの窓口から TLS で直接受け取ったものなので、署名は確かめない（OpenID Connect Core 3.1.3.7）。
    念のため、アクセストークンと同じ人（sub）で、ID トークンであることだけ確かめる。"""
    if not isinstance(id_token, str) or id_token.count(".") != 2:
        return None
    try:
        part = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except ValueError:
        return None
    email = claims.get("email") if isinstance(claims, dict) else None
    if claims.get("token_use") != "id" or claims.get("sub") != sub or not isinstance(email, str) \
            or len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+", email):
        return None
    return email


def _set_cookie(resp: Response, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax")


def _clear_cookie(resp: Response, name: str) -> None:
    resp.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def routes(s: WebSettings, cs: CognitoSettings, connect: Callable[[], object],
           decode: Callable[[str], Mapping] | None = None,
           post: Callable[[str, bytes, Mapping[str, str]], tuple[int, bytes, str]] = signup.post_cognito,
           analyzer: Analyzer | None = None, delete_login: Callable[[str], None] | None = None):
    """(パス, メソッド, 関数) の一覧。decode はテスト用（既定は Web 用クライアントだけを受け付ける CognitoTokenVerifier）。
    analyzer があれば、傾向の分析（ANALYSIS_PATH）も出す。delete_login は、未登録の人の Cognito のユーザーを消す関数。"""
    if decode is None:
        decode = CognitoTokenVerifier(replace(cs, client_ids=(s.client_id,)), find_user=lambda sub: None).decode

    def sub_for(token: str | None) -> str | None:
        """Cookie のトークン → Cognito の sub。切れた・おかしいトークンなら None（ログインし直してもらう）。"""
        if not token:
            return None
        try:
            return decode(token)["sub"]
        except Exception as e:  # noqa: BLE001
            log.info("ページのトークンを受け付けませんでした（%s）", type(e).__name__)
            return None

    def user_for(token: str | None) -> int | None:
        """Cookie のトークン → 今の版の規約に同意した人の id。だめなら None。"""
        sub = sub_for(token)
        if not sub:
            return None
        with connect() as conn:
            return repository.consented_user_id(conn, sub, signup.TERMS_VERSION)

    def state_of(sub: str) -> str:
        with connect() as conn:
            return signup.account_state(conn, sub)

    def where_to(token: str | None) -> str | None:
        """行き先。ログインがだめ・未登録なら WELCOME_PATH、同意のし直しなら CONSENT_PATH、よければ None。DB が落ちていれば例外。"""
        sub = sub_for(token)
        if sub is None:
            return WELCOME_PATH
        return {signup.OK: None, signup.RECONSENT: CONSENT_PATH}.get(state_of(sub), WELCOME_PATH)

    def redirect(go: str) -> RedirectResponse:
        resp = RedirectResponse(go, status_code=303, headers=NO_STORE)
        if go == WELCOME_PATH:  # 切れた・未登録（退会した）人の Cookie は消す
            _clear_cookie(resp, SESSION_COOKIE)
            _clear_cookie(resp, EMAIL_COOKIE)
        return resp

    def unavailable() -> HTMLResponse:
        return _html(message_page("開けませんでした", "しばらくしてから、もう一度開いてください。", (APP_PATH, "開き直す")),
                     status=503)

    async def route_for(request: Request) -> str | None | HTMLResponse:
        """where_to を呼ぶ。DB が落ちていれば、503 の画面を返す。"""
        try:
            return await anyio.to_thread.run_sync(where_to, request.cookies.get(SESSION_COOKIE))
        except Exception as e:  # noqa: BLE001
            log.warning("同意を確かめられませんでした（%s）", type(e).__name__, exc_info=True)
            return unavailable()

    async def app_page(request: Request) -> Response:
        go = await route_for(request)
        if isinstance(go, Response):
            return go
        if go:
            return redirect(go)
        text, csp = page(s)
        return _html(text, csp=csp)

    form_csp = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; base-uri 'none'; "
                f"form-action 'self' {s.login_domain} {GOOGLE_LOGIN}")  # ログイン・新規登録・ログアウトは Cognito へ転送する

    async def welcome(request: Request) -> Response:
        if request.cookies.get(SESSION_COOKIE):  # ログイン済みなら、そのまま行き先へ
            go = await route_for(request)
            if isinstance(go, Response):
                return go
            if go != WELCOME_PATH:
                return redirect(go or APP_PATH)
        resp = _html(welcome_page(), csp=form_csp)  # ログインは /app/login から Cognito へ転送する
        _clear_cookie(resp, SESSION_COOKIE)
        _clear_cookie(resp, EMAIL_COOKIE)
        return resp

    def signup_html(error: str | None = None, status: int = 200) -> HTMLResponse:
        footer = signup.LOGIN_FOOTER + f'<p><small>登録済みの方は <a href="{LOGIN_PATH}">Google でログイン</a></small></p>'
        text = signup.consent_page({}, error, action=SIGNUP_PATH, button="同意して Google で登録",
                                   title="allergy-log に新規登録", footer=footer)
        return _html(text, status=status, csp=form_csp)

    async def signup_get(request: Request) -> Response:  # noqa: ARG001
        return signup_html()

    async def read_agreement(request: Request) -> str | None:
        """同意のフォームを読む。よければ None、だめなら画面に出す文。"""
        raw = await signup._read_body(request)
        try:
            form = signup.parse_form(raw) if raw is not None else None
        except (ValueError, UnicodeDecodeError):
            form = None
        if form is None:
            return "送られた内容を読めませんでした。もう一度お試しください。"
        if form.get("terms_version") != signup.TERMS_VERSION:  # 開いている間に規約が変わった
            return "規約が新しくなりました。読み直してから、もう一度同意してください。"
        if form.get("agree") != "yes":
            return "同意のチェックを入れてください。"
        return None

    async def signup_post(request: Request) -> Response:
        if request.headers.get("origin") != s.origin:  # ほかのサイトから押させない
            return _html(message_page("登録できませんでした", "このページのボタンから操作してください。"), status=403)
        if error := await read_agreement(request):
            return signup_html(error, status=400)
        state, verifier, challenge = make_pkce()

        def save() -> None:  # ログインのあと、callback でこの同意と結び付けて登録する（signup.finish_login）
            with connect() as conn:
                repository.add_pending_consent(conn, challenge, signup.TERMS_VERSION, signup.PENDING_MINUTES)
                conn.commit()
        try:
            await anyio.to_thread.run_sync(save)
        except Exception as e:  # noqa: BLE001
            log.warning("ページでの同意を残せませんでした（%s）", type(e).__name__, exc_info=True)
            return signup_html("しばらくしてから、もう一度お試しください。", status=503)
        resp = RedirectResponse(authorize_url(s, state, challenge), status_code=303, headers=NO_STORE)
        _set_cookie(resp, LOGIN_COOKIE, f"{state}.{verifier}", LOGIN_MINUTES * 60)
        return resp

    def consent_html(error: str | None = None, status: int = 200) -> HTMLResponse:
        footer = (f'<p><small>同意しない場合は、ログアウトしてください。それまでの記録は残ります（退会は Claude から）。</small></p>'
                  f'<form method="post" action="{LOGOUT_PATH}"><button type="submit" class="sub">ログアウト</button></form>')
        text = signup.consent_page({}, error, action=CONSENT_PATH, button="同意して続ける",
                                   title="利用規約が新しくなりました", footer=footer)
        return _html(text, status=status, csp=form_csp)

    async def consent_get(request: Request) -> Response:
        go = await route_for(request)
        if isinstance(go, Response):
            return go
        if go != CONSENT_PATH:  # ログインがまだ・未登録なら入口へ、同意済みなら記録のページへ
            return redirect(go or APP_PATH)
        return consent_html()

    async def consent_post(request: Request) -> Response:
        if request.headers.get("origin") != s.origin:  # ほかのサイトから押させない
            return _html(message_page("同意できませんでした", "このページのボタンから操作してください。"), status=403)
        sub = await anyio.to_thread.run_sync(sub_for, request.cookies.get(SESSION_COOKIE))
        if sub is None:
            return redirect(WELCOME_PATH)
        if error := await read_agreement(request):
            return consent_html(error, status=400)

        def save() -> bool:  # 登録済みの人だけ。ここではアカウントを作らない
            with connect() as conn:
                user_id = repository.user_id_for_cognito_sub(conn, sub)
                if user_id is None:
                    return False
                repository.add_consent(conn, user_id, signup.TERMS_VERSION)
                conn.commit()
                return True
        try:
            saved = await anyio.to_thread.run_sync(save)
        except Exception as e:  # noqa: BLE001
            log.warning("ページでの同意を残せませんでした（%s）", type(e).__name__, exc_info=True)
            return consent_html("しばらくしてから、もう一度お試しください。", status=503)
        if not saved:  # 退会した直後など
            return redirect(WELCOME_PATH)
        log.info("ページで、新しい規約への同意を受け付けました")
        return RedirectResponse(APP_PATH, status_code=303, headers=NO_STORE)

    async def login(request: Request) -> Response:  # noqa: ARG001
        state, verifier, challenge = make_pkce()
        resp = RedirectResponse(authorize_url(s, state, challenge), status_code=303, headers=NO_STORE)
        _set_cookie(resp, LOGIN_COOKIE, f"{state}.{verifier}", LOGIN_MINUTES * 60)
        return resp

    async def callback(request: Request) -> Response:
        saved = parse_login_cookie(request.cookies.get(LOGIN_COOKIE))
        code, state = request.query_params.get("code", ""), request.query_params.get("state", "")
        if request.query_params.get("error") or not saved or not code or len(code) > 2048 \
                or not secrets.compare_digest(state.encode(), saved[0].encode()):
            # Cognito の誤り・期限切れ・別のタブのログインなど。やり直してもらう
            return _html(message_page("ログインできませんでした", "時間がたったか、途中で止まりました。ログイン画面からやり直してください。",
                                      (WELCOME_PATH, "ログイン画面へ")), status=400)
        try:
            tokens = await anyio.to_thread.run_sync(exchange_code, s, code, saved[1], post)
            token = tokens["access_token"]
        except (OSError, ValueError) as e:
            log.warning("ページのログインに失敗しました（%s）", type(e).__name__)
            return _html(message_page("ログインできませんでした", "しばらくしてから、もう一度ログインしてください。",
                                      (WELCOME_PATH, "ログイン画面へ")), status=502)
        try:
            claims = await anyio.to_thread.run_sync(decode, token)
            sub = claims["sub"]
        except Exception as e:  # noqa: BLE001  取れたばかりのトークンを受け付けない（設定の食い違いなど）。回さずに止める
            log.warning("ページのログインで、トークンを受け付けませんでした（%s）", type(e).__name__)
            return _html(message_page("ログインできませんでした", "しばらくしてから、もう一度ログインしてください。",
                                      (WELCOME_PATH, "ログイン画面へ")), status=502)

        def finish() -> str:
            with connect() as conn:
                return signup.finish_login(conn, sub, signup.challenge_of(saved[1]))
        try:
            account = await anyio.to_thread.run_sync(finish)
        except Exception as e:  # noqa: BLE001  DB が落ちているなど
            log.warning("ページのログインで、登録を確かめられませんでした（%s）", type(e).__name__, exc_info=True)
            return _html(message_page("ログインできませんでした", "しばらくしてから、もう一度ログインしてください。",
                                      (WELCOME_PATH, "ログイン画面へ")), status=503)
        if account == signup.UNREGISTERED:  # 同意せずにログインした。できたばかりの Cognito のユーザーを消す
            await anyio.to_thread.run_sync(signup.delete_unregistered_login, delete_login, claims)
            resp = _html(message_page("まだ登録されていません",
                                      "この Google アカウントは登録されていません。はじめての方は、利用規約に同意して登録してください。"
                                      "同意してから時間がたった場合も、もう一度新規登録からお願いします。",
                                      (SIGNUP_PATH, "新規登録へ")), status=403)
        else:
            resp = RedirectResponse(CONSENT_PATH if account == signup.RECONSENT else APP_PATH, status_code=303,
                                    headers=NO_STORE)
            age = max(60, min(int(tokens.get("expires_in", 3600)), 24 * 3600))
            _set_cookie(resp, SESSION_COOKIE, token, age)
            email = email_of(tokens.get("id_token"), sub)
            if email:
                _set_cookie(resp, EMAIL_COOKIE, email, age)
        _clear_cookie(resp, LOGIN_COOKIE)
        return resp

    async def logout(request: Request) -> Response:
        if request.headers.get("origin") != s.origin:  # ほかのサイトから押させない
            return _html(message_page("ログアウトできませんでした", "このページのボタンから操作してください。"), status=403)
        resp = RedirectResponse(logout_url(s), status_code=303, headers=NO_STORE)
        _clear_cookie(resp, SESSION_COOKIE)
        _clear_cookie(resp, EMAIL_COOKIE)
        return resp

    async def signed_out(request: Request) -> Response:  # noqa: ARG001
        return _html(message_page("ログアウトしました", "またご利用ください。", (WELCOME_PATH, "ログイン画面へ")))

    async def api_summary(request: Request) -> Response:
        headers = {**BASE_HEADERS, **NO_STORE, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}
        user_id = await anyio.to_thread.run_sync(user_for, request.cookies.get(SESSION_COOKIE))
        if user_id is None:
            return JSONResponse({"error": "ログインしてください"}, status_code=401, headers=headers)
        period = request.query_params.get("period", "month")
        if period not in PERIODS:
            return JSONResponse({"error": "期間が違います"}, status_code=400, headers=headers)

        email_of_cookie = request.cookies.get(EMAIL_COOKIE) or None

        def load() -> bytes:
            with connect() as conn:
                data = page_data(conn, user_id, period)
            data["analysis_enabled"] = analyzer is not None
            data["email"] = email_of_cookie
            return json.dumps(data, default=_json_default, ensure_ascii=False).encode()
        try:
            body = await anyio.to_thread.run_sync(load)
        except Exception as e:  # noqa: BLE001
            log.warning("記録を読めませんでした（%s）", type(e).__name__, exc_info=True)
            return JSONResponse({"error": "記録を読めませんでした。しばらくしてから開き直してください"}, status_code=503,
                                headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    async def api_analysis(request: Request) -> Response:
        headers = {**BASE_HEADERS, **NO_STORE, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}
        if request.headers.get("origin") != s.origin:  # ほかのサイトから押させない（費用がかかるため）
            return JSONResponse({"error": "このページのボタンから操作してください"}, status_code=403, headers=headers)
        user_id = await anyio.to_thread.run_sync(user_for, request.cookies.get(SESSION_COOKIE))
        if user_id is None:
            return JSONResponse({"error": "ログインしてください"}, status_code=401, headers=headers)
        period = request.query_params.get("period", "month")
        if period not in PERIODS:
            return JSONResponse({"error": "期間が違います"}, status_code=400, headers=headers)

        try:
            question = await _question(request)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400, headers=headers)

        def start():
            with connect() as conn:
                data = page_data(conn, user_id, period)

            def load_before() -> dict:  # AI が道具で頼んだときだけ読む。user_id はログインから決めたもの
                with connect() as conn:
                    return before.weather_before(conn, NO_DEFAULT_PLACE, user_id=user_id, days=len(data["daily"]))
            return analyzer.start(user_id, Toolbox(data, load_before), question)
        failed = "分析できませんでした。しばらくしてから、もう一度押してください"
        try:
            events = await anyio.to_thread.run_sync(start)
        except AnalysisError as e:
            return JSONResponse({"error": str(e)}, status_code=e.status, headers=headers)
        except Exception as e:  # noqa: BLE001  中身はログに出さない
            log.warning("分析できませんでした（%s）", type(e).__name__)
            return JSONResponse({"error": failed}, status_code=503, headers=headers)

        def lines():  # 1行に1つの JSON。ここからは状態コードを変えられないので、誤りも1行で送る
            try:
                for event in events:
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            except AnalysisError as e:
                yield json.dumps({"type": "error", "error": str(e)}, ensure_ascii=False) + "\n"
            except Exception as e:  # noqa: BLE001
                log.warning("分析できませんでした（%s）", type(e).__name__)
                yield json.dumps({"type": "error", "error": failed}, ensure_ascii=False) + "\n"
        return StreamingResponse(lines(), media_type="application/x-ndjson", headers=headers)

    found = [
        (APP_PATH, ["GET"], app_page),
        (WELCOME_PATH, ["GET"], welcome),
        (SIGNUP_PATH, ["GET"], signup_get),
        (SIGNUP_PATH, ["POST"], signup_post),
        (LOGIN_PATH, ["GET"], login),
        (CALLBACK_PATH, ["GET"], callback),
        (CONSENT_PATH, ["GET"], consent_get),
        (CONSENT_PATH, ["POST"], consent_post),
        (LOGOUT_PATH, ["POST"], logout),
        (SIGNED_OUT_PATH, ["GET"], signed_out),
        (API_PATH, ["GET"], api_summary),
    ]
    if analyzer is not None:
        found.append((ANALYSIS_PATH, ["POST"], api_analysis))
    return found
