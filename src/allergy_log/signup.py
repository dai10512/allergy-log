"""新しい人の登録と、利用規約・プライバシーポリシーへの同意（ログインの入口）。

DCR の窓口があるとき（oauth_dcr.py）、claude.ai のログインは次の順に進む（メタデータの authorization_endpoint・token_endpoint がここを指す）。
1. GET /authorize：同意画面を出す。claude.ai が付けてきた値（client_id・redirect_uri・PKCE など）を先に確かめる
   画面は2欄：上「登録済みの方」（チェックなしの「Google でログイン」。mode=login で POST /authorize に送る）、
   下「はじめての方」（同意の説明・チェック・「同意して Google でログイン」）
2. POST /authorize：
   - mode=login（登録済みの方）：同意は求めず、pending_consents にも何も書かずに、そのまま Cognito に送る。
     今の版に同意済みかは、4 の /token で確かめる（未同意なら、トークンを返さない）
   - それ以外（はじめての方）：「同意して Google でログイン」。この手続きの code_challenge（PKCE）を pending_consents に残し、
   Cognito の /oauth2/authorize に送る。identity_provider=Google を足して、Cognito の「Google でログイン」の画面を飛ばす
3. Google でログイン → Cognito が claude.ai に戻す（コールバックは claude.ai のまま）
4. POST /token：claude.ai がトークンを取る。本文をそのまま Cognito に渡す。認可コードのときは、返ってきたアクセストークンの sub と、
   code_verifier から出し直した code_challenge で、2 の同意と結び付ける（Cognito が code_verifier を確かめたあとなので、
   同意した手続きと同じものだと分かる）。初めての人なら users を作り、consents に同意を書く。
   結び付かなければトークンを返さない（リフレッシュトークンを取り消してから invalid_grant）
更新（refresh_token）のときは、今の版に同意済みかを確かめ、未同意なら更新トークンを取り消して invalid_grant。
DB などが一時的に落ちたときは、更新トークンを取り消さずに temporarily_unavailable（503）。

メールとパスワードでの登録・ログインは、どこにもない（Cognito のユーザープールは Google だけ。infra/cognito）。
トークン・認可コード・code_verifier はログに出さない。
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode

import anyio
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import repository
from .oauth_dcr import DcrSettings

log = logging.getLogger(__name__)

TERMS_VERSION = "2026-12-29"   # 利用規約・プライバシーポリシーの版。中身を変えたら上げる（全員にもう一度同意してもらう）
AUTHORIZE_PATH = "/authorize"
TOKEN_PATH = "/token"
TERMS_PATH = "/terms"
PRIVACY_PATH = "/privacy"
IDENTITY_PROVIDER = "Google"
AUTHORIZE_PARAMS = frozenset({"response_type", "client_id", "redirect_uri", "state", "code_challenge",
                              "code_challenge_method", "scope", "resource"})
PENDING_MINUTES = 15           # 同意してから、トークンを取るまでの猶予
MAX_FORM = 16 * 1024           # /authorize・/token の本文の上限（バイト）
MAX_PARAM = 2048               # 値1つの長さの上限
MAX_PARAMS = 20
COGNITO_TIMEOUT = 10
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")        # S256 の code_challenge（SHA-256 を base64url、= なし）
VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")   # RFC 7636 の code_verifier
PAGES_DIR = Path(__file__).parent / "pages"
NO_STORE = {"Cache-Control": "no-store"}
# 同意画面をほかのサイトの枠に入れさせない（押させる細工を防ぐ）。スクリプトは使わない
PAGE_HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; "
                                           "base-uri 'none'",
                "X-Frame-Options": "DENY",
                # no-referrer にすると、ブラウザは同じサイトへの POST でも Origin を null にする（Fetch の仕様）ので same-origin
                "Referrer-Policy": "same-origin"}


def challenge_of(verifier: str) -> str:
    """code_verifier から S256 の code_challenge を出す（RFC 7636 §4.2）。"""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def parse_form(raw: bytes) -> dict[str, str]:
    """application/x-www-form-urlencoded を読む。同じ名前が2つ・多すぎる・長すぎるなら ValueError。"""
    pairs = parse_qsl(raw.decode("utf-8"), keep_blank_values=True)
    return unique_params(pairs)


def unique_params(pairs) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"{k} が2つあります")
        if len(k) > 100 or len(v) > MAX_PARAM:
            raise ValueError("値が長すぎます")
        out[k] = v
    if len(out) > MAX_PARAMS:
        raise ValueError("値が多すぎます")
    return out


def check_authorize(params: Mapping[str, str], s: DcrSettings) -> dict[str, str]:
    """ログインの入口に来た値を確かめ、Cognito に渡す値を返す。だめなら ValueError（画面に出す文）。

    戻り先（redirect_uri）がおかしいときも、そこへは送らない（どこへでも飛ばせる入口にしない）。
    決まった名前（AUTHORIZE_PARAMS）だけを残し、ほかは捨てる（identity_provider はこちらで Google に決める。
    agree などを混ぜたリンクで同意画面を壊させない・想定外の値を Cognito に渡さない）。
    """
    out = {k: v for k, v in params.items() if k in AUTHORIZE_PARAMS}
    if out.get("response_type") != "code":
        raise ValueError("response_type は code だけ受け付けます")
    if out.get("client_id") != s.public_client_id:
        raise ValueError("知らないクライアントです")
    if out.get("redirect_uri") not in s.redirect_uris:
        raise ValueError("この戻り先は受け付けていません")
    if out.get("code_challenge_method") != "S256" or not CHALLENGE_RE.match(out.get("code_challenge", "")):
        raise ValueError("PKCE（S256）の code_challenge が要ります")
    scopes = set(out.get("scope", "").split())
    if not scopes <= {"openid", s.scope}:
        raise ValueError("知らないスコープがあります")
    return out


def cognito_authorize_url(params: Mapping[str, str], s: DcrSettings) -> str:
    return f"{s.login_domain}/oauth2/authorize?{urlencode({**params, 'identity_provider': IDENTITY_PROVIDER})}"


def complete_login(conn, sub: str, challenge: str | None, version: str = TERMS_VERSION) -> bool:
    """トークンを取った人（sub）と、同意画面での同意（challenge）を結び付ける。結び付いたら True（コミットまでする）。

    すでに version に同意している人は、同意の行がなくても通す（残っていれば片付ける）。
    初めての人・前の版にしか同意していない人は、この手続きの同意（PENDING_MINUTES 以内）がなければ False（何も書かない）。
    """
    if repository.consented_user_id(conn, sub, version) is not None:
        if challenge:
            repository.take_pending_consent(conn, challenge, PENDING_MINUTES)
        conn.commit()
        return True
    agreed = repository.take_pending_consent(conn, challenge, PENDING_MINUTES) if challenge else None
    if agreed != version:
        conn.rollback()
        return False
    user_id = repository.ensure_user_for_sub(conn, sub)
    repository.add_consent(conn, user_id, version)
    conn.commit()
    return True


# ログインした人の状態（account_state・finish_login の戻り値）
OK = "ok"                    # 今の版に同意済み
RECONSENT = "reconsent"      # 登録済みだが、前の版にしか同意していない（規約を改めたあと）
UNREGISTERED = "unregistered"  # users にいない（未登録・退会済み）


def account_state(conn, sub: str, version: str = TERMS_VERSION) -> str:
    """sub の人の状態（OK・RECONSENT・UNREGISTERED）。claude.ai の入口と記録のページで、同じ決め方にする。"""
    if repository.consented_user_id(conn, sub, version) is not None:
        return OK
    return RECONSENT if repository.user_id_for_cognito_sub(conn, sub) is not None else UNREGISTERED


def finish_login(conn, sub: str, challenge: str | None, version: str = TERMS_VERSION) -> str:
    """ログインを締める。新規登録の同意（challenge）があれば登録して OK。なければ今の状態を返す。

    アカウントを作るのは、ここ（complete_login）だけ。ログインの前に同意した人しか登録しない。
    """
    if complete_login(conn, sub, challenge, version):
        return OK
    return account_state(conn, sub, version)


def delete_unregistered_login(delete_login: Callable[[str], None] | None, claims: Mapping) -> None:
    """未登録の人が Google でログインしたときにできた Cognito のユーザーを消す（同意していない人のメールを残さない）。

    Cognito には、Google での登録を前もって断る仕組みがないので、できた直後に消す。失敗してもログに型だけ出して続ける。
    """
    login_name = claims.get("username")  # Cognito のユーザー名（ログには出さない）
    if delete_login is None or not isinstance(login_name, str) or not login_name:
        log.warning("未登録の人の Cognito のユーザーを消せません（消す仕組みかユーザー名がない）")
        return
    try:
        delete_login(login_name)
        log.info("未登録の人の Cognito のユーザーを消しました")
    except Exception as e:  # noqa: BLE001
        log.warning("未登録の人の Cognito のユーザーを消せませんでした（%s）", type(e).__name__)


# ---- 画面 ----

# ロゴ（記録帳の中に、体調の波と天気）。原因を花粉などに決めつけないよう、植物は使わない
_LOGO_PATHS = ('<rect width="64" height="64" rx="16" fill="#1a7f86"/>'
               '<rect x="13" y="12" width="38" height="40" rx="6" fill="#fff"/>'
               '<path d="M19 38h6l3-6 5 11 4-8 3 3h5" fill="none" stroke="#1a7f86" stroke-width="3" '
               'stroke-linecap="round" stroke-linejoin="round"/>'
               '<circle cx="42" cy="22" r="5" fill="#f2b33d"/>'
               '<path d="M19 22h12" stroke="#a8c4c7" stroke-width="2.4" stroke-linecap="round"/>')
LOGO_SVG = f'<svg class="logo" viewBox="0 0 64 64" aria-hidden="true">{_LOGO_PATHS}</svg>'
# タブのアイコン。CSP に img-src data: が要る
FAVICON = "data:image/svg+xml," + quote(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">{_LOGO_PATHS}</svg>')

_STYLE = """
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Hiragino Sans",sans-serif;line-height:1.7;color:#1f2328;background:#fff;margin:0}
main{max-width:640px;margin:0 auto;padding:24px 16px}h1{font-size:1.4rem;line-height:1.4}h2{font-size:1.1rem;margin-top:1.6em}
.box{border:1px solid #d0d7de;border-radius:8px;padding:12px 16px;background:#f6f8fa}
.err{border:1px solid #cf222e;border-radius:8px;padding:8px 12px;color:#cf222e}
label{display:block;margin:16px 0}
button{font-size:1rem;font-weight:600;padding:12px 20px;border-radius:8px;border:0;background:#1a7f86;color:#fff;width:100%;cursor:pointer}
button:hover{background:#156a70}
button.sub{background:transparent;color:#1a7f86;border:1px solid #1a7f86;margin-top:8px}
button.sub:hover{background:#f3f9fa}
a:focus-visible,input:focus-visible,button:focus-visible{outline:3px solid #f2b33d;outline-offset:2px}
a{color:#0969da}small{color:#59636e}
.top{display:flex;color:inherit;text-decoration:none;align-items:center;gap:8px;font-weight:700;font-size:1.05rem;margin-bottom:8px}.top .logo{width:28px;height:28px}
.split{display:flex;min-height:100vh;min-height:100dvh}
.brand{flex:0 0 44%;position:sticky;top:0;height:100vh;height:100dvh;align-self:flex-start;background:linear-gradient(160deg,#1a7f86,#0f5a60);color:#fff;display:flex;align-items:center;justify-content:center;padding:48px}
.brand-in{max-width:360px}.brand .logo{width:88px;height:88px;border-radius:22px;box-shadow:0 8px 24px rgba(0,0,0,.18)}
.brand .name{font-size:2rem;font-weight:700;margin:20px 0 4px;letter-spacing:.02em}
.brand .tag{font-size:1.05rem;margin:0 0 24px;opacity:.95}
.brand ul{margin:0;padding:0;list-style:none}.brand li{padding:6px 0 6px 24px;position:relative}
.brand li::before{content:"";position:absolute;left:4px;top:15px;width:8px;height:8px;border-radius:50%;background:#f2b33d}
.split main{flex:1;display:flex;flex-direction:column;justify-content:center;max-width:none;margin:0;padding:48px 24px}
.form{width:100%;max-width:440px;margin:0 auto}
.section{margin-top:24px}.section h2{font-size:.95rem;color:#59636e;margin:0 0 8px;font-weight:600}
.section+.section{border-top:1px solid #d0d7de;padding-top:24px}
.links{margin-top:32px;text-align:center}
@media (max-width:820px){
.split{flex-direction:column;min-height:0}
.brand{flex:none;position:static;height:auto;padding:28px 20px 24px;justify-content:flex-start}
.brand-in{display:grid;grid-template-columns:auto 1fr;column-gap:14px;align-items:center;max-width:none}
.brand .logo{width:52px;height:52px;border-radius:14px;grid-row:span 2}
.brand .name{font-size:1.4rem;margin:0}.brand .tag{font-size:.9rem;margin:0}.brand ul{display:none}
.split main{padding:24px 16px 32px;justify-content:flex-start}
}
@media (prefers-color-scheme: dark){body{background:#0d1117;color:#e6edf3}.err{color:#ff7b72;border-color:#ff7b72}.box{background:#161b22;border-color:#30363d}
a{color:#4493f8}small,.section h2{color:#9198a1}.section+.section{border-color:#30363d}
button.sub{color:#5cc3ca;border-color:#5cc3ca}button.sub:hover{background:#12262a}}
"""

BRAND_PANEL = f"""<div class="brand"><div class="brand-in">{LOGO_SVG}
<p class="name">allergy-log</p>
<p class="tag">その日の体調を、天気と並べて記録する</p>
<ul><li>Claude に話すだけで、症状を記録</li><li>気温・湿度・風・PM2.5 を自動で添える</li><li>原因を決めつけず、傾向を見返す</li></ul>
</div></div>"""


def _page(title: str, body: str, brand: bool = False) -> str:
    """画面の枠。brand=True は、片側にロゴの面、もう片側にフォームを置く（スマホでは上下に積む）。"""
    if brand:
        inner = f'<div class="split">{BRAND_PANEL}<main><div class="form">{body}</div></main></div>'
    else:
        inner = f'<main><a class="top" href="/app/welcome">{LOGO_SVG}<span>allergy-log</span></a>{body}</main>'
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{html.escape(title)}</title>
<link rel="icon" href="{FAVICON}">
<style>{_STYLE}</style></head><body>{inner}</body></html>"""


LOGIN_FOOTER = "<p><small>同意しない場合は、この画面を閉じてください。何も登録されません。</small></p>"


def consent_page(params: Mapping[str, str], error: str | None = None, action: str = AUTHORIZE_PATH,
                 button: str = "同意して Google でログイン", title: str = "allergy-log にログイン",
                 footer: str = LOGIN_FOOTER, login_section: bool = False) -> str:
    """同意画面。claude.ai からの入口（POST /authorize）と、記録のページ（POST /app/consent）で使う。
    footer は HTML のまま入れる（呼び出し側の決まった文だけを渡す）。
    login_section=True（claude.ai の入口だけ）は、上に「登録済みの方」（チェックなしのログイン）の欄を足し、下を「はじめての方」にする。"""
    hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in params.items())
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    login = f"""<div class="section"><h2>登録済みの方</h2>
<form method="post" action="{html.escape(action)}">
{hidden}<input type="hidden" name="mode" value="login">
<button type="submit">Google でログイン</button>
</form>
<p><small>はじめての方と、規約が新しくなったあとの方は、下で同意してから進んでください（同意していないと、Claude での接続に失敗します）。</small></p></div>
<div class="section"><h2>はじめての方</h2>""" if login_section else ""
    end = "</div>" if login_section else ""
    return _page(title, f"""
<h1>{html.escape(title)}</h1>
{err}
{login}<p>アレルギーなどの体調の不調を記録し、天気と並べて見るためのサービスです。はじめに、次のことに同意してください。</p>
<div class="box"><ul>
<li>症状の記録（健康に関する情報）と、住まい・記録した場所（市区町村か、その中の地名まで。番地は預かりません）を預かります。</li>
<li>記録は、あなたが使う Claude（claude.ai）から読み書きし、このサービスの記録のページでも見られます。Claude に渡った内容は Anthropic の規約に従って扱われます。</li>
<li>記録のページの「AI に聞く」で質問したときだけ、質問と、答えるのに要る記録（症状の段階・日付と時刻・天気・花粉）を Amazon Bedrock（AWS）の Claude に渡します。メモ・薬・場所は渡しません。</li>
<li>ログインは Google アカウントだけです。メールアドレスとパスワードの登録はありません。</li>
<li>記録はいつでも書き出し・削除でき、退会すると記録とアカウントを消します。</li>
<li>医療の診断や助言ではありません。</li>
</ul></div>
<p>くわしくは <a href="{TERMS_PATH}" target="_blank" rel="noopener">利用規約<small>（別タブで開きます）</small></a> と
<a href="{PRIVACY_PATH}" target="_blank" rel="noopener">プライバシーポリシー<small>（別タブで開きます）</small></a>（{TERMS_VERSION} 版）をご覧ください。</p>
<form method="post" action="{html.escape(action)}">
{hidden}<input type="hidden" name="terms_version" value="{TERMS_VERSION}">
<label><input type="checkbox" name="agree" value="yes" required> 利用規約とプライバシーポリシーに同意し、健康に関する情報を預けることに同意します</label>
<button type="submit">{html.escape(button)}</button>
</form>{end}
{footer}""", brand=True)


def error_page(message: str) -> str:
    return _page("ログインできません", f"<h1>ログインできません</h1><p class=\"err\" role=\"alert\">{html.escape(message)}</p>"
                 "<p>claude.ai のコネクタの設定から、もう一度つなぎ直してください。</p>", brand=True)


def document_page(name: str) -> str:
    """pages/<name>.html（本文だけ）を、画面の枠に入れる。"""
    body = (PAGES_DIR / f"{name}.html").read_text(encoding="utf-8")
    title = {"terms": "利用規約", "privacy": "プライバシーポリシー"}[name]
    return _page(f"{title}（allergy-log）", body.replace("{TERMS_VERSION}", TERMS_VERSION))


# ---- Cognito との通信 ----

def post_cognito(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes, str]:
    """Cognito に本文をそのまま送り、(状態コード, 本文, Content-Type)。繋がらなければ OSError。"""
    req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=COGNITO_TIMEOUT) as res:
            return res.status, res.read(MAX_FORM * 4), res.headers.get("Content-Type", "application/json")
    except urllib.error.HTTPError as e:  # 400 など。Cognito の誤りの JSON をそのまま返す
        with e:
            return e.code, e.read(MAX_FORM), e.headers.get("Content-Type", "application/json")


async def _read_body(request: Request) -> bytes | None:
    """本文を MAX_FORM まで読む。超えたら None。"""
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > MAX_FORM):
        return None
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_FORM:
            return None
    return raw


def _oauth_error(code: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": code, "error_description": description}, status_code=status, headers=NO_STORE)


def routes(s: DcrSettings, decode: Callable[[str], Mapping], connect: Callable[[], object],
           post: Callable[[str, bytes, Mapping[str, str]], tuple[int, bytes, str]] | None = None,
           delete_login: Callable[[str], None] | None = None):
    """(パス, 方式, 関数) の並びを返す。decode はアクセストークンを確かめて中身を返す関数（CognitoTokenVerifier.decode）。
    delete_login（account.cognito_deleter）は、未登録の人の Cognito のユーザーを消すのに使う。"""
    origin = s.issuer.rstrip("/")
    post = post or post_cognito

    def html_response(text: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(text, status_code=status, headers={**PAGE_HEADERS, **NO_STORE})

    async def authorize_get(request: Request) -> Response:
        try:
            params = check_authorize(unique_params(request.query_params.multi_items()), s)
        except ValueError as e:
            return html_response(error_page(str(e)), 400)
        return html_response(consent_page(params, login_section=True))

    async def authorize_post(request: Request) -> Response:
        sent_from = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if (sent_from is not None and sent_from != origin) or site in ("cross-site", "same-site"):  # ほかのサイトから送らせた同意は受け付けない
            return html_response(error_page("この画面から送られていません"), 403)
        raw = await _read_body(request)
        try:
            if raw is None:
                raise ValueError("送られた値が大きすぎます")
            form = parse_form(raw)
            agree, version = form.pop("agree", ""), form.pop("terms_version", "")
            login_only = form.pop("mode", "") == "login"  # 登録済みの方：同意は求めず、何も書かずに Cognito へ
            params = check_authorize(form, s)
        except (ValueError, UnicodeDecodeError) as e:
            return html_response(error_page(str(e) if isinstance(e, ValueError) else "送られた値を読めません"), 400)
        if login_only:
            return RedirectResponse(cognito_authorize_url(params, s), status_code=303, headers=NO_STORE)
        if version != TERMS_VERSION:
            return html_response(consent_page(params, "規約が新しくなりました。読み直してから同意してください", login_section=True), 400)
        if agree != "yes":
            return html_response(consent_page(params, "同意のチェックを入れてください", login_section=True), 400)

        def save() -> None:
            with connect() as conn:
                repository.add_pending_consent(conn, params["code_challenge"], TERMS_VERSION, PENDING_MINUTES)
                conn.commit()
        try:
            await anyio.to_thread.run_sync(save)
        except Exception as e:  # noqa: BLE001  画面には DB の文を出さない（ログには原因を残す）
            log.warning("同意を残せませんでした（%s）", type(e).__name__, exc_info=True)
            return html_response(error_page("いまログインできません。少し待ってからやり直してください"), 503)
        return RedirectResponse(cognito_authorize_url(params, s), status_code=303, headers=NO_STORE)

    async def token(request: Request) -> Response:
        raw = await _read_body(request)
        if raw is None:
            return _oauth_error("invalid_request", "本文が大きすぎます", 413)
        try:
            form = parse_form(raw)
        except (ValueError, UnicodeDecodeError):
            return _oauth_error("invalid_request", "本文を読めません")
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if request.headers.get("authorization"):  # シークレットつきのクライアント（Basic）も、そのまま渡す
            headers["Authorization"] = request.headers["authorization"]
        try:
            status, body, ctype = await anyio.to_thread.run_sync(post, f"{s.login_domain}/oauth2/token", raw, headers)
        except OSError as e:
            log.warning("Cognito のトークンの窓口に繋がりません（%s）", type(e).__name__)
            return _oauth_error("temporarily_unavailable", "ログインの仕組みに繋がりません", 502)
        passthrough = Response(body, status_code=status, media_type=ctype, headers=NO_STORE)
        grant = form.get("grant_type")
        if grant not in ("authorization_code", "refresh_token") or status != 200:
            return passthrough

        verifier = form.get("code_verifier", "")
        challenge = challenge_of(verifier) if VERIFIER_RE.match(verifier) else None
        data: dict = {}
        claims: Mapping = {}

        def link() -> str:
            # 認可コード：同意と結び付けて登録する（finish_login）。更新：今の版に同意済みかだけ見る（版を上げたあと、
            # 古い同意のままトークンを更新させず、invalid_grant で claude.ai に同意画面からやり直させる）
            # finish_login はコミットまで終えるので、このあと応答が届かなくても users・consents は残る（次のログインで通るだけで害はない）
            nonlocal data, claims, at_db
            data = json.loads(body)
            claims = decode(data["access_token"])
            at_db = True  # ここから先の失敗は、DB が落ちているなど一時的なもの
            with connect() as conn:
                if grant == "refresh_token":
                    return account_state(conn, claims["sub"])
                return finish_login(conn, claims["sub"], challenge)
        at_db = False
        try:
            account = await anyio.to_thread.run_sync(link)
        except Exception as e:  # noqa: BLE001  トークンや DB の文は出さない
            log.warning("ログインした人を確かめられませんでした（%s）", type(e).__name__)
            if grant == "refresh_token":  # 一時的な失敗で、同意済みの人の更新トークンを失わせない
                return _oauth_error("temporarily_unavailable", "いまログインを確かめられません", 503)
            account = None  # 認可コードは使い切ったので、取れたトークンは取り消して、やり直してもらう
        if account == OK:
            return passthrough
        if account == UNREGISTERED and grant == "authorization_code":  # 同意の前にできた Cognito のユーザーを残さない
            await anyio.to_thread.run_sync(delete_unregistered_login, delete_login, claims)
        refresh = data.get("refresh_token") if isinstance(data, dict) else None
        if not isinstance(refresh, str):  # 更新のときは、新しい更新トークンが返らないことがある
            refresh = form.get("refresh_token")
        if isinstance(refresh, str) and form.get("client_id"):  # 渡さないトークンは、使えないように取り消す（失敗しても続ける）
            try:
                await anyio.to_thread.run_sync(post, f"{s.login_domain}/oauth2/revoke",
                                               urlencode({"token": refresh, "client_id": form["client_id"]}).encode(),
                                               dict(headers))
            except OSError:
                pass
        if account is None and at_db:
            return _oauth_error("temporarily_unavailable", "いまログインを確かめられません。しばらくしてから、つなぎ直してください", 503)
        log.warning("同意と結び付かないログインを断りました")
        return _oauth_error("invalid_grant", "利用規約・プライバシーポリシーへの同意を確かめられませんでした。"
                            "もう一度つなぎ直し、同意画面で同意してください")

    async def terms(request: Request) -> Response:  # noqa: ARG001
        return HTMLResponse(document_page("terms"), headers={**PAGE_HEADERS, "Cache-Control": "public, max-age=300"})

    async def privacy(request: Request) -> Response:  # noqa: ARG001
        return HTMLResponse(document_page("privacy"), headers={**PAGE_HEADERS, "Cache-Control": "public, max-age=300"})

    return [(AUTHORIZE_PATH, ["GET"], authorize_get), (AUTHORIZE_PATH, ["POST"], authorize_post),
            (TOKEN_PATH, ["POST"], token), (TERMS_PATH, ["GET"], terms), (PRIVACY_PATH, ["GET"], privacy)]
