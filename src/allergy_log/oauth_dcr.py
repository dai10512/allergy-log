"""claude.ai に URL を貼るだけで繋がるようにする：動的クライアント登録（DCR, RFC 7591）の窓口。

Cognito は DCR に対応していないので、このサーバーが次の2つを出す（ログインとトークンは Cognito。入口は signup.py の同意画面）。
- /.well-known/oauth-authorization-server（RFC 8414）：Cognito のログイン・トークンの場所と、下の登録口を知らせる
- /register：どの登録にも、シークレットのない共通のアプリクライアント（Cognito の public client）の ID を返す

共通のクライアントにしてよい理由：守りたいのは「ログインした本人の記録だけを読み書きできること」で、
それはアクセストークンの sub（users.cognito_sub）で絞っている。クライアントには秘密を持たせず、PKCE（S256）で守る。
戻り先（redirect_uri）は、決めたもの（既定は claude.ai）だけを受け付ける。Cognito 側のコールバック URL も同じにする。
PKCE は claude.ai が使う。Cognito 側が public client に PKCE を必須にするかは未確認（メタデータで S256 を知らせるだけ）。

COGNITO_PUBLIC_CLIENT_ID がなければ、この窓口は出さない（これまでどおり、Client ID とシークレットを手で入れる）。
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from .auth import CLIENT_ID_RE, CognitoSettings, check_url

METADATA_PATH = "/.well-known/oauth-authorization-server"
REGISTER_PATH = "/register"
DEFAULT_REDIRECT_URIS = ("https://claude.ai/api/mcp/auth_callback",)
MAX_BODY = 16 * 1024      # 登録の本文の上限（バイト）
MAX_CLIENT_NAME = 100     # 返すときに切り詰める
GRANT_TYPES = ("authorization_code", "refresh_token")


@dataclass(frozen=True)
class DcrSettings:
    public_client_id: str            # Cognito のシークレットなしのアプリクライアント
    login_domain: str                # https://<名前>.auth.<region>.amazoncognito.com
    issuer: str                      # 認可サーバーとして名乗る URL（この MCP サーバーの origin。末尾に /）
    redirect_uris: tuple[str, ...]   # 受け付ける戻り先
    scope: str                       # このサーバー用のスコープ

    @property
    def registration_endpoint(self) -> str:
        return self.issuer.rstrip("/") + REGISTER_PATH

    def metadata(self) -> dict:
        return {
            "issuer": self.issuer,
            # ログインの入口とトークンは、このサーバーを通す（同意画面と、新しい人の登録。signup.py）。中で Cognito に渡す
            "authorization_endpoint": self.issuer.rstrip("/") + "/authorize",
            "token_endpoint": self.issuer.rstrip("/") + "/token",
            "revocation_endpoint": f"{self.login_domain}/oauth2/revoke",
            "registration_endpoint": self.registration_endpoint,
            "response_types_supported": ["code"],
            "grant_types_supported": list(GRANT_TYPES),
            "code_challenge_methods_supported": ["S256"],
            # none は DCR で返す共通のクライアント。シークレットつきのクライアントを手で入れる道も残すので、その方式も並べる
            "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"],
            "scopes_supported": ["openid", self.scope],
        }


def parse_dcr_settings(env: Mapping[str, str], cs: CognitoSettings) -> DcrSettings | None:
    """.env から読む。COGNITO_PUBLIC_CLIENT_ID がなければ None（DCR を出さない）。足りない・おかしければ起動しない。"""
    client_id = (env.get("COGNITO_PUBLIC_CLIENT_ID") or "").strip()
    if not client_id:
        return None
    if not CLIENT_ID_RE.match(client_id):
        raise SystemExit(f"COGNITO_PUBLIC_CLIENT_ID はアプリクライアント ID（英小文字と数字）: {client_id}")
    if client_id not in cs.client_ids:
        raise SystemExit("COGNITO_PUBLIC_CLIENT_ID を COGNITO_CLIENT_IDS にも入れる（そのトークンを受け付けるため）")

    domain_text = (env.get("COGNITO_LOGIN_DOMAIN") or "").strip()
    if not domain_text:
        raise SystemExit("COGNITO_PUBLIC_CLIENT_ID を使うときは COGNITO_LOGIN_DOMAIN（Cognito のログインのドメイン）も要ります")
    domain = check_url("COGNITO_LOGIN_DOMAIN", domain_text)
    if urlsplit(domain).path:
        raise SystemExit(f"COGNITO_LOGIN_DOMAIN にパスを付けない（例: https://<名前>.auth.<region>.amazoncognito.com）: {domain}")

    raw = (env.get("MCP_REDIRECT_URIS") or "").strip()
    uris = tuple(u.strip() for u in raw.split(",") if u.strip()) if raw else DEFAULT_REDIRECT_URIS
    for u in uris:
        check_url("MCP_REDIRECT_URIS", u)

    parts = urlsplit(cs.resource_url)
    issuer = f"{parts.scheme}://{parts.netloc}/"
    return DcrSettings(public_client_id=client_id, login_domain=domain, issuer=issuer,
                       redirect_uris=uris, scope=cs.scope)


def _error(code: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": code, "error_description": description}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def register_response(body: object, s: DcrSettings, now: int) -> tuple[int, dict]:
    """登録の要求（JSON を読んだもの）から、(状態コード, 返す JSON)。どの登録にも同じ client_id を返す。"""
    if not isinstance(body, dict):
        return 400, {"error": "invalid_client_metadata", "error_description": "本文は JSON のオブジェクト"}
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        return 400, {"error": "invalid_redirect_uri", "error_description": "redirect_uris（文字列の配列）が要ります"}
    if any(u not in s.redirect_uris for u in uris):
        return 400, {"error": "invalid_redirect_uri", "error_description": "この戻り先は受け付けていません"}
    grants = body.get("grant_types", ["authorization_code"])
    if not isinstance(grants, list) or not all(isinstance(g, str) and g in GRANT_TYPES for g in grants):
        return 400, {"error": "invalid_client_metadata", "error_description": "grant_types は authorization_code と refresh_token だけ"}
    responses = body.get("response_types", ["code"])
    if responses != ["code"]:
        return 400, {"error": "invalid_client_metadata", "error_description": "response_types は code だけ"}

    out = {
        "client_id": s.public_client_id,
        "client_id_issued_at": now,
        # シークレットは出さない。クライアントが別の方式を求めても、none（PKCE）に置き換える（RFC 7591 §3.2.1）
        "token_endpoint_auth_method": "none",
        "redirect_uris": uris,
        "grant_types": list(GRANT_TYPES),
        "response_types": ["code"],
        "scope": f"openid {s.scope}",
    }
    name = body.get("client_name")
    if isinstance(name, str) and name.strip():
        out["client_name"] = name.strip()[:MAX_CLIENT_NAME]
    return 201, out


def routes(s: DcrSettings):
    """(パス, 方式, 関数) の並びを返す。"""
    async def metadata(request: Request) -> JSONResponse:  # noqa: ARG001
        return JSONResponse(s.metadata(), headers={"Cache-Control": "public, max-age=300"})

    async def register(request: Request) -> JSONResponse:
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
            return _error("invalid_client_metadata", "本文が大きすぎます", 413)
        raw = b""
        async for chunk in request.stream():  # Content-Length がない（chunked）ときも、上限を超えたら読むのをやめる
            raw += chunk
            if len(raw) > MAX_BODY:
                return _error("invalid_client_metadata", "本文が大きすぎます", 413)
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return _error("invalid_client_metadata", "本文は JSON")
        status, out = register_response(body, s, int(time.time()))
        return JSONResponse(out, status_code=status, headers={"Cache-Control": "no-store"})

    return [(METADATA_PATH, ["GET"], metadata), (REGISTER_PATH, ["POST"], register)]
