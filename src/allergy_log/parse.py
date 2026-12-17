"""話しかけた文を、ローカル LLM（Ollama）で記録の形に読み取る。API キーも外部への送信も要らない。

例: 「目がすごくかゆい、鼻はちょっと詰まってる、薬はまだ」
  → {"items": {"目のかゆみ": 2, "鼻づまり": 1}, "medication_status": "before", "note": null, "minutes_ago": 0}

LLM は読み間違えることがあるので、結果はそのまま保存せず、画面で確かめてから記録する。
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

from .record import MEDICATION_STATUSES

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")

# 返してほしい形（Ollama の structured outputs で JSON の形を固定する）
SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "symptom": {"type": "string"},
                    "level": {"type": "integer", "enum": [0, 1, 2]},
                },
                "required": ["symptom", "level"],
            },
        },
        "medication_status": {"type": "string", "enum": list(MEDICATION_STATUSES)},
        "note": {"type": ["string", "null"]},
        "minutes_ago": {"type": "integer"},
    },
    "required": ["items", "medication_status", "note", "minutes_ago"],
}


def _prompt(known: list[str]) -> str:
    names = "、".join(known) if known else "目のかゆみ、鼻づまり"
    return f"""あなたは、花粉症・アレルギーの症状の記録を手伝う係です。ユーザーの話から、次を読み取って JSON で返してください。

- items: 症状ごとの段階。段階は 0=なし、1=ちょっと（少し・やや・軽い）、2=ひどい（すごく・かなり・とても）
  - 症状の名前は、できるだけ既存の名前にそろえる：{names}
  - 既存にない症状（くしゃみ、鼻水、喉の痛み、肌のかゆみなど）は、短い名前で新しく作ってよい
  - 話に出てこない症状は入れない。「〜はない」「〜は大丈夫」と言われたものは 0 で入れる
- medication_status: 薬を飲む前なら before、飲んだ後なら after、飲んでいない・飲まないなら none、話に出なければ unknown
  - 「薬はまだ」「これから飲む」は before
- note: 症状の段階や薬で表せない補足があれば短く。なければ null
- minutes_ago: 症状がいつのことか。「今」「さっきから」なら 0、「30分前」なら 30、「朝起きたとき」など時刻がはっきりしなければ 0

推測で症状を足さないこと。

例：「目は大丈夫だけど鼻水がちょっと出てる。薬はまだ」
→ {{"items": [{{"symptom": "目のかゆみ", "level": 0}}, {{"symptom": "鼻水", "level": 1}}], "medication_status": "before", "note": null, "minutes_ago": 0}}
（「目は大丈夫」は、目の症状が「なし」なので level 0 で入れる）"""


def parse_text(text: str, known_symptoms: list[str], timeout: int = 60) -> dict[str, Any]:
    body = json.dumps({
        "model": OLLAMA_MODEL,
        "stream": False,
        "format": SCHEMA,
        "options": {"temperature": 0},
        "messages": [
            {"role": "system", "content": _prompt(known_symptoms)},
            {"role": "user", "content": text},
        ],
    }).encode()
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        content = json.load(res)["message"]["content"]
    raw = json.loads(content)

    # 形を整え、ありえない値は落とす（LLM の出力はそのまま信じない）
    items: dict[str, int] = {}
    for it in raw.get("items", []):
        name = str(it.get("symptom", "")).strip()[:30]
        level = it.get("level")
        if name and level in (0, 1, 2):
            items[name] = level
    med = raw.get("medication_status")
    note = raw.get("note")
    minutes = raw.get("minutes_ago")
    return {
        "items": items,
        "medication_status": med if med in MEDICATION_STATUSES else "unknown",
        "note": str(note).strip()[:200] if note else None,
        "minutes_ago": max(0, min(24 * 60, int(minutes))) if isinstance(minutes, int) else 0,
    }
