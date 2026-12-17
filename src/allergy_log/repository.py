"""Postgres への書き込み。API には依存しない。

接続（conn）は呼び出し側から渡す。Lambda では、ハンドラの外で1回だけ接続して使い回せる。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


LEVELS = {"なし": 0, "ちょっと": 1, "ひどい": 2}


def connect(database_url: str, **kwargs) -> psycopg.Connection:
    """DB に繋ぐ。セッションのタイムゾーンを日本時間に固定する（日付の区切りが DB サーバーの設定に左右されないように）。"""
    return psycopg.connect(database_url, options="-c TimeZone=Asia/Tokyo", **kwargs)


def choose_user_id(configured: int | None, user_ids: list[int]) -> int:
    """記録を読み書きする人を決める（DB に繋がない部分）。

    configured（.env の ALLERGY_LOG_USER_ID）があれば、users にいることを確かめてそれを使う。
    なければ、users が1人だけのときその人。0人・2人以上なら、取り違えないように止める。
    """
    if configured is not None:
        if configured not in user_ids:
            raise LookupError(f"ALLERGY_LOG_USER_ID={configured} の人が users にいません")
        return configured
    if len(user_ids) == 1:
        return user_ids[0]
    if not user_ids:
        raise LookupError("users が空です（db/init/005_users.sql を流したか確かめる）")
    raise LookupError("users が2人以上います。.env の ALLERGY_LOG_USER_ID でどの人かを指定する")


def resolve_user_id(conn, configured: int | None) -> int:
    """今の人（users.id）を返す。CLI・ダッシュボード・MCP の stdio・Lambda で使う（MCP の HTTP はログインした人）。"""
    ids = [r[0] for r in conn.execute("SELECT id FROM users ORDER BY id").fetchall()]
    return choose_user_id(configured, ids)


def user_id_for_cognito_sub(conn, sub: str) -> int | None:
    """Cognito の sub（ログインした人）に結び付けた users.id。登録していなければ None。"""
    row = conn.execute("SELECT id FROM users WHERE cognito_sub = %s", (sub,)).fetchone()
    return row[0] if row else None


def known_symptoms(conn, user_id: int) -> list[str]:
    """その人がこれまでに記録した症状名（よく使う順）。ほかの人の症状名は混ぜない。"""
    return [r[0] for r in conn.execute(
        """
        SELECT i.symptom FROM symptom_items i JOIN symptom_logs l ON l.id = i.symptom_log_id
        WHERE l.user_id = %s
        GROUP BY 1 ORDER BY count(*) DESC, 1
        """, (user_id,)).fetchall()]


def insert_symptom_items(conn, symptom_log_id: int, items: dict[str, int]) -> int:
    """症状ごとの3段階（0=なし 1=ちょっと 2=ひどい）を入れる。"""
    for symptom, level in items.items():
        conn.execute(
            "INSERT INTO symptom_items (symptom_log_id, symptom, level) VALUES (%s, %s, %s)",
            (symptom_log_id, symptom, level),
        )
    return len(items)


def insert_symptom(conn, *, user_id: int, symptoms: list[str], severity: int | None,
                   note: str | None = None, recorded_at: datetime | None = None,
                   medication_status: str = "unknown", medicine_name: str | None = None,
                   medicine_taken_at: datetime | None = None) -> int:
    row = conn.execute(
        """
        INSERT INTO symptom_logs
            (user_id, recorded_at, symptoms, severity, note,
             medication_status, medicine_name, medicine_taken_at)
        VALUES (%s, COALESCE(%s, now()), %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (user_id, recorded_at, symptoms, severity, note,
         medication_status, medicine_name, medicine_taken_at),
    ).fetchone()
    return row[0]


