"""ブラウザで見る記録のページ（/app）。Cognito（Google）でログインした本人の記録だけを出す。

画面は1つだけ：記録の一覧（記録ごとの天気・花粉つき）と、傾向（毎日の推移・天気ごとの症状の重さ）。
記録の入力・直し・削除はない（それは Claude から MCP の道具で行う）。

ログインの流れ（認可コード + PKCE。シークレットなしの Web 用アプリクライアント COGNITO_WEB_CLIENT_ID）:
1. GET /app/login：state と code_verifier を作って短い Cookie に入れ、Cognito の /oauth2/authorize へ（Google を指定）
2. GET /app/callback：state を確かめ、code と code_verifier で Cognito からトークンを取る
3. アクセストークンを確かめ（署名・iss・exp・client_id）、HttpOnly の Cookie に入れる。今の版の規約に同意した人は /app へ、
   まだの人は /app/consent へ。サーバーには何も残さない（Cookie のトークンを、毎回 JWKS で確かめる）。
   トークンが切れたら、もう一度ログインに回す
4. GET /app/consent：まだ同意していない人に、規約の同意画面を出す（claude.ai の入口と同じ文面）
5. POST /app/consent：同意したら、users を作り（初めての人）、consents に今の版を書いて /app へ。
   ほかのサイトから押させないよう Origin を確かめる
6. POST /app/logout：Cookie を消し、Cognito のログアウトを通して /app/signed-out へ

このページからも、claude.ai のコネクタからも登録できる。同じ版への同意は、どちらか1回で済む。
トークン・認可コード・code_verifier はログに出さない。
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
from urllib.parse import urlencode

import anyio
from psycopg.rows import dict_row
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import pollen, repository, signup
from .analysis import AnalysisError, Analyzer
from .auth import CognitoSettings, CognitoTokenVerifier
from .dashboard import _json_default, summary
from .oauth_dcr import DcrSettings

log = logging.getLogger(__name__)

APP_PATH = "/app"
LOGIN_PATH = "/app/login"
CALLBACK_PATH = "/app/callback"
CONSENT_PATH = "/app/consent"
LOGOUT_PATH = "/app/logout"
SIGNED_OUT_PATH = "/app/signed-out"
API_PATH = "/app/api/summary"
ANALYSIS_PATH = "/app/api/analysis"   # POST。Bedrock の Claude に傾向を聞く（BEDROCK_MODEL_ID があるときだけ）
SESSION_COOKIE = "__Host-al_session"   # __Host-：Secure・Path=/・Domain なしでしか置けない（ほかのサブドメインから上書きさせない）
LOGIN_COOKIE = "__Host-al_login"       # ログインの途中の state と code_verifier
LOGIN_MINUTES = 10
PERIODS = ("month", "14", "30", "90")
RECORDS_LIMIT = 1000                   # 1回に返す記録の上限（365日でも足りる数。超えたら records_truncated）
HTML = Path(__file__).with_name("web.html")
STATE_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
NO_STORE = {"Cache-Control": "no-store"}
BASE_HEADERS = {"X-Frame-Options": "DENY", "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff"}

# 期間の中の記録すべて（新しい順）。天気は記録したときのもの（weather_snapshots）
RECORDS_SQL = """
SELECT id, recorded_at, (recorded_at AT TIME ZONE 'Asia/Tokyo')::date AS day, levels, max_level, medication_status, note,
       place, area_id, weather_code, weather_text, temperature, humidity, wind_speed, wind_dir_16, pm2_5
