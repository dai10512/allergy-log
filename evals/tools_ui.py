"""画面の AI が使う内部の道具（agent.py）を、Swagger UI で見て試すための画面（FastAPI）。手元だけで使う。

    PYTHONPATH=src .venv/bin/python evals/tools_ui.py    # → http://127.0.0.1:8765/docs

- 道具は本来 URL を持たない関数。ここでは見るために POST /tools/<名前> を付けている（本番には出さない）
- 使うのは架空の記録（ask_ai.py の60日分）だけ。DB・AWS・Bedrock にはつながない
- 説明と入力の形は agent.py の TOOLS から取るので、道具を足すと自動で増える
"""
from __future__ import annotations

import json
from typing import Any

import uvicorn
from ask_ai import fake_records
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from allergy_log.agent import TOOLS, Toolbox, ToolError

HOST, PORT = "127.0.0.1", 8765
# 最初から入力欄に入れておく引数。ない道具は {}
EXAMPLES: dict[str, dict[str, Any]] = {
    "read_records": {"from_day": "2026-10-05", "to_day": "2026-10-07"},
    "compare_conditions": {"symptom": "鼻", "conditions": [{"field": "humidity", "min": 75}, {"field": "wind_ms", "min": 7}]},
}

app = FastAPI(title="allergy-log：画面の AI が使う内部の道具", version="手元用", redoc_url=None,
              swagger_ui_parameters={"tryItOutEnabled": True, "defaultModelsExpandDepth": -1},
              description="本物は URL のない Python の関数で、AI が選び、サーバーが実行します。ここでは見て試すために URL を付けています。\n\n"
                          "データは架空の60日分（2026-10-01〜11-29）です。本番では、ログインした人の、画面で選んだ期間の記録全部を使います。")


def new_box() -> Toolbox:
    data, before = fake_records()
    return Toolbox(data, lambda: before)


def add_tool(tool: dict) -> None:
    name, example = tool["name"], EXAMPLES.get(tool["name"], {})

    async def run(request: Request) -> Response:
        try:
            text = new_box().run(name, await request.json())
        except ToolError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except ValueError:
            return JSONResponse({"error": "JSON の形が違います"}, status_code=400)
        return Response(text, media_type="application/json")

    app.add_api_route(
        f"/tools/{name}", run, methods=["POST"], tags=["道具"], operation_id=name, response_model=None,
        summary=tool["description"].split("。")[0], description=tool["description"],
        openapi_extra={"requestBody": {"required": True, "content": {
            "application/json": {"schema": tool["input_schema"], "example": example}}}},
        responses={200: {"description": "結果（例は、架空の記録で実際に動かしたもの）",
                         "content": {"application/json": {"example": json.loads(new_box().run(name, example))}}},
                   400: {"description": "使い方の誤り。この文が AI に返り、AI が呼び直す",
                         "content": {"application/json": {"example": {"error": "from_day は YYYY-MM-DD の形で渡してください"}}}}})


for t in TOOLS:
    add_tool(t)


@app.get("/", include_in_schema=False)
async def top() -> RedirectResponse:
    return RedirectResponse("/docs")


if __name__ == "__main__":
    print(f"http://{HOST}:{PORT}/docs （止めるときは Ctrl+C）")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
