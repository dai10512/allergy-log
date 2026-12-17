"""日ごとの天気を daily_weather に貯める。1日1回動かせば十分（過去3日分を毎回上書きする）。

使い方（ローカル）:
    PYTHONPATH=src .venv/bin/python -m allergy_log.daily                     # 直近3日
    PYTHONPATH=src .venv/bin/python -m allergy_log.daily --past-days 92      # 直近92日まで
    PYTHONPATH=src .venv/bin/python -m allergy_log.daily --since 2025-12-01  # それより前は過去データの API で埋める
Lambda なら EventBridge Scheduler で毎日1回、collect_daily_weather を呼ぶ。
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta

from . import repository, weather
from .config import get_config, today_jst

RECENT_DAYS = 92  # これより前は archive API（数日遅れで確定する過去データ）から取る


def collect_daily_weather(conn, latitude: float, longitude: float, past_days: int = 3) -> int:
    """日ごとの天気と、1時間ごとの天気を一緒に貯める（1時間ごとは、あとから区切り方を変えて集計するための元の値）。"""
    rows = weather.fetch_daily(latitude, longitude, past_days=past_days)
    n = repository.upsert_daily_weather(conn, rows)
    conn.commit()  # 日ごとの分は先に確定させる（1時間ごとが失敗しても残す）
    try:
        hours = repository.upsert_hourly_weather(conn, weather.fetch_hourly(latitude, longitude, past_days=past_days))
        conn.commit()
        print(f"  hourly_weather: {hours} 時間分")
    except Exception as e:  # 通信エラーなど。日ごとの分は残し、1時間ごとだけあきらめる
        conn.rollback()
        print(f"  ⚠️ hourly_weather: 取得・保存に失敗しました（{type(e).__name__}: {e}）")
    return n


def backfill(conn, latitude: float, longitude: float, since: date) -> int:
    """since から92日前までを、四半期ずつ過去データの API で埋める。直近92日は collect_daily_weather で。"""
    end_all = today_jst() - timedelta(days=RECENT_DAYS + 1)
    total, start = 0, since
    while start <= end_all:
        end = min(start + timedelta(days=89), end_all)
        rows = weather.fetch_daily_range(latitude, longitude, start.isoformat(), end.isoformat())
        total += repository.upsert_daily_weather(conn, rows)
        conn.commit()
        print(f"  {start} 〜 {end}: {len(rows)} 日")
        start = end + timedelta(days=1)
    return total


def main() -> None:
    p = argparse.ArgumentParser(description="日ごとの天気を daily_weather に貯める")
    def past_days(v: str) -> int:
        n = int(v)
        if not 0 <= n <= RECENT_DAYS:
            raise argparse.ArgumentTypeError(f"0〜{RECENT_DAYS} で指定する。それより前は --since を使う")
        return n

    p.add_argument("--past-days", type=past_days, default=3, help="何日前までさかのぼるか（最大92）")
    p.add_argument("--since", type=date.fromisoformat, help="この日からまとめて埋める（例: 2025-12-17）")
    a = p.parse_args()
    cfg = get_config()
    with repository.connect(cfg.database_url) as conn:
        n = 0
        if a.since:
            n += backfill(conn, cfg.latitude, cfg.longitude, a.since)
        n += collect_daily_weather(conn, cfg.latitude, cfg.longitude,
                                   past_days=RECENT_DAYS if a.since else a.past_days)
    print(f"daily_weather: {n} 日分を保存")


if __name__ == "__main__":
    main()
