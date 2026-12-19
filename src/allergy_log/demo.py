"""画面の見本用に、作り物の記録と天気を入れる（ポートフォリオのスクリーンショット・画面の確認用）。

使い方（使い捨ての DB で）:
    DATABASE_URL=postgresql://...@127.0.0.1:5432/... PYTHONPATH=src .venv/bin/python -m allergy_log.demo [--days 90]

本物の記録と混ざらないように、次のときは何もせずに止まる。
- DB が手元（127.0.0.1・localhost）でない
- すでに記録が1件でもある
数字は乱数で作ったもの（PM2.5・花粉が高い日に症状が重くなりやすいように作ってある）。実在の人の記録ではない。
"""
from __future__ import annotations

import argparse
import math
import os
import random
import sys
from datetime import datetime, time, timedelta
from urllib.parse import urlparse

from . import repository
from .config import TZ, today_jst
from .weather import weather_text

DEMO_AREA = {"code": "47208", "name": "沖縄県浦添市", "latitude": 26.246, "longitude": 127.722}
SYMPTOMS = ["目のかゆみ", "鼻水", "くしゃみ", "鼻づまり"]
NOTES = [None, None, None, "外で長く歩いた", "窓を開けて寝た", "マスクを忘れた", "雨で外に出なかった", "掃除をした"]


def is_local(database_url: str) -> bool:
    return urlparse(database_url).hostname in ("127.0.0.1", "localhost", "::1")


def make_days(n: int, rng: random.Random) -> list[dict]:
    """n 日分の天気（朝7時の値）と花粉。季節の流れに、日ごとのばらつきを足す。"""
    today = today_jst()
    days = []
    pm = 12.0
    for i in range(n):
        d = today - timedelta(days=n - 1 - i)
        season = math.cos((d.timetuple().tm_yday - 200) / 365 * 2 * math.pi)  # 夏に 1、冬に -1
        pm = max(3.0, min(60.0, pm * 0.6 + rng.gauss(12, 6) + (14 if rng.random() < 0.08 else 0)))  # たまに高い日が続く
        code = rng.choices([0, 1, 2, 3, 61, 80], [3, 4, 3, 3, 2, 1])[0]
        rain = round(rng.uniform(2, 20), 1) if code >= 61 else (round(rng.uniform(0, 1.5), 1) if rng.random() < .2 else 0)
        days.append({
            "date": d, "pm2_5": round(pm, 1),
            "temperature": round(21 + 6 * season + rng.gauss(0, 1.5), 1),
            "humidity": int(max(40, min(98, 72 + 8 * season + rng.gauss(0, 7) + (12 if code >= 61 else 0)))),
            "wind_speed": round(max(0.3, rng.gauss(4.5, 2.0)), 1),
            "wind_direction": int(rng.choice([0, 20, 45, 90, 160, 180, 200]) + rng.gauss(0, 15)) % 360,
            "weather_code": code, "precipitation_sum": rain,
            "grass": max(0, min(5, round(1.6 + 1.2 * season + rng.gauss(0, 0.9)) - (1 if code >= 61 else 0))),
            "tree": max(0, min(5, round(0.5 + rng.gauss(0, 0.6)))),
        })
    return days


def level_for(day: dict, base: float, rng: random.Random) -> str:
    """PM2.5・花粉が高い日ほど重くなりやすい、作り物の段階（none/mild/severe）。"""
    score = base + 0.035 * (day["pm2_5"] - 12) + 0.35 * day["grass"] - (0.3 if day["weather_code"] >= 61 else 0) + rng.gauss(0, 0.45)
    return "none" if score < 0.7 else "mild" if score < 1.6 else "severe"


