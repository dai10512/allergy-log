"""記録ごとの、申告した時刻からさかのぼった1時間ごとの天気（雨と湿度）。

「雨がやんで何時間後につらいか」を見るためのもの。読むたびに組み立て、DB には何も書かない。
- 住まいの分は、daily.py が毎日貯めている hourly_weather から読む
- そこにない時刻（出先の記録・今日の朝の取得のあとの時間）だけ、Open-Meteo の過去の値を、記録の場所の座標で取る
取れなくても例外にせず、記録はそのまま返して weather_error を付ける。
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from . import repository, weather
from .config import TZ
from .record import NO_AREA

HOURS_BEFORE = 24  # さかのぼる長さ（時間）。長さを変えるときは、ここだけを直す
RAIN_MM = 0.5      # 「雨が降った」とみなす1時間の雨量（mm）。気象庁の雨量計の最小の目盛りと同じ
MIN_DAYS, MAX_DAYS = 7, 90  # 読める記録の範囲（日）。Open-Meteo の過去の値は92日前までなので、少し手前まで
FETCH_TIMEOUT_SEC = 10  # claude.ai の道具の呼び出しを長く待たせない


def window(at: datetime) -> list[datetime]:
    """at からさかのぼった HOURS_BEFORE 個の正時（古い順）。

    雨の値は「その正時までの1時間の量」なので、at より後にかかる値を入れないように、at 以前の正時までにする。
    """
    last = at.astimezone(TZ).replace(minute=0, second=0, microsecond=0)
    return [last - timedelta(hours=h) for h in range(HOURS_BEFORE - 1, -1, -1)]


def describe(at: datetime, values: dict[datetime, dict[str, Any]]) -> dict[str, Any]:
    """1件分の、1時間ごとの雨・湿度と、そのまとめ。values は {正時: {"precipitation", "humidity"}}。

    値の欠けた時間があるときは、欠けていても決まるものだけを入れる（分からないのに「雨なし」と言わない）。
    """
    hours = window(at)
    rain = [_num(values.get(t, {}).get("precipitation")) for t in hours]
    humidity = [_num(values.get(t, {}).get("humidity")) for t in hours]
    out: dict[str, Any] = {}
    if None not in rain:
        out["rain_total_mm"] = round(sum(rain), 1)
    # 新しい方から見て、最後の雨を探す。その前に欠けた時間があれば、そこで降ったかもしれないので決めない
    for t, mm in zip(reversed(hours), reversed(rain)):
        if mm is None:
            break
        if mm >= RAIN_MM:
            out["hours_since_rain"] = round((at - t).total_seconds() / 3600, 1)
            break
    else:
        out["hours_since_rain"] = None  # HOURS_BEFORE 時間以内に雨なし
    out["hourly_to"] = hours[-1].isoformat(timespec="minutes")
    out["hourly"] = {"rain_mm": rain, "humidity_pct": humidity}
    return out


def _num(value: Any) -> float | int | None:
    """DB の Decimal を float に。湿度の整数はそのまま。"""
    return value if value is None or isinstance(value, int) else float(value)


def weather_before(conn, cfg, *, user_id: int, days: int = 14, now: datetime | None = None,
                   fetch=weather.fetch_hours) -> dict[str, Any]:
    """直近 days 日（MIN_DAYS〜MAX_DAYS）の、user_id の人の記録ごとの、申告前の1時間ごとの天気（古い順）。"""
    days = max(MIN_DAYS, min(MAX_DAYS, int(days)))
    first_day = (now or datetime.now(TZ)).astimezone(TZ).date() - timedelta(days=days - 1)
    rows = repository.records_with_area(conn, user_id, datetime.combine(first_day, time(), TZ))

    needed: dict[repository.Area, set[datetime]] = {}  # 場所ごとに、要る正時
    for row in rows:
        if row["area"] is not None:
            needed.setdefault(row["area"], set()).update(window(row["recorded_at"]))

    values: dict[int, dict[datetime, dict[str, Any]]] = {}
    errors: dict[int, str] = {}
    source_down: str | None = None
    for area, hours in needed.items():
        have = values[area.id] = repository.hourly_between(conn, area.id, min(hours), max(hours))
        missing = sorted(hours - have.keys())
        if not missing:
            continue
        loc = area.location(cfg.latitude, cfg.longitude)
        if loc is None:  # 既定の地点で、.env の座標が空
            errors[area.id] = NO_AREA
        elif source_down:  # 取得元が落ちているときに、場所の数だけ時間切れを待たない
            errors[area.id] = source_down
        else:
            try:
                fetched = fetch(*loc, missing[0].date(), missing[-1].date(), timeout=FETCH_TIMEOUT_SEC)
                values[area.id] = {**fetched, **have}
            except Exception as e:  # 通信エラーなど。例外の文には座標入りの URL が入りうるので、種類の名前だけ
                errors[area.id] = source_down = type(e).__name__

    records = []
    for row in rows:
        area = row["area"]
        rec: dict[str, Any] = {
            "id": row["id"],
            "recorded_at": row["recorded_at"].astimezone(TZ).isoformat(timespec="minutes"),
            "levels": row["levels"],
            "place": area.name if area else None,
        }
        have = values.get(area.id, {}) if area else {}
        known = [t for t in window(row["recorded_at"]) if t in have]
        if known:
            rec.update(describe(row["recorded_at"], have))
        if len(known) < HOURS_BEFORE:
            rec["weather_error"] = errors.get(area.id, "NoData") if area else NO_AREA
        records.append(rec)

    return {"from": first_day.isoformat(), "hours_before": HOURS_BEFORE, "legend": LEGEND, "records": records}


LEGEND = (f"records は古い順。hourly は申告した時刻までの {HOURS_BEFORE} 時間の、1時間ごとの値（古い順。最後が hourly_to の時刻の値）。"
          "rain_mm はその時刻までの1時間の雨量（mm）、humidity_pct はその時刻の湿度（%）。申告の前の、1時間に満たない端数の分は入らない。"
          f"hours_since_rain は、最後に1時間 {RAIN_MM}mm 以上の雨が降ってから申告までの時間。null は {HOURS_BEFORE} 時間以内に雨なし。"
          "項目がないときは、値の欠けた時間があって分からない（「雨なし」とみなさない）。"
          "weather_error があれば、全部か一部の時間の天気が取れていない（NoHomeArea は場所が未登録）。"
          "天気は申告した場所（place）の分なので、その前に別の場所にいた時間はずれる。"
          "値は天気モデル（約5km 四方）の推定で、気象庁の観測所の値とは違うことがある")
