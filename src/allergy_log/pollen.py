"""Google Pollen API から、その地点の「当日」の花粉指数を取る。

- 日本はイネ科（GRASS）と樹木（TREE。スギ・ヒノキ）に対応。雑草（WEED）は日本では返らない
- 過去の値は取れない（今日から最大5日先の予報だけ）。そのため毎日その日の分を daily_pollen に貯める
- 保存してよいのは「当日の予報の値」だけで、365日まで（規約。db/init/010_daily_pollen.sql）。翌日以降の予報は保存しない
- 表示するときは出典（ATTRIBUTION）を添える（規約）
- 鍵は環境変数 GOOGLE_POLLEN_API_KEY。なければ取らない

DB に依存しない。標準ライブラリだけで動く。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import date
from typing import Any

LOOKUP_URL = "https://pollen.googleapis.com/v1/forecast:lookup"
TIMEOUT_SEC = 30
ATTRIBUTION = "Includes pollen data from Google"  # 花粉の値を見せるときに添える（Google の規約）
SOURCE = "google-pollen"


def _get_json(url: str, params: dict[str, Any], api_key: str, timeout: float = TIMEOUT_SEC) -> dict[str, Any]:
    # 鍵は URL に入れずヘッダーで渡す（例外やログに URL が出ても鍵が漏れないように）
    full = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(full, headers={"User-Agent": "allergy-log", "X-Goog-Api-Key": api_key})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.load(res)


def _day(d: dict[str, Any] | None) -> date | None:
    try:
        return date(int(d["year"]), int(d["month"]), int(d["day"]))
    except (TypeError, KeyError, ValueError):
        return None


def _upi(info: dict[str, Any] | None) -> int | None:
    v = (info or {}).get("value")
    return v if type(v) is int and 0 <= v <= 5 else None


def parse_forecast(data: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """forecast:lookup の応答から、today の日の分だけを daily_pollen に入れる形で返す。

    翌日以降の予報は保存してはいけない（24時間まで）ので、ここで捨てる。today の日がなければ空。
    """
    rows: list[dict[str, Any]] = []
    for day in data.get("dailyInfo") or []:
        if _day(day.get("date")) != today:
            continue
        for kind, key in (("type", "pollenTypeInfo"), ("plant", "plantInfo")):
            for item in day.get(key) or []:
                code = item.get("code")
                if not code:
                    continue
                info = item.get("indexInfo")
                rows.append({
                    "date": today,
                    "kind": kind,
                    "code": str(code),
                    "display_name": item.get("displayName"),
                    "upi": _upi(info),
                    "category": (info or {}).get("category"),
                    "in_season": item.get("inSeason"),
                })
    return rows


def fetch_today(latitude: float, longitude: float, api_key: str, today: date,
                timeout: float = TIMEOUT_SEC) -> list[dict[str, Any]]:
    """その地点の today（日本時間）の花粉指数。

    days=2 で取り、日付が today の分だけを残す（Google 側の日付が1日ずれていても、today の分が入っていれば拾える）。
    today の分がなければ空（補う処理はしない）。
    """
    data = _get_json(LOOKUP_URL, {
        "location.latitude": latitude,
        "location.longitude": longitude,
        "days": 2,
        "languageCode": "ja",
        "plantsDescription": "false",
    }, api_key, timeout)
    return parse_forecast(data, today)


def compact(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """get_records などで返す短い形。{"types": {名前: 指数}, "plants": {名前: 指数}}。

    指数のないもの（季節外など）は入れない。何もなければ None。
    """
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        if r.get("upi") is None:
            continue
        name = r.get("display_name") or r["code"]
        out.setdefault("types" if r["kind"] == "type" else "plants", {})[name] = r["upi"]
    return out or None