FROM symptom_with_weather
WHERE user_id = %(user_id)s AND recorded_at >= %(start)s::date::timestamptz
ORDER BY recorded_at DESC
LIMIT %(limit)s
"""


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


def page_data(conn, user_id: int, period: str) -> dict:
    """画面の分：日ごとの症状と住まいの天気（summary）、期間の中の記録すべて、日ごと・記録ごとの花粉、住まいの名前。"""
    data = summary(conn, user_id, period)
    data.pop("recent", None)  # この画面では使わない
    start = data["daily"][0]["day"]
    with conn.cursor(row_factory=dict_row) as cur:
        records = cur.execute(RECORDS_SQL, {"user_id": user_id, "start": start, "limit": RECORDS_LIMIT + 1}).fetchall()
    data["records_truncated"] = len(records) > RECORDS_LIMIT
    data["records"] = records[:RECORDS_LIMIT]
    home = repository.user_area(conn, user_id)
    data["home_area"] = home.name if home else None
    attach_pollen(conn, home, data)
    return data


def attach_pollen(conn, home, data: dict) -> None:
    """日ごと（住まい）と記録ごと（答えた場所）に pollen: {types, plants} を付ける。取れなければ付けない。"""
    try:
        pairs = [(home.id, d["day"]) for d in data["daily"]] if home else []
        pairs += [(r["area_id"], r["day"]) for r in data["records"] if r["area_id"] is not None]
        by_day = repository.pollen_by_day(conn, pairs)
    except Exception:  # noqa: BLE001  010 をまだ流していない DB など。花粉なしで出す
        log.warning("花粉を読めませんでした。花粉なしで出します")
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


def page(s: WebSettings) -> tuple[str, str]:
    """web.html と、その CSP。<script> と <style>（1つずつ）のハッシュだけを許す（style="" も外のスクリプトも動かない）。"""
    text = HTML.read_text(encoding="utf-8")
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
               "Content-Security-Policy": csp or "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                                                 "base-uri 'none'; form-action 'none'"}
    return HTMLResponse(body, status_code=status, headers=headers)


def message_page(title: str, message: str, link: tuple[str, str] | None = None) -> str:
    extra = f'<p><a href="{h.escape(link[0])}">{h.escape(link[1])}</a></p>' if link else ""
    return signup._page(title, f"<h1>{h.escape(title)}</h1><p>{h.escape(message)}</p>{extra}")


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


def _set_cookie(resp: Response, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax")


def _clear_cookie(resp: Response, name: str) -> None:
    resp.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def routes(s: WebSettings, cs: CognitoSettings, connect: Callable[[], object],
           decode: Callable[[str], Mapping] | None = None,
           post: Callable[[str, bytes, Mapping[str, str]], tuple[int, bytes, str]] = signup.post_cognito,
           analyzer: Analyzer | None = None):
    """(パス, メソッド, 関数) の一覧。decode はテスト用（既定は Web 用クライアントだけを受け付ける CognitoTokenVerifier）。
    analyzer があれば、傾向の分析（ANALYSIS_PATH）も出す。"""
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

    def consented(sub: str) -> int | None:
        with connect() as conn:
            return repository.consented_user_id(conn, sub, signup.TERMS_VERSION)

    def user_for(token: str | None) -> int | None:
        """Cookie のトークン → 今の版の規約に同意した人の id。だめなら None。"""
        sub = sub_for(token)
        return consented(sub) if sub else None

    def where_to(token: str | None) -> str | None:
        """行き先。ログインがだめなら LOGIN_PATH、同意がまだなら CONSENT_PATH、よければ None。DB が落ちていれば例外。"""
        sub = sub_for(token)
        if sub is None:
            return LOGIN_PATH
        return CONSENT_PATH if consented(sub) is None else None

    def unavailable() -> HTMLResponse:
        return _html(message_page("開けませんでした", "しばらくしてから、もう一度開いてください。", (APP_PATH, "開き直す")),
                     status=503)

    async def route_for(request: Request) -> str | None | HTMLResponse:
        """where_to を呼ぶ。DB が落ちていれば、503 の画面を返す。"""
        try:
            return await anyio.to_thread.run_sync(where_to, request.cookies.get(SESSION_COOKIE))
        except Exception as e:  # noqa: BLE001
            log.warning("同意を確かめられませんでした（%s）", type(e).__name__)
            return unavailable()

    async def app_page(request: Request) -> Response:
        go = await route_for(request)
        if isinstance(go, Response):
            return go
        if go:
            return RedirectResponse(go, status_code=303, headers=NO_STORE)
        text, csp = page(s)
        return _html(text, csp=csp)

    def consent_html(error: str | None = None, status: int = 200) -> HTMLResponse:
        footer = (f'<p><small>同意しない場合は、ログアウトしてください。記録は作られません。</small></p>'
                  f'<form method="post" action="{LOGOUT_PATH}"><button type="submit" class="sub">ログアウト</button></form>')
        text = signup.consent_page({}, error, action=CONSENT_PATH, button="同意してはじめる",
                                   title="利用規約への同意", footer=footer)
        return _html(text, status=status,
                     csp="default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; "
                         f"form-action 'self' {s.login_domain}")  # ログアウトは Cognito へ転送する

    async def consent_get(request: Request) -> Response:
        go = await route_for(request)
        if isinstance(go, Response):
            return go
        if go != CONSENT_PATH:  # ログインがまだならログインへ、同意済みなら記録のページへ
            return RedirectResponse(go or APP_PATH, status_code=303, headers=NO_STORE)
        return consent_html()

    async def consent_post(request: Request) -> Response:
        if request.headers.get("origin") != s.origin:  # ほかのサイトから押させない
            return _html(message_page("同意できませんでした", "このページのボタンから操作してください。"), status=403)
        sub = await anyio.to_thread.run_sync(sub_for, request.cookies.get(SESSION_COOKIE))
        if sub is None:
            return RedirectResponse(LOGIN_PATH, status_code=303, headers=NO_STORE)
        raw = await signup._read_body(request)
        try:
            form = signup.parse_form(raw) if raw is not None else None
        except (ValueError, UnicodeDecodeError):
            form = None
        if form is None:
            return consent_html("送られた内容を読めませんでした。もう一度お試しください。", status=400)
        if form.get("agree") != "yes":
            return consent_html("同意のチェックを入れてください。", status=400)
        if form.get("terms_version") != signup.TERMS_VERSION:  # 開いている間に規約が変わった
            return consent_html("規約が新しくなりました。読み直してから、もう一度同意してください。", status=409)

        def save() -> None:
            with connect() as conn:
                repository.add_consent(conn, repository.ensure_user_for_sub(conn, sub), signup.TERMS_VERSION)
                conn.commit()
        try:
            await anyio.to_thread.run_sync(save)
        except Exception as e:  # noqa: BLE001
            log.warning("ページでの同意を残せませんでした（%s）", type(e).__name__)
            return consent_html("しばらくしてから、もう一度お試しください。", status=503)
        log.info("ページから同意を受け付けました")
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
            return _html(message_page("ログインできませんでした", "時間がたったか、途中で止まりました。もう一度ログインしてください。",
                                      (LOGIN_PATH, "もう一度ログイン")), status=400)
        try:
            tokens = await anyio.to_thread.run_sync(exchange_code, s, code, saved[1], post)
            token = tokens["access_token"]
        except (OSError, ValueError) as e:
            log.warning("ページのログインに失敗しました（%s）", type(e).__name__)
            return _html(message_page("ログインできませんでした", "しばらくしてから、もう一度ログインしてください。",
                                      (LOGIN_PATH, "もう一度ログイン")), status=502)
        try:
            go = await anyio.to_thread.run_sync(where_to, token)
        except Exception as e:  # noqa: BLE001  DB が落ちているなど
            log.warning("ページのログインで、同意を確かめられませんでした（%s）", type(e).__name__)
            return _html(message_page("ログインできませんでした", "しばらくしてから、もう一度ログインしてください。",
                                      (LOGIN_PATH, "もう一度ログイン")), status=503)
        if go == LOGIN_PATH:  # 取れたばかりのトークンを受け付けない（設定の食い違いなど）。回さずに止める
            log.warning("ページのログインで、トークンを受け付けませんでした")
            resp = _html(message_page("ログインできませんでした", "しばらくしてから、もう一度ログインしてください。",
                                      (LOGIN_PATH, "もう一度ログイン")), status=502)
        else:  # 同意がまだの人は、同意画面へ（Cookie は入れておく。同意するまで記録は見えない）
            resp = RedirectResponse(go or APP_PATH, status_code=303, headers=NO_STORE)
            _set_cookie(resp, SESSION_COOKIE, token, max(60, min(int(tokens.get("expires_in", 3600)), 24 * 3600)))
        _clear_cookie(resp, LOGIN_COOKIE)
        return resp

    async def logout(request: Request) -> Response:
        if request.headers.get("origin") != s.origin:  # ほかのサイトから押させない
            return _html(message_page("ログアウトできませんでした", "このページのボタンから操作してください。"), status=403)
        resp = RedirectResponse(logout_url(s), status_code=303, headers=NO_STORE)
        _clear_cookie(resp, SESSION_COOKIE)
        return resp

    async def signed_out(request: Request) -> Response:  # noqa: ARG001
        return _html(message_page("ログアウトしました", "またご利用ください。", (LOGIN_PATH, "もう一度ログイン")))

    async def api_summary(request: Request) -> Response:
        headers = {**BASE_HEADERS, **NO_STORE, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}
        user_id = await anyio.to_thread.run_sync(user_for, request.cookies.get(SESSION_COOKIE))
        if user_id is None:
            return JSONResponse({"error": "ログインしてください"}, status_code=401, headers=headers)
        period = request.query_params.get("period", "month")
        if period not in PERIODS:
            return JSONResponse({"error": "期間が違います"}, status_code=400, headers=headers)

        def load() -> bytes:
            with connect() as conn:
                data = page_data(conn, user_id, period)
            data["analysis_enabled"] = analyzer is not None
            return json.dumps(data, default=_json_default, ensure_ascii=False).encode()
        try:
            body = await anyio.to_thread.run_sync(load)
        except Exception as e:  # noqa: BLE001
            log.warning("記録を読めませんでした（%s）", type(e).__name__)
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

        def run() -> str:
            with connect() as conn:
                data = page_data(conn, user_id, period)
            return analyzer.analyze(user_id, data)
        try:
            text = await anyio.to_thread.run_sync(run)
        except AnalysisError as e:
            return JSONResponse({"error": str(e)}, status_code=e.status, headers=headers)
        except Exception as e:  # noqa: BLE001  中身はログに出さない
            log.warning("分析できませんでした（%s）", type(e).__name__)
            return JSONResponse({"error": "分析できませんでした。しばらくしてから、もう一度押してください"},
                                status_code=503, headers=headers)
        return JSONResponse({"text": text, "model": analyzer.s.model_id}, headers=headers)

    found = [
        (APP_PATH, ["GET"], app_page),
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