def upsert_hourly_weather(conn, rows: list[dict[str, Any]]) -> int:
    """1時間ごとの天気を入れる。同じ時刻があれば上書きする。"""
    for r in rows:
        conn.execute(
            """
            INSERT INTO hourly_weather
                (time, weather_code, temperature, humidity, precipitation,
                 wind_speed, wind_direction, pressure, pm2_5, pm10)
            VALUES (%(time)s, %(weather_code)s, %(temperature)s, %(humidity)s, %(precipitation)s,
                    %(wind_speed)s, %(wind_direction)s, %(pressure)s, %(pm2_5)s, %(pm10)s)
            ON CONFLICT (time) DO UPDATE SET
                weather_code = EXCLUDED.weather_code, temperature = EXCLUDED.temperature,
                humidity = EXCLUDED.humidity, precipitation = EXCLUDED.precipitation,
                wind_speed = EXCLUDED.wind_speed, wind_direction = EXCLUDED.wind_direction,
                pressure = EXCLUDED.pressure, pm2_5 = EXCLUDED.pm2_5, pm10 = EXCLUDED.pm10,
                fetched_at = now()
            """,
            r,
        )
    return len(rows)


def upsert_daily_weather(conn, rows: list[dict[str, Any]]) -> int:
    """日ごとの天気を入れる。同じ日があれば上書きする（今日の分は後で確定値に置き換わる）。"""
    for r in rows:
        conn.execute(
            """
            INSERT INTO daily_weather
                (date, weather_code, weather_text, temp_max, temp_min, precipitation_sum,
                 humidity_mean, wind_speed_max, wind_direction_dominant, pm2_5_mean,
                 at7_weather_code, at7_weather_text, at7_temperature, at7_humidity,
                 at7_wind_speed, at7_wind_direction, at7_pm2_5)
            VALUES (%(date)s, %(weather_code)s, %(weather_text)s, %(temp_max)s, %(temp_min)s,
                    %(precipitation_sum)s, %(humidity_mean)s, %(wind_speed_max)s,
                    %(wind_direction_dominant)s, %(pm2_5_mean)s,
                    %(at7_weather_code)s, %(at7_weather_text)s, %(at7_temperature)s, %(at7_humidity)s,
                    %(at7_wind_speed)s, %(at7_wind_direction)s, %(at7_pm2_5)s)
            ON CONFLICT (date) DO UPDATE SET
                weather_code = EXCLUDED.weather_code, weather_text = EXCLUDED.weather_text,
                temp_max = EXCLUDED.temp_max, temp_min = EXCLUDED.temp_min,
                precipitation_sum = EXCLUDED.precipitation_sum,
                humidity_mean = EXCLUDED.humidity_mean, wind_speed_max = EXCLUDED.wind_speed_max,
                wind_direction_dominant = EXCLUDED.wind_direction_dominant,
                pm2_5_mean = EXCLUDED.pm2_5_mean,
                at7_weather_code = EXCLUDED.at7_weather_code, at7_weather_text = EXCLUDED.at7_weather_text,
                at7_temperature = EXCLUDED.at7_temperature, at7_humidity = EXCLUDED.at7_humidity,
                at7_wind_speed = EXCLUDED.at7_wind_speed, at7_wind_direction = EXCLUDED.at7_wind_direction,
                at7_pm2_5 = EXCLUDED.at7_pm2_5, fetched_at = now()
            """,
            r,
        )
    return len(rows)


def insert_weather_snapshot(conn, symptom_log_id: int, snap: dict[str, Any]) -> int:
    row = conn.execute(
        """
        INSERT INTO weather_snapshots
            (symptom_log_id, observed_at, latitude, longitude, weather_text, weather_code,
             temperature, humidity, wind_speed, wind_direction, pressure,
             pm2_5, pm10, pollen, source, raw)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            symptom_log_id, snap["observed_at"], snap["latitude"], snap["longitude"],
            snap["weather_text"], snap["weather_code"], snap["temperature"], snap["humidity"],
            snap["wind_speed"], snap["wind_direction"], snap["pressure"],
            snap["pm2_5"], snap["pm10"],
            Jsonb(snap["pollen"]) if snap["pollen"] is not None else None,
            snap["source"], Jsonb(snap["raw"]),
        ),
    ).fetchone()
    return row[0]