def seed(conn, days: int = 90, rng: random.Random | None = None) -> dict:
    rng = rng or random.Random(20261219)
    if conn.execute("SELECT count(*) FROM symptom_logs").fetchone()[0]:
        raise SystemExit("すでに記録があります。見本は空の DB にだけ入れます")
    area = repository.upsert_area(conn, **DEMO_AREA)
    user_ids = [r[0] for r in conn.execute("SELECT id FROM users ORDER BY id")]
    user_id = user_ids[0] if user_ids else conn.execute("INSERT INTO users DEFAULT VALUES RETURNING id").fetchone()[0]
    repository.set_user_area(conn, user_id, area.id)

    plan = make_days(days, rng)
    repository.upsert_daily_weather(conn, area.id, [{
        "date": d["date"], "weather_code": d["weather_code"], "weather_text": weather_text(d["weather_code"]),
        "temp_max": d["temperature"] + 4, "temp_min": d["temperature"] - 2, "precipitation_sum": d["precipitation_sum"],
        "humidity_mean": d["humidity"], "wind_speed_max": d["wind_speed"] + 2, "wind_direction_dominant": d["wind_direction"],
        "pm2_5_mean": d["pm2_5"], "at7_weather_code": d["weather_code"], "at7_weather_text": weather_text(d["weather_code"]),
        "at7_temperature": d["temperature"], "at7_humidity": d["humidity"], "at7_wind_speed": d["wind_speed"],
        "at7_wind_direction": d["wind_direction"], "at7_pm2_5": d["pm2_5"],
    } for d in plan])
    for d in plan:
        repository.upsert_daily_pollen(conn, area.id, [
            {"date": d["date"], "kind": "type", "code": "GRASS", "display_name": "イネ科", "upi": d["grass"], "category": None, "in_season": True},
            {"date": d["date"], "kind": "type", "code": "TREE", "display_name": "樹木", "upi": d["tree"], "category": None, "in_season": True},
            {"date": d["date"], "kind": "plant", "code": "GRAMINALES", "display_name": "イネ科", "upi": d["grass"], "category": None, "in_season": True},
            {"date": d["date"], "kind": "plant", "code": "JAPANESE_CYPRESS", "display_name": "ヒノキ", "upi": d["tree"], "category": None, "in_season": True},
        ])

    base = {"目のかゆみ": 0.6, "鼻水": 0.4, "くしゃみ": 0.3, "鼻づまり": 0.1}
    records = 0
    now = datetime.now(TZ)
    for d in plan:
        if rng.random() < 0.15:  # 記録しない日もある
            continue
        for _ in range(rng.choice([1, 1, 2, 2, 3])):
            at = datetime.combine(d["date"], time(rng.randint(7, 22), rng.choice([0, 10, 20, 30, 40, 50])), TZ)
            if at > now - timedelta(minutes=10):
                continue
            items = {s: level_for(d, base[s], rng) for s in rng.sample(SYMPTOMS, rng.randint(2, 4))}
            log_id = repository.insert_symptom(
                conn, user_id=user_id, symptoms=list(items), severity=None, note=rng.choice(NOTES), recorded_at=at,
                medication_status=rng.choice(["before", "before", "after", "none"]), area_id=area.id)
            repository.insert_symptom_items(conn, log_id, items)
            shift = (at.hour - 7) / 15  # 昼に向けて少し暖かく・乾く
            repository.insert_weather_snapshot(conn, log_id, {
                "observed_at": at.replace(minute=0), "latitude": DEMO_AREA["latitude"], "longitude": DEMO_AREA["longitude"],
                "weather_code": d["weather_code"], "weather_text": weather_text(d["weather_code"]),
                "temperature": round(d["temperature"] + 3 * shift + rng.gauss(0, .5), 1),
                "humidity": int(max(30, min(100, d["humidity"] - 10 * shift + rng.gauss(0, 3)))),
                "wind_speed": round(max(0.2, d["wind_speed"] + rng.gauss(0, .8)), 1), "wind_direction": d["wind_direction"],
                "pressure": round(1013 + rng.gauss(0, 4), 1), "pm2_5": round(max(1, d["pm2_5"] + rng.gauss(0, 3)), 1),
                "pm10": None, "pollen": None, "source": "demo", "raw": {"demo": True},
            })
            records += 1
    conn.commit()
    return {"user_id": user_id, "area": area.name, "days": days, "records": records}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=90, help="何日分を作るか（7〜365）")
    args = ap.parse_args()
    url = os.environ.get("DATABASE_URL", "")
    if not is_local(url):
        sys.exit("DATABASE_URL が手元の DB（127.0.0.1・localhost）ではありません。見本は手元の使い捨ての DB にだけ入れます")
    with repository.connect(url) as conn:
        out = seed(conn, max(7, min(365, args.days)))
    print(f"見本を入れました：{out['area']}・{out['days']} 日・記録 {out['records']} 件（user_id={out['user_id']}）")


if __name__ == "__main__":
    main()
