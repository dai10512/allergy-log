"""Open-Meteo（キー不要）から、指定地点の現在の気象と PM2.5 を取る。

DB にも CLI にも依存しないので、Lambda の関数としてそのまま切り出せる。標準ライブラリだけで動く。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import date, datetime
from typing import Any

from .config import TZ

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"  # 過去の観測の再解析（数日遅れで確定）
TIMEOUT_SEC = 30  # テザリングなど遅い回線でも取れるように長めにする

# WMO の天気コード → 日本語（Open-Meteo の weather_code）
WEATHER_TEXT = {
    0: "快晴", 1: "晴れ", 2: "一部くもり", 3: "くもり",
    45: "霧", 48: "着氷性の霧",
    51: "弱い霧雨", 53: "霧雨", 55: "強い霧雨", 56: "弱い着氷性の霧雨", 57: "着氷性の霧雨",
    61: "弱い雨", 63: "雨", 65: "強い雨", 66: "弱い着氷性の雨", 67: "着氷性の雨",
    71: "弱い雪", 73: "雪", 75: "強い雪", 77: "霧雪",
    80: "弱いにわか雨", 81: "にわか雨", 82: "激しいにわか雨",
    85: "弱いにわか雪", 86: "にわか雪",
    95: "雷雨", 96: "雷雨（弱いひょう）", 99: "雷雨（ひょう）",
}


def weather_text(code: int | None) -> str | None:
    if code is None:
        return None
    return WEATHER_TEXT.get(code, f"不明（{code}）")


def _get_json(url: str, params: dict[str, Any], timeout: float = TIMEOUT_SEC) -> dict[str, Any]:
    full = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(full, headers={"User-Agent": "allergy-log"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.load(res)


def fetch_daily(latitude: float, longitude: float, past_days: int = 3) -> list[dict[str, Any]]:
    """過去 past_days 日（最大92）と今日の、日ごとの天気を daily_weather に入れる形で返す。"""
    params = {"latitude": latitude, "longitude": longitude,
              "past_days": past_days, "forecast_days": 1, "timezone": "Asia/Tokyo"}
    return _fetch_daily(FORECAST_URL, params)


def fetch_daily_range(latitude: float, longitude: float, start: str, end: str) -> list[dict[str, Any]]:
    """start〜end（YYYY-MM-DD）の日ごとの天気を、過去データの API から取る（92日より前を埋める用）。"""
    params = {"latitude": latitude, "longitude": longitude,
              "start_date": start, "end_date": end, "timezone": "Asia/Tokyo"}
    return _fetch_daily(ARCHIVE_URL, params)


def fetch_hourly(latitude: float, longitude: float, past_days: int = 3) -> list[dict[str, Any]]:
    """過去 past_days 日（最大92）と今日の、1時間ごとの天気を hourly_weather に入れる形で返す。"""
    params = {"latitude": latitude, "longitude": longitude,
              "past_days": past_days, "forecast_days": 1, "timezone": "Asia/Tokyo"}
    fc = _get_json(FORECAST_URL, {
        **params,
        "hourly": "weather_code,temperature_2m,relative_humidity_2m,precipitation,"
                  "wind_speed_10m,wind_direction_10m,pressure_msl",
        "wind_speed_unit": "ms",
    })
    try:
        aq = _get_json(AIR_QUALITY_URL, {**params, "hourly": "pm2_5,pm10,dust"})
    except Exception:
        aq = {}
    now = datetime.now(TZ)
    h, a = fc.get("hourly", {}), aq.get("hourly", {})
    aq_by_time = {t: i for i, t in enumerate(a.get("time", []))}
    rows = []
    for i, t in enumerate(h.get("time", [])):
        at = datetime.fromisoformat(t).replace(tzinfo=TZ)
        if at > now:  # まだ来ていない時刻（予報）は入れない
            continue
        j = aq_by_time.get(t)
        rows.append({
            "time": at,
            "weather_code": h["weather_code"][i],
            "temperature": h["temperature_2m"][i],
            "humidity": h["relative_humidity_2m"][i],
            "precipitation": h["precipitation"][i],
            "wind_speed": h["wind_speed_10m"][i],
            "wind_direction": h["wind_direction_10m"][i],
            "pressure": h["pressure_msl"][i],
            "pm2_5": a["pm2_5"][j] if j is not None else None,
            "pm10": a["pm10"][j] if j is not None else None,
            "dust": a["dust"][j] if j is not None and "dust" in a else None,
        })
    return rows


def fetch_hours(latitude: float, longitude: float, start: date, end: date,
                timeout: float = TIMEOUT_SEC) -> dict[datetime, dict[str, Any]]:
    """start〜end（日付・両端を含む。92日前まで）の、1時間ごとの雨量と湿度。{正時: {"precipitation", "humidity"}}。"""
    h = _get_json(FORECAST_URL, {
        "latitude": latitude, "longitude": longitude, "timezone": "Asia/Tokyo",
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "hourly": "precipitation,relative_humidity_2m",
    }, timeout=timeout)["hourly"]
    return {datetime.fromisoformat(t).replace(tzinfo=TZ): {"precipitation": rain, "humidity": humidity}
            for t, rain, humidity in zip(h["time"], h["precipitation"], h["relative_humidity_2m"])}


def daily_mean(hourly: dict[str, Any], key: str) -> dict[str, float]:
    """日付 → その日の1時間ごとの値の平均（値がない時間は除く）。"""
    sums: dict[str, list[float]] = {}
    for t, v in zip(hourly.get("time", []), hourly.get(key, [])):
        if v is not None:
            sums.setdefault(t[:10], []).append(v)
    return {d: sum(vs) / len(vs) for d, vs in sums.items()}


def at_hour(hourly: dict[str, Any], key: str, hhmm: str = "07:00") -> dict[str, Any]:
    """日付 → その日の hhmm の値（朝7時を基準にする）。"""
    return {t[:10]: v for t, v in zip(hourly.get("time", []), hourly.get(key, [])) if t[11:16] == hhmm}


def _fetch_daily(weather_url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    fc = _get_json(weather_url, {
        **params,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                 "wind_speed_10m_max,wind_direction_10m_dominant",
        "hourly": "relative_humidity_2m,temperature_2m,weather_code,wind_speed_10m,wind_direction_10m",
        "wind_speed_unit": "ms",
    })
    try:
        aq = _get_json(AIR_QUALITY_URL, {**params, "hourly": "pm2_5,dust"})
    except Exception:  # 大気の過去データがない期間は PM2.5 を空にする
        aq = {}

    fh, ah = fc.get("hourly", {}), aq.get("hourly", {})
    hum = daily_mean(fh, "relative_humidity_2m")
    pm = daily_mean(ah, "pm2_5")
    at7 = {k: at_hour(fh, k) for k in ("weather_code", "temperature_2m", "relative_humidity_2m",
                                       "wind_speed_10m", "wind_direction_10m")}
    pm7 = at_hour(ah, "pm2_5")
    dust = daily_mean(ah, "dust")  # 黄砂（μg/m³）
    dust7 = at_hour(ah, "dust")
    d = fc["daily"]
    rows = []
    for i, date in enumerate(d["time"]):
        code = d["weather_code"][i]
        rows.append({
            "date": date,
            "weather_code": code,
            "weather_text": weather_text(code),
            "temp_max": d["temperature_2m_max"][i],
            "temp_min": d["temperature_2m_min"][i],
            "precipitation_sum": d["precipitation_sum"][i],
            "humidity_mean": round(hum[date]) if date in hum else None,
            "wind_speed_max": d["wind_speed_10m_max"][i],
            "wind_direction_dominant": d["wind_direction_10m_dominant"][i],
            "pm2_5_mean": round(pm[date], 1) if date in pm else None,
            # 朝7時の値（症状は7時半ごろに出ることが多いので、7時を基準にする）
            "at7_weather_code": at7["weather_code"].get(date),
            "at7_weather_text": weather_text(at7["weather_code"].get(date)),
            "at7_temperature": at7["temperature_2m"].get(date),
            "at7_humidity": at7["relative_humidity_2m"].get(date),
            "at7_wind_speed": at7["wind_speed_10m"].get(date),
            "at7_wind_direction": at7["wind_direction_10m"].get(date),
            "at7_pm2_5": pm7.get(date),
            "dust_mean": round(dust[date], 1) if date in dust else None,
            "at7_dust": dust7.get(date),
        })
    return rows


def fetch_snapshot_at(latitude: float, longitude: float, at) -> dict[str, Any]:
    """過去の時刻 at（Asia/Tokyo）の1時間ごとの値から、その時刻の気象を返す（過去92日まで）。"""
    local = (at if at.tzinfo else at.replace(tzinfo=TZ)).astimezone(TZ)
    day, hour_key = local.strftime("%Y-%m-%d"), local.strftime("%Y-%m-%dT%H:00")
    base = {"latitude": latitude, "longitude": longitude, "timezone": "Asia/Tokyo",
            "start_date": day, "end_date": day}
    fc = _get_json(FORECAST_URL, {
        **base,
        "hourly": "temperature_2m,relative_humidity_2m,weather_code,"
                  "wind_speed_10m,wind_direction_10m,pressure_msl",
        "wind_speed_unit": "ms",
    })
    try:
        aq = _get_json(AIR_QUALITY_URL, {**base, "hourly": "pm2_5,pm10,dust"})
    except Exception:  # 大気だけ取れなくても、天気は残す（PM2.5・PM10 は空）
        aq = {}

    def pick(block: dict[str, Any], key: str):
        times = block.get("time", [])
        return block[key][times.index(hour_key)] if hour_key in times else None

    h, a = fc.get("hourly", {}), aq.get("hourly", {})
    code = pick(h, "weather_code")
    return {
        "observed_at": f"{hour_key}:00+09:00",
        "latitude": latitude,
        "longitude": longitude,
        "weather_text": weather_text(code),
        "weather_code": code,
        "temperature": pick(h, "temperature_2m"),
        "humidity": pick(h, "relative_humidity_2m"),
        "wind_speed": pick(h, "wind_speed_10m"),
        "wind_direction": pick(h, "wind_direction_10m"),
        "pressure": pick(h, "pressure_msl"),
        "pm2_5": pick(a, "pm2_5"),
        "pm10": pick(a, "pm10"),
        "dust": pick(a, "dust") if "dust" in a else None,
        "pollen": None,
        "source": "open-meteo-hourly",
        "raw": {"forecast": fc, "air_quality": aq},
    }


def fetch_snapshot(latitude: float, longitude: float) -> dict[str, Any]:
    """weather_snapshots に入れる形の dict を返す（symptom_log_id は含まない）。"""
    forecast = _get_json(FORECAST_URL, {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,relative_humidity_2m,weather_code,"
                   "wind_speed_10m,wind_direction_10m,pressure_msl",
        "wind_speed_unit": "ms",
        "timezone": "Asia/Tokyo",
    })
    try:
        air = _get_json(AIR_QUALITY_URL, {
            "latitude": latitude,
            "longitude": longitude,
            "current": "pm2_5,pm10,dust",
            "timezone": "Asia/Tokyo",
        })
    except Exception:  # 大気だけ取れなくても、天気は残す（PM2.5・PM10 は空）
        air = {}
    cur = forecast.get("current", {})
    aq = air.get("current", {})
    code = cur.get("weather_code")
    return {
        # Open-Meteo の time は timezone 指定の現地時刻（オフセットなし）なので +09:00 を付ける
        "observed_at": f"{cur['time']}:00+09:00" if cur.get("time") else None,
        "latitude": latitude,
        "longitude": longitude,
        "weather_text": weather_text(code),
        "weather_code": code,
        "temperature": cur.get("temperature_2m"),
        "humidity": cur.get("relative_humidity_2m"),
        "wind_speed": cur.get("wind_speed_10m"),
        "wind_direction": cur.get("wind_direction_10m"),
        "pressure": cur.get("pressure_msl"),
        "pm2_5": aq.get("pm2_5"),
        "pm10": aq.get("pm10"),
        "dust": aq.get("dust"),
        "pollen": None,  # Google Pollen API はキーと課金が要るので未対応
        "source": "open-meteo",
        "raw": {"forecast": forecast, "air_quality": air},
    }
