"""話しかけた文を、ローカル LLM（Ollama）で記録の形に読み取る。

文の読み取りは Mac の上だけで行う（API キー不要・文を外部に送らない）。
ただし画面の 🎤 はブラウザの音声認識を使うので、端末の中で認識できないときは、音声がブラウザの音声認識サービス
（Chrome なら Google）に送られる。

例: 「目がすごくかゆい、鼻はちょっと詰まってる、薬はまだ」
  → {"items": {"目のかゆみ": 2, "鼻づまり": 1}, "medication_status": "before", "note": null, "minutes_ago": 0, "place": null}

LLM は読み間違えることがあるので、結果はそのまま保存せず、画面で確かめてから記録する。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from .config import load_dotenv
from .area import MAX_QUERY
from . import repository
from .record import MEDICATION_STATUSES

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"


class ModelNotFound(Exception):
    """Ollama にモデルがない（ollama pull していない）。"""


def ollama_settings() -> tuple[str, str]:
    """Ollama の URL とモデル名。.env か環境変数で変えられる（呼ぶたびに読むので、import の順番に左右されない）。"""
    load_dotenv()
    return (os.environ.get("OLLAMA_URL", DEFAULT_OLLAMA_URL).rstrip("/"),
            os.environ.get("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL))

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
                    "level": {"type": ["string", "null"], "enum": ["なし", "少しある", "つらい", None]},
                },
                "required": ["symptom", "level"],
            },
        },
        "medication_status": {"type": "string", "enum": list(MEDICATION_STATUSES)},
        "note": {"type": ["string", "null"]},
        "minutes_ago": {"type": "integer"},
        "place": {"type": ["string", "null"]},
    },
    "required": ["items", "medication_status", "note", "minutes_ago", "place"],
}


def _prompt(known: list[str]) -> str:
    names = "、".join(known) if known else "目のかゆみ、鼻づまり"
    return f"""あなたは、花粉症・アレルギーの症状の記録を手伝う係です。ユーザーの話から、次を読み取って JSON で返してください。

- items: 症状ごとの段階。level は「なし」「少しある」「つらい」のどれか（言葉で返す。数字は使わない）
  - なし：その症状が出ていない。少しある：気になるが普段どおり過ごせる（少し・やや・軽い）。つらい：日常に差し支える（すごく・かなり・とても）
  - 目：少しある＝目に違和感がある・まぶたがちょっと重い。つらい＝開けるのもつらい
  - 鼻：少しある＝詰まっているが、薬を使わなくてもまあまあ生活できる。つらい＝両方詰まっていて、ほとんど呼吸ができない
  - 薬のあとなどで、その症状が分からない・参考にならないと話したときは、level を null にする（「なし」とは別物）
  - 話の中の数字（例：「目は2」）はこの段階と数え方が違うことがある。数字はそのまま使わず、添えてある言葉で決める（例：「1、問題なし」→「なし」、「2、ちょっと悪い」→「少しある」）。言葉がなく数字だけなら、「少しある」を入れてよい（保存の前に画面で直せる）
  - 症状の名前は、できるだけ既存の名前にそろえる：{names}
  - 既存にない症状（くしゃみ、鼻水、喉の痛み、肌のかゆみなど）は、短い名前で新しく作ってよい
  - 話に出てこない症状は入れない。「〜はない」「〜は大丈夫」と言われたものは「なし」で入れる
- medication_status: 薬を飲む前なら before、飲んだ後なら after、飲んでいない・飲まないなら none、話に出なければ before（飲んだと言われたときだけ after）
  - 「薬はまだ」「これから飲む」は before
- note: 症状の段階や薬で表せない補足があれば短く。なければ null
- minutes_ago: 症状がいつのことか。「今」「さっきから」なら 0、「30分前」なら 30、「朝起きたとき」など時刻がはっきりしなければ 0
- place: 住まい以外の場所にいると話したときだけ、その市区町村の名前（例：「那覇にいる」なら 那覇市）。家・住まいにいる、場所の話がないなら null
  - 駅名・施設名・「家」「会社」などはそのまま入れず、市区町村が分からなければ null

