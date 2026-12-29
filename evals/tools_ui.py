"""画面の AI が使う内部の道具（agent.py）を、Swagger UI で見て試すための画面。手元だけで使う。

    PYTHONPATH=src .venv/bin/python evals/tools_ui.py    # → http://127.0.0.1:8765/

- 道具は本来 URL を持たない関数。ここでは見るために POST /tools/<名前> を付けている（本番には出さない）
- 使うのは架空の記録（ask_ai.py の60日分）だけ。DB・AWS・Bedrock にはつながない
- 仕様（OpenAPI）は agent.py の TOOLS から作るので、道具を足すと自動で増える
- Swagger UI の部品は jsDelivr から読む（版を固定し、中身のハッシュを確かめる）
"""
from __future__ import annotations

import json

import uvicorn
from ask_ai import fake_records
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from allergy_log.agent import TOOLS, Toolbox, ToolError

HOST, PORT = "127.0.0.1", 8765
CDN = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"
# 最初から入力欄に入れておく引数。ない道具は {}
EXAMPLES = {
    "read_records": {"from_day": "2026-10-05", "to_day": "2026-10-07"},
    "compare_conditions": {"symptom": "鼻", "conditions": [{"field": "humidity", "min": 75}, {"field": "wind_ms", "min": 7}]},
}

PAGE = f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>allergy-log 内部の道具</title>
<link rel="stylesheet" href="{CDN}/swagger-ui.css" crossorigin="anonymous"
 integrity="sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"></head>
<body><div id="ui"></div>
<script src="{CDN}/swagger-ui-bundle.js" crossorigin="anonymous"
 integrity="sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"></script>
<script>SwaggerUIBundle({{ url: "/openapi.json", dom_id: "#ui", tryItOutEnabled: true, defaultModelsExpandDepth: -1 }});</script>
</body></html>"""


def new_box() -> Toolbox:
    data, before = fake_records()
    return Toolbox(data, lambda: before)


def openapi() -> dict:
    box, paths = new_box(), {}
    for tool in TOOLS:
        name, example = tool["name"], EXAMPLES.get(tool["name"], {})
        paths[f"/tools/{name}"] = {"post": {
            "operationId": name, "tags": ["道具"], "summary": tool["description"].split("。")[0], "description": tool["description"],
            "requestBody": {"required": True, "content": {"application/json": {"schema": tool["input_schema"], "example": example}}},
            "responses": {
                "200": {"description": "結果（例は、架空の記録で実際に動かしたもの）",
                        "content": {"application/json": {"example": json.loads(box.run(name, example))}}},
                "400": {"description": "使い方の誤り。この文が AI に返り、AI が呼び直す",
                        "content": {"application/json": {"example": {"error": "引数の形が違います"}}}}}}}
    return {"openapi": "3.1.0", "paths": paths, "info": {
        "title": "allergy-log：画面の AI が使う内部の道具", "version": "手元用",
        "description": "本物は URL のない Python の関数で、AI が選び、サーバーが実行します。ここでは見て試すために URL を付けています。"
                       "\n\nデータは架空の60日分（2026-10-01〜11-29）です。本番では、ログインした人の、画面で選んだ期間の記録全部を使います。"}}


async def run_tool(request: Request) -> Response:
    try:
        text = new_box().run(request.path_params["name"], await request.json())
    except ToolError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except json.JSONDecodeError:
        return JSONResponse({"error": "JSON の形が違います"}, status_code=400)
    return Response(text, media_type="application/json")


app = Starlette(routes=[
    Route("/", lambda request: HTMLResponse(PAGE)),
    Route("/openapi.json", lambda request: JSONResponse(openapi())),
    Route("/tools/{name}", run_tool, methods=["POST"]),
])

if __name__ == "__main__":
    print(f"http://{HOST}:{PORT}/ （止めるときは Ctrl+C）")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
