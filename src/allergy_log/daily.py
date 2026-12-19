"""日ごとの天気を daily_weather に貯める。1日1回動かせば十分（過去3日分を毎回上書きする）。

だれかの住まいになっている地域（areas）ごとに取る。既定の地点（座標なし）は .env の LOCATION_LAT・LOCATION_LON で取る。

使い方（ローカル）:
    PYTHONPATH=src .venv/bin/python -m allergy_log.daily                     # 直近3日
    PYTHONPATH=src .venv/bin/python -m allergy_log.daily --past-days 92      # 直近92日まで
    PYTHONPATH=src .venv/bin/python -m allergy_log.daily --since 2025-12-01  # それより前は過去データの API で埋める
花粉（Google Pollen API）も、鍵（GOOGLE_POLLEN_API_KEY）があれば今日の分を取り、365日を過ぎた分を消す（pollen.py）。
最後に、記録のときに天気が取れなかった記録の天気も埋める（refetch.py。失敗しても終了コードは変えない）。
Lambda なら EventBridge Scheduler で毎日1回、collect_daily_weather を呼ぶ。
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta

from . import pollen, repository, weather
from .refetch import refetch_missing, summary_text
from .config import get_config, today_jst

RECENT_DAYS = 92  # これより前は archive API（数日遅れで確定する過去データ）から取る
POLLEN_KEEP_DAYS = 365  # 花粉（当日の予報の値）を残す日数（Google の規約）


def collect_daily_weather(conn, area_id: int, latitude: float, longitude: float, past_days: int = 3,
                          log=print) -> int:
    """その地域の、日ごとの天気と1時間ごとの天気を一緒に貯める（1時間ごとは、あとから区切り方を変えて集計するための元の値）。

    log は経過の出力先。MCP の stdio では stdout がやり取りに使われるので、stderr に出すものを渡す。
    """
    rows = weather.fetch_daily(latitude, longitude, past_days=past_days)
    n = repository.upsert_daily_weather(conn, area_id, rows)
    conn.commit()  # 日ごとの分は先に確定させる（1時間ごとが失敗しても残す）
    try:
        hours = repository.upsert_hourly_weather(conn, area_id, weather.fetch_hourly(latitude, longitude, past_days=past_days))
        conn.commit()
        log(f"  hourly_weather: {hours} 時間分")
    except Exception as e:  # 通信エラーなど。日ごとの分は残し、1時間ごとだけあきらめる
        conn.rollback()
        log(f"  ⚠️ hourly_weather: 取得・保存に失敗しました（{type(e).__name__}）")  # 例外の文には座標入りの URL が入りうる
    return n


def collect_daily_pollen(conn, area_id: int, latitude: float, longitude: float, api_key: str,
                         today: date | None = None) -> int:
    """その地域の今日の花粉を daily_pollen に入れる（過去の分は API が返さないので、今日の分だけ）。"""
    rows = pollen.fetch_today(latitude, longitude, api_key, today or today_jst())
    n = repository.upsert_daily_pollen(conn, area_id, rows)
    conn.commit()
    return n


def purge_old_pollen(conn, today: date | None = None) -> int:
    """365日を過ぎた花粉を消す（Google の規約）。"""
    n = repository.delete_old_pollen(conn, (today or today_jst()) - timedelta(days=POLLEN_KEEP_DAYS - 1))
    conn.commit()
    return n


def backfill(conn, area_id: int, latitude: float, longitude: float, since: date) -> int:
    """since から92日前までを、四半期ずつ過去データの API で埋める。直近92日は collect_daily_weather で。"""
    end_all = today_jst() - timedelta(days=RECENT_DAYS + 1)
    total, start = 0, since
    while start <= end_all:
        end = min(start + timedelta(days=89), end_all)
        rows = weather.fetch_daily_range(latitude, longitude, start.isoformat(), end.isoformat())
        total += repository.upsert_daily_weather(conn, area_id, rows)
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
    failed = 0
    with repository.connect(cfg.database_url) as conn:
        for area in repository.areas_in_use(conn):
            loc = area.location(cfg.latitude, cfg.longitude)
            if loc is None:
                print(f"⚠️ {area.name}: 座標がありません（.env の LOCATION_LAT・LOCATION_LON が空）。飛ばします")
                continue
            print(f"{area.name}:")
            if cfg.pollen_api_key:  # 花粉は過去の分を取り戻せないので、天気が失敗しても取る
                try:  # 花粉が失敗しても、天気の成否（終了コード）は変えない
                    print(f"  daily_pollen: {collect_daily_pollen(conn, area.id, *loc, cfg.pollen_api_key)} 件を保存")
                except Exception as e:
                    conn.rollback()
                    print(f"  ⚠️ daily_pollen: 取得・保存に失敗しました（{type(e).__name__}）")
            try:  # 1つの地域が失敗しても、ほかの地域は取る
                n = backfill(conn, area.id, *loc, a.since) if a.since else 0
                n += collect_daily_weather(conn, area.id, *loc, past_days=RECENT_DAYS if a.since else a.past_days)
            except Exception as e:
                conn.rollback()
                failed += 1
                print(f"  ⚠️ 取得・保存に失敗しました（{type(e).__name__}）")
                continue
            print(f"  daily_weather: {n} 日分を保存")
        if cfg.pollen_api_key is None:
            print("花粉: GOOGLE_POLLEN_API_KEY がないので取りません")
        try:
            print(f"花粉: 365日を過ぎた {purge_old_pollen(conn)} 件を消しました")
        except Exception as e:
            conn.rollback()
            print(f"⚠️ 古い花粉の削除に失敗しました（{type(e).__name__}）")
        # 記録のときに天気が取れなかった分も、ついでに埋める（直近 past_days 日。最低3日。--since なら取れる範囲まで）。
        # ここが失敗しても、日ごとの天気の成否（終了コード）は変えない
        try:
            c = refetch_missing(conn, cfg, days=RECENT_DAYS if a.since else max(a.past_days, 3))
            print(summary_text(c))
        except Exception as e:
            conn.rollback()
            print(f"⚠️ 天気のない記録の取り直しに失敗しました（{type(e).__name__}）")
    if failed:
        raise SystemExit(f"{failed} 地域で失敗しました")


if __name__ == "__main__":
    main()
