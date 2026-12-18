"""天気が取れなかった記録を拾い、記録の時刻と場所で天気を取り直す。

記録のときに天気の取得が失敗・時間切れになっても、症状だけは残る（record_symptom）。
その記録を、あとから同じ時刻・場所で埋める。全員の記録が対象（天気は人ではなく地点と時刻の値なので）。
過去の時刻の値は、Open-Meteo の1時間ごとの値で取れる範囲（92日前まで）より少し手前の、90日前までに限る。
入れたばかり（5分以内）の記録は、記録のときの天気の取得の途中かもしれないので触らない。
気温か天気があれば保存する（記録のときと同じく、PM2.5・花粉が取れなくても保存する。空のまま残る）。

使い方（ローカル）:
    PYTHONPATH=src .venv/bin/python -m allergy_log.refetch              # 直近7日
    PYTHONPATH=src .venv/bin/python -m allergy_log.refetch --days 90    # 直近90日まで
    PYTHONPATH=src .venv/bin/python -m allergy_log.refetch --dry-run    # 取らずに件数だけ
daily.py も、毎日の天気のあとに直近の分をこれで埋める。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from typing import Any, Callable

from . import repository, weather
from .config import TZ, get_config

# 過去の時刻の1時間ごとの値を取れる範囲（weather.fetch_snapshot_at。92日）より少し手前。日付の境目で外れないように
MAX_DAYS = 90


def refetch_missing(conn, cfg, *, days: int = 7, dry_run: bool = False,
                    fetch: Callable[..., dict[str, Any]] | None = None, now: datetime | None = None,
                    settled_minutes: int = 5, log=print) -> dict[str, int]:
    """直近 days 日の、天気のない記録の天気を取り直す。1件ずつコミットする（1件の失敗でほかを止めない）。

    天気は、記録の時刻の1時間ごとの値で取る（記録から時間がたっているので、今の値は使わない）。
    取れなかった記録は次の回にもう一度試す（失敗が続いても、MAX_DAYS を過ぎれば対象から外れる）。
    戻り値は件数：found（見つかった）・saved（保存した）・failed（取れなかった）・skipped（地点の座標がない）・
    already（取っている間に、ほかの処理が先に入れた）。
    log は経過の出力先（MCP の stdio から呼ぶなら stderr に出すものを渡す）。
    """
    fetch = fetch or weather.fetch_snapshot_at
    days = max(0, min(days, MAX_DAYS))
    since = (now or datetime.now(TZ)) - timedelta(days=days)
    logs = repository.logs_without_weather(conn, since, settled_minutes)
    counts = {"found": len(logs), "saved": 0, "failed": 0, "skipped": 0, "already": 0}
    for log_id, recorded_at, area in logs:
        loc = area.location(cfg.latitude, cfg.longitude)
        if loc is None:  # 既定の地点で、.env の LOCATION_LAT・LOCATION_LON が空
            counts["skipped"] += 1
            continue
        if dry_run:
            continue
        try:
            snap = fetch(*loc, recorded_at)
            if snap.get("temperature") is None and snap.get("weather_code") is None:
                raise LookupError("その時刻の値がありません")  # 空の行を入れると、取り直しの対象から外れてしまう
            inserted = repository.insert_weather_snapshot(conn, log_id, snap)
            conn.commit()
            counts["saved" if inserted is not None else "already"] += 1
        except Exception as e:  # 通信エラーなど。次の記録へ
            conn.rollback()
            counts["failed"] += 1
            # 例外の文には URL（座標入り）が入ることがあるので、種類の名前だけを出す
            log(f"  ⚠️ 記録 {log_id}（{recorded_at.astimezone(TZ):%Y-%m-%d %H:%M}・{area.name}）: {type(e).__name__}")
    return counts


def summary_text(c: dict[str, int], dry_run: bool = False) -> str:
    if dry_run:
        return f"天気のない記録: {c['found']} 件（うち座標がなく取れないもの {c['skipped']} 件。--dry-run なので取っていない）"
    return (f"天気のない記録: {c['found']} 件 → 保存 {c['saved']}・失敗 {c['failed']}"
            f"・座標なし {c['skipped']}" + (f"・先に入っていた {c['already']}" if c.get("already") else ""))


def main() -> None:
    p = argparse.ArgumentParser(description="天気が取れなかった記録の天気を、記録の時刻と場所で取り直す")

    def days(v: str) -> int:
        n = int(v)
        if not 0 <= n <= MAX_DAYS:
            raise argparse.ArgumentTypeError(f"0〜{MAX_DAYS} で指定する")
        return n

    p.add_argument("--days", type=days, default=7, help=f"何日前の記録までさかのぼるか（最大{MAX_DAYS}）")
    p.add_argument("--dry-run", action="store_true", help="取らずに件数だけ出す")
    a = p.parse_args()
    cfg = get_config()
    with repository.connect(cfg.database_url) as conn:
        c = refetch_missing(conn, cfg, days=a.days, dry_run=a.dry_run)
    print(summary_text(c, a.dry_run))
    if c["failed"]:
        raise SystemExit(f"{c['failed']} 件で失敗しました")


if __name__ == "__main__":
    main()
