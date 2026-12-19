"""MCP の HTTP の認証（段階4）：Amazon Cognito が出したアクセストークン（JWT）を確かめる。

ログインは Cognito のマネージドログインから Google で行う（Cognito のユーザープールに Google を外部の IdP として足す）。
claude.ai などの MCP クライアントは、/.well-known/oauth-protected-resource で Cognito の場所を知り、
Cognito でログインしてアクセストークンを取り、`Authorization: Bearer <トークン>` で送ってくる。

このサーバーはリソースサーバーとしてトークンを確かめるだけ（トークンは出さない）。確かめること：
- 署名：Cognito の公開鍵（JWKS）で RS256。ほかの方式（none・HS256 など）は受け付けない
- iss：このユーザープール。exp：切れていない
- token_use = access（ID トークンは受け付けない）
- client_id：.env に書いたアプリクライアントのどれか
- scope：.env の COGNITO_SCOPE（このサーバー用のスコープ）を含む → SDK の required_scopes で確かめる
- sub：users.cognito_sub に登録した人だけ。知らない人（Google でログインできても、登録していない人）は断る
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

import anyio
import jwt

from mcp.server.auth.provider import AccessToken

log = logging.getLogger(__name__)

ALGORITHMS = ["RS256"]  # Cognito の署名はこれだけ
LEEWAY_SECONDS = 30     # 時計のずれを、これだけ許す
REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
POOL_ID_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d_[0-9A-Za-z]+$")
CLIENT_ID_RE = re.compile(r"^[0-9a-z]{20,128}$")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")


@dataclass(frozen=True)
class CognitoSettings:
    issuer: str                     # https://cognito-idp.<region>.amazonaws.com/<pool id>
    client_ids: tuple[str, ...]     # 受け付けるアプリクライアント
    scope: str                      # このサーバー用のスコープ（例：allergy-log/mcp）
    resource_url: str               # この MCP サーバーの URL（保護されたリソースのメタデータに載せる）

    @property
    def jwks_url(self) -> str:
        return f"{self.issuer}/.well-known/jwks.json"


def _is_loopback_http(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS


def check_url(name: str, url: str) -> str:
    """https か、手元（127.0.0.1・localhost）の http だけを許す。末尾の / は除く。"""
    url = url.strip().rstrip("/")
    parts = urlsplit(url)
    if not (parts.scheme == "https" or _is_loopback_http(url)) or not parts.hostname:
        raise SystemExit(f"{name} は https の URL（手元の試験だけ http://127.0.0.1）: {url}")
    if parts.query or parts.fragment:
        raise SystemExit(f"{name} に ? や # を付けない: {url}")
    return url


def parse_settings(env: Mapping[str, str], port: int) -> CognitoSettings:
    """.env（環境変数）から Cognito の設定を読む。HTTP で動かすときは必須。足りなければ起動しない。"""
    def need(name: str) -> str:
        value = (env.get(name) or "").strip()
        if not value:
            raise SystemExit(f"HTTP で動かすには .env に {name} が要ります（README の「認証（Cognito）」を参照）")
        return value

    override = (env.get("COGNITO_ISSUER") or "").strip()
    if override:  # 手元の試験で、作り物の発行者を使うときだけ（本番は region と pool から作る）
        issuer = check_url("COGNITO_ISSUER", override)
    else:
        region = need("COGNITO_REGION")
        pool = need("COGNITO_USER_POOL_ID")
        if not REGION_RE.match(region):
            raise SystemExit(f"COGNITO_REGION はリージョン名（例: ap-northeast-1）: {region}")
        if not POOL_ID_RE.match(pool) or not pool.startswith(region + "_"):
            raise SystemExit(f"COGNITO_USER_POOL_ID は <リージョン>_<英数字>（例: {region}_AbCdEf123）: {pool}")
        issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool}"

    client_ids = tuple(c.strip() for c in need("COGNITO_CLIENT_IDS").split(",") if c.strip())
    for c in client_ids:
        if not CLIENT_ID_RE.match(c):
            raise SystemExit(f"COGNITO_CLIENT_IDS はアプリクライアント ID（英小文字と数字）をカンマ区切りで: {c}")
    if not client_ids:
        raise SystemExit("COGNITO_CLIENT_IDS が空です")

    scope = need("COGNITO_SCOPE")
    if any(ch.isspace() for ch in scope):
        raise SystemExit(f"COGNITO_SCOPE は1つだけ（空白を入れない）: {scope}")

    resource = check_url("MCP_PUBLIC_URL", env.get("MCP_PUBLIC_URL") or f"http://127.0.0.1:{port}/mcp")
    return CognitoSettings(issuer=issuer, client_ids=client_ids, scope=scope, resource_url=resource)


def check_claims(claims: Mapping, settings: CognitoSettings) -> str | None:
    """署名・iss・exp を確かめたあとの中身を確かめる。だめなら理由（ログ用。トークンの中身は入れない）。"""
    if claims.get("token_use") != "access":
        return "token_use が access でない"
    if claims.get("client_id") not in settings.client_ids:
        return "知らない client_id"
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        return "sub がない"
    if not isinstance(claims.get("scope", ""), str):
        return "scope の形が違う"
    return None


class CognitoTokenVerifier:
    """SDK の TokenVerifier。確かめられたら AccessToken（claims に users.id）、トークンがだめなら None（→ 401）、DB などの失敗は例外（→ 500）。

    find_user(sub) は、users.cognito_sub が sub の人の id（いなければ None）を返す関数。DB に繋ぐので、別スレッドで呼ぶ。
    signing_key(token) は、トークンの kid に合う公開鍵を返す関数（既定は JWKS を取って覚えておく PyJWKClient）。
    """

    def __init__(self, settings: CognitoSettings, find_user: Callable[[str], int | None],
                 signing_key: Callable[[str], object] | None = None):
        self.settings = settings
        self.find_user = find_user
        if signing_key is None:
            client = jwt.PyJWKClient(settings.jwks_url, cache_keys=True, lifespan=3600, timeout=10)
            signing_key = lambda token: client.get_signing_key_from_jwt(token).key  # noqa: E731
        self.signing_key = signing_key

    def decode(self, token: str) -> dict:
        """署名・方式・iss・exp・中身を確かめる。だめなら jwt.PyJWTError か ValueError。"""
        if jwt.get_unverified_header(token).get("alg") not in ALGORITHMS:
            raise jwt.InvalidAlgorithmError("RS256 でない")
        claims = jwt.decode(
            token, self.signing_key(token), algorithms=ALGORITHMS, issuer=self.settings.issuer,
            leeway=LEEWAY_SECONDS,
            # Cognito のアクセストークンには aud がない（client_id で確かめる）
            options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": False},
        )
        reason = check_claims(claims, self.settings)
        if reason:
            raise ValueError(reason)
        return claims

    async def verify_token(self, token: str) -> AccessToken | None:
        """トークンが不正・期限切れ・未同意なら None（→ 401）。DB や公開鍵の取得の一時的な失敗は、例外のまま上げる。

        BearerAuthBackend は verify_token の例外を捕まえず、Starlette の AuthenticationMiddleware も
        AuthenticationError しか捕まえないので、そのまま 500 になる。401 にすると claude.ai が「認証切れ」と見て
        繋ぎ直しを促すので、サーバー側の失敗は 5xx で返す。
        """
        try:
            claims = await anyio.to_thread.run_sync(self.decode, token)
        except jwt.PyJWKClientConnectionError as e:  # 公開鍵（JWKS）を取れない：トークンのせいではない
            log.error("公開鍵を取得できませんでした（%s）", type(e).__name__)
            raise
        except Exception as e:  # noqa: BLE001  トークンが悪い。トークンや例外の文はログに出さない
            log.warning("アクセストークンを受け付けませんでした（%s）", type(e).__name__)
            return None
        try:
            user_id = await anyio.to_thread.run_sync(self.find_user, claims["sub"])
        except Exception as e:  # noqa: BLE001  DB の失敗。401 にせず上げる（種類の名前だけログに出す）
            log.error("トークンの持ち主を DB で引けませんでした（%s）", type(e).__name__)
            raise
        if user_id is None:
            log.warning("登録していない人のトークンです（users.cognito_sub にない）")
            return None
        return AccessToken(
            token=token, client_id=claims["client_id"], scopes=claims.get("scope", "").split(),
            expires_at=int(claims["exp"]), subject=claims["sub"],
            # username は Cognito のユーザー名（退会で AdminDeleteUser に渡す。account.py）
            claims={"iss": claims["iss"], "user_id": user_id, "username": claims.get("username")},
        )
