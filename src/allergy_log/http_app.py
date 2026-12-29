"""HTTP で待ち受けるときのアプリ（FastAPI）。画面・API・ログインの窓口と、MCP（/mcp）を1つに載せる。

- 各ファイル（web.py・signup.py・oauth_dcr.py）の routes() が返す (パス, メソッド, 関数) を、FastAPI に登録する
- /mcp と、その認証（トークンの確かめ・/.well-known/oauth-protected-resource）は MCP の SDK が作る。その部品をそのまま引き継ぐ
- API の仕様の画面（/docs・/openapi.json）は、手元で動かすときだけ出す。本番には出さない
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

HEALTH_PATH = "/healthz"  # ロードバランサーの死活確認。認証なしで ok を返すだけ（DB にも触れない）
HTTP_PATH = "/mcp"
RouteSpec = tuple[str, list[str], Callable[..., Any]]


async def healthz(request: Request) -> PlainTextResponse:  # noqa: ARG001
    return PlainTextResponse("ok")


def add_routes(app: FastAPI, routes: Iterable[RouteSpec], specs: Mapping[str, dict] | None = None) -> None:
    """(パス, メソッド, 関数) を登録する。specs（パス → 説明・入力・出力）にあるものだけ、仕様の画面に載せる。

    入力の確かめは各関数が行う（誤りを {"error": "..."} の形で返す・本文の大きさを読みながら止める・先に本人を確かめるため）。
    """
    for path, methods, handler in routes:
        spec = (specs or {}).get(path)
        app.add_api_route(path, handler, methods=methods, response_model=None, include_in_schema=spec is not None,
                          **(spec or {}))
        if "GET" in methods:  # FastAPI は GET に HEAD を足さないので、自分で足す
            app.add_api_route(path, handler, methods=["HEAD"], response_model=None, include_in_schema=False)


def create_app(server: MCPServer, security: TransportSecuritySettings, routes: Iterable[RouteSpec] = (),
               specs: Mapping[str, dict] | None = None, docs: bool = False) -> FastAPI:
    # stateless_http=True：要求ごとに完結させ、セッションをサーバーに持たない（道具は1回の呼び出しで終わるものだけなので要らない）。
    #   再起動しても繋ぎ直しが要らず、複数台・使い捨てで動かしても、そのまま通る。
    # json_response=True：応答を SSE のストリームでなく、ふつうの JSON 1つで返す（途中経過の通知を使わないため。curl でも読める）。
    mcp_app = server.streamable_http_app(streamable_http_path=HTTP_PATH, stateless_http=True, json_response=True,
                                         transport_security=security)
    app = FastAPI(title="allergy-log", routes=list(mcp_app.routes), middleware=list(mcp_app.user_middleware),
                  lifespan=mcp_app.router.lifespan_context,  # MCP のセッション管理の起動と終了
                  docs_url="/docs" if docs else None, openapi_url="/openapi.json" if docs else None, redoc_url=None)
    add_routes(app, [(HEALTH_PATH, ["GET"], healthz), *routes], specs)
    return app