推測で症状を足さないこと。

例：「目は大丈夫だけど鼻水がちょっと出てる。薬はまだ」
→ {{"items": [{{"symptom": "目のかゆみ", "level": "なし"}}, {{"symptom": "鼻水", "level": "少しある"}}], "medication_status": "before", "note": null, "minutes_ago": 0, "place": null}}
（「目は大丈夫」は、目の症状が「なし」）

例：「那覇に来てるけど、くしゃみがひどい。薬は飲んだ」
→ {{"items": [{{"symptom": "くしゃみ", "level": "つらい"}}], "medication_status": "after", "note": null, "minutes_ago": 0, "place": "那覇市"}}

例：「目は1で問題なし、鼻づまりは2でちょっと悪い」
→ {{"items": [{{"symptom": "目のかゆみ", "level": "なし"}}, {{"symptom": "鼻づまり", "level": "少しある"}}], "medication_status": "before", "note": null, "minutes_ago": 0, "place": null}}
（話の中の数字は使わず、「問題なし」→「なし」、「ちょっと悪い」→「少しある」と言葉で決める）"""


NOT_PLACES = {"家", "自宅", "住まい", "会社", "職場", "null", "none", "なし"}


def _place(value: Any) -> str | None:
    """LLM が返した場所。空や「家」「会社」など市区町村でないものは None（住まいで記録する）。"""
    if not isinstance(value, str):
        return None
    value = value.strip()[:MAX_QUERY]
    return value if value and value.lower() not in NOT_PLACES else None


def normalize_parsed(raw: Any) -> dict[str, Any]:
    """LLM の出力（JSON を読んだもの）を記録の形に整え、ありえない値は落とす（LLM の出力はそのまま信じない）。

    形が崩れていれば ValueError を出す。
    """
    if not isinstance(raw, dict):
        raise ValueError("LLM の出力が JSON のオブジェクトではありません")
    raw_items = raw.get("items") or []
    if not isinstance(raw_items, list):
        raise ValueError("LLM の出力の items が配列ではありません")
    items: dict[str, str | None] = {}  # 言葉（なし／少しある／つらい）か None（値なし）。画面に返す形
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("symptom") or "").strip()[:30]
        level = it.get("level")
        if name and "level" in it and (level is None or (isinstance(level, str) and level in repository.LEVELS)):
            items[name] = level
    med = raw.get("medication_status")
    note = raw.get("note")
    minutes = raw.get("minutes_ago")
    place = raw.get("place")
    return {
        "items": items,
        "medication_status": med if med in MEDICATION_STATUSES else "before",
        "note": (str(note).strip()[:200] or None) if note else None,
        "minutes_ago": max(0, min(24 * 60, minutes)) if type(minutes) is int else 0,
        "place": _place(place),
    }


def parse_text(text: str, known_symptoms: list[str], timeout: int = 60) -> dict[str, Any]:
    """Ollama に読み取らせる。

    繋がらなければ OSError、モデルがなければ ModelNotFound、出力の形が崩れていれば ValueError など
    （json.JSONDecodeError・KeyError・TypeError）を出す。
    """
    url, model = ollama_settings()
    body = json.dumps({
        "model": model,
        "stream": False,
        "format": SCHEMA,
        "options": {"temperature": 0},
        "messages": [
            {"role": "system", "content": _prompt(known_symptoms)},
            {"role": "user", "content": text},
        ],
    }).encode()
    req = urllib.request.Request(f"{url}/api/chat", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            content = json.load(res)["message"]["content"]
    except urllib.error.HTTPError as e:  # HTTPError は OSError の仲間なので、先に分ける
        if e.code == 404:
            raise ModelNotFound(model) from e
        raise
    return normalize_parsed(json.loads(content))
