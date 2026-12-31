"""Postgres への書き込み。API には依存しない。

接続（conn）は呼び出し側から渡す。Lambda では、ハンドラの外で1回だけ接続して使い回せる。
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

# 症状の段階。DB は ENUM symptom_level（none < mild < severe）。入出力（MCP・画面）は日本語の言葉。値なし（None）は
# 「薬のあとなどで分からない・参考にならない」で、「なし」とは別物（集計・グラフ・分析では数えない）
LEVEL_NAMES = ("none", "mild", "severe")  # 小さい順
LEVEL_WORDS = {"none": "なし", "mild": "少しある", "severe": "つらい"}
LEVELS = {w: k for k, w in LEVEL_WORDS.items()}  # 言葉 → DB の値
LEVEL_HELP = "なし／少しある／つらい（分からない・参考にならないときは null）"


def level_from_word(value: Any) -> str | None:
    """入力の言葉（なし／少しある／つらい）を DB の値にする。None は値なし。数字や別の言葉は ValueError。"""
    if value is None:
        return None
    if isinstance(value, str) and value.strip() in LEVELS:
        return LEVELS[value.strip()]
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        raise ValueError(f"段階は数字（0〜2）では渡せません。言葉で渡す: {LEVEL_HELP}")
    raise ValueError(f"段階は {LEVEL_HELP} のどれか: {value}")


def level_word(db_value: str | None) -> str | None:
    """DB の値を言葉にする（None はそのまま None）。知らない値は、落とさずに None（値なし）にしてログに警告する。

    ENUM に値を足して、ここを直し忘れたときや、古い jsonb に残った値など。1件のせいで画面・MCP 全体を落とさない。
    """
    if db_value is None:
        return None
    word = LEVEL_WORDS.get(db_value)
    if word is None:
        log.warning("知らない段階の値です。値なしとして扱います（%r）", db_value)
    return word


def words_of_levels(levels: dict[str, str | None] | None) -> dict[str, str | None] | None:
    """{症状: DB の値} を {症状: 言葉} にする。"""
    return None if levels is None else {k: level_word(v) for k, v in levels.items()}


def localize_row(row: dict[str, Any]) -> dict[str, Any]:
    """ビュー・集計の1行の levels・max_level を言葉にする（その行を書き換えて返す）。"""
    if "levels" in row:
        row["levels"] = words_of_levels(row["levels"])
    if "max_level" in row:
        row["max_level"] = level_word(row["max_level"])
    return row


def max_level(values) -> str | None:
    """段階（DB の値）の最大。None（値なし）は数えず、全部 None（または空）なら None。"""
    known = [v for v in values if v is not None]
    return max(known, key=LEVEL_NAMES.index) if known else None


def level_score(db_or_word: str | None) -> int | None:
    """グラフなどの表示用の数（none=0, mild=1, severe=2）。言葉でも DB の値でもよい。値なしは None（点を打たない）。"""
    if db_or_word is None:
        return None
    return LEVEL_NAMES.index(LEVELS.get(db_or_word, db_or_word))


SECRET_ARN_ENV = "POSTGRES_SECRET_ARN"  # RDS が作るパスワードの秘密（infra/app/ecs.tf）。手元では入れない
_fresh_login: dict[str, str] = {}  # 取り直したユーザー名・パスワード。プロセスの中だけに持つ


def _fetch_login(secret_arn: str) -> dict[str, str]:
    """今のユーザー名・パスワードを Secrets Manager から取る。権限は ECS のタスクロール。"""
    import boto3  # AWS で動かすときだけ要る
    from botocore.config import Config

    client = boto3.client("secretsmanager", region_name=secret_arn.split(":")[3],
                          config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}))
    secret = json.loads(client.get_secret_value(SecretId=secret_arn)["SecretString"])
    return {"user": secret["username"], "password": secret["password"]}


def _connect_with_fresh_login(database_url: str, **kwargs) -> psycopg.Connection:
    """繋ぐ。RDS は7日ごとにパスワードを替えるので、認証で断られたら、取り直して1回だけ繋ぎ直す（Issue 61）。"""
    try:
        return psycopg.connect(database_url, **{**kwargs, **_fresh_login})
    except psycopg.OperationalError as e:
        secret_arn = os.environ.get(SECRET_ARN_ENV)
        if not secret_arn or "password authentication failed" not in str(e):
            raise
        try:
            login = _fetch_login(secret_arn)
        except Exception as fetch_error:  # noqa: BLE001  元の失敗を返す。秘密の中身はログに出さない
            log.warning("DB のパスワードを取り直せませんでした（%s）", type(fetch_error).__name__)
            raise e from None
    conn = psycopg.connect(database_url, **{**kwargs, **login})
    _fresh_login.update(login)
    log.info("DB のパスワードが替わっていたので、取り直して繋ぎました")
    return conn


def connect(database_url: str, **kwargs) -> psycopg.Connection:
    """DB に繋ぐ。セッションのタイムゾーンを日本時間に固定する（日付の区切りが DB サーバーの設定に左右されないように）。"""
    try:
        return _connect_with_fresh_login(database_url, options="-c TimeZone=Asia/Tokyo", **kwargs)
    except psycopg.OperationalError as e:
        log.warning("DB に繋がりませんでした（%s）", type(e).__name__)  # この文をアラームが数える（infra/app/alarms.tf）
        raise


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


def consented_user_id(conn, sub: str, terms_version: str) -> int | None:
    """Cognito の sub に結び付けた users.id。ただし terms_version の規約に同意している人だけ（ほかは None）。"""
    row = conn.execute("""
        SELECT u.id FROM users u JOIN consents c ON c.user_id = u.id
        WHERE u.cognito_sub = %s AND c.terms_version = %s
        """, (sub, terms_version)).fetchone()
    return row[0] if row else None


def add_pending_consent(conn, code_challenge: str, terms_version: str, keep_minutes: int) -> None:
    """同意画面で同意した手続きを残す。古い（keep_minutes より前の）行は、ついでに消す。コミットは呼び出し側。"""
    conn.execute("DELETE FROM pending_consents WHERE created_at < now() - make_interval(mins => %s)", (keep_minutes,))
    conn.execute("""
        INSERT INTO pending_consents (code_challenge, terms_version) VALUES (%s, %s)
        ON CONFLICT (code_challenge) DO UPDATE SET terms_version = EXCLUDED.terms_version, created_at = now()
        """, (code_challenge, terms_version))


def take_pending_consent(conn, code_challenge: str, keep_minutes: int) -> str | None:
    """同意画面で残した手続きを取り出して消す（1回きり）。古い・ないなら None。返すのは同意した版。"""
    row = conn.execute("""
        DELETE FROM pending_consents
        WHERE code_challenge = %s AND created_at >= now() - make_interval(mins => %s)
        RETURNING terms_version
        """, (code_challenge, keep_minutes)).fetchone()
    return row[0] if row else None


def ensure_user_for_sub(conn, sub: str) -> int:
    """sub の人の users.id。いなければ作る（名前なし）。コミットは呼び出し側。"""
    row = conn.execute("SELECT id FROM users WHERE cognito_sub = %s", (sub,)).fetchone()
    if row:  # 先に探す（INSERT ... ON CONFLICT は、ぶつかるたびに id の番号を空で使う）
        return row[0]
    return conn.execute("""
        INSERT INTO users (cognito_sub) VALUES (%s)
        ON CONFLICT (cognito_sub) DO UPDATE SET cognito_sub = EXCLUDED.cognito_sub
        RETURNING id
        """, (sub,)).fetchone()[0]


def add_consent(conn, user_id: int, terms_version: str) -> None:
    conn.execute("INSERT INTO consents (user_id, terms_version) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                 (user_id, terms_version))


@dataclass(frozen=True)
class Area:
    """住まいの地域（areas の1行）。座標が None なのは既定の地点（.env の LOCATION_LAT・LOCATION_LON を使う）。"""
    id: int
    name: str
    latitude: float | None
    longitude: float | None

    def location(self, default_lat: float | None, default_lon: float | None) -> tuple[float, float] | None:
        """天気を取る座標。既定の地点で .env も空なら None（天気は取らない）。"""
        if self.latitude is not None and self.longitude is not None:
            return self.latitude, self.longitude
        if default_lat is not None and default_lon is not None:
            return default_lat, default_lon
        return None


def _area(row) -> Area:
    lat, lon = row[2], row[3]
    return Area(row[0], row[1], float(lat) if lat is not None else None, float(lon) if lon is not None else None)


def user_area(conn, user_id: int) -> Area | None:
    """その人の住まい。登録していなければ None。"""
    row = conn.execute(
        """
        SELECT a.id, a.name, a.latitude, a.longitude
        FROM users u JOIN areas a ON a.id = u.area_id WHERE u.id = %s
        """, (user_id,)).fetchone()
    return _area(row) if row else None


def areas_in_use(conn) -> list[Area]:
    """だれかの住まいになっている地域（毎日の天気を取る先）。"""
    return [_area(r) for r in conn.execute(
        """
        SELECT a.id, a.name, a.latitude, a.longitude FROM areas a
        WHERE EXISTS (SELECT 1 FROM users u WHERE u.area_id = a.id) ORDER BY a.id
        """).fetchall()]


def area_by_code(conn, code: str) -> Area | None:
    """場所のコード（area.Place.code。市区町村は「47209」、地名までは「47209:屋部」）で areas を引く。なければ None。"""
    row = conn.execute("SELECT id, name, latitude, longitude FROM areas WHERE code = %s", (code,)).fetchone()
    return _area(row) if row else None


def upsert_area(conn, *, code: str, name: str, latitude: float, longitude: float) -> Area:
    """場所を areas に入れる（あれば名前・座標を新しくする）。"""
    row = conn.execute(
        """
        INSERT INTO areas (code, name, latitude, longitude) VALUES (%s, %s, %s, %s)
        ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name,
            latitude = EXCLUDED.latitude, longitude = EXCLUDED.longitude
        RETURNING id, name, latitude, longitude
        """, (code, name, latitude, longitude)).fetchone()
    return _area(row)


def set_user_area(conn, user_id: int, area_id: int) -> None:
    conn.execute("UPDATE users SET area_id = %s WHERE id = %s", (area_id, user_id))


def has_weather_days(conn, area_id: int, since, until) -> bool:
    """その地域の天気が since〜until（日付・両端を含む）の毎日、日ごと・1時間ごとの両方にそろっているか。

    住まいの登録で過去の天気を取り直すかを決める。毎日の取得は直近3日だけなので、初回の取得が失敗した・
    住む人がいない間に取得が止まって穴が空いた、といった欠けは、ここで見つけて取り直す。
    """
    return conn.execute(
        """
        SELECT (SELECT count(DISTINCT date) FROM daily_weather
                 WHERE area_id = %(a)s AND date BETWEEN %(s)s AND %(u)s) = %(u)s::date - %(s)s::date + 1
           AND (SELECT count(DISTINCT (time AT TIME ZONE 'Asia/Tokyo')::date) FROM hourly_weather
                 WHERE area_id = %(a)s AND time >= %(s)s::date::timestamptz
                   AND time < (%(u)s::date + 1)::timestamptz) = %(u)s::date - %(s)s::date + 1
        """, {"a": area_id, "s": since, "u": until}).fetchone()[0]


def user_records(conn, user_id: int) -> list[dict[str, Any]]:
    """その人の記録のすべて（天気・場所つき。古い順）。書き出し用。ほかの人の分は混ぜない。"""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT * FROM symptom_with_weather WHERE user_id = %s ORDER BY recorded_at, id", (user_id,)).fetchall()
    return [localize_row(r) for r in rows]


def records_with_area(conn, user_id: int, since: datetime) -> list[dict[str, Any]]:
    """since からの、その人の記録（id・recorded_at・levels）と、答えた場所 area（なければ None）。古い順。"""
    rows = conn.execute(
        """
        SELECT v.id, v.recorded_at, v.levels, a.id, a.name, a.latitude, a.longitude
        FROM symptom_with_weather v LEFT JOIN areas a ON a.id = v.area_id
        WHERE v.user_id = %s AND v.recorded_at >= %s
        ORDER BY v.recorded_at, v.id
        """, (user_id, since)).fetchall()
    return [localize_row({"id": r[0], "recorded_at": r[1], "levels": r[2],
                          "area": _area(r[3:]) if r[3] is not None else None}) for r in rows]


def hourly_between(conn, area_id: int, start: datetime, end: datetime) -> dict[datetime, dict[str, Any]]:
    """その地域の、start〜end（両端を含む）の貯めてある1時間ごとの雨量と湿度。ない時刻は入らない。"""
    return {r[0]: {"precipitation": r[1], "humidity": r[2]} for r in conn.execute(
        """
        SELECT time, precipitation, humidity FROM hourly_weather
        WHERE area_id = %s AND time BETWEEN %s AND %s
        """, (area_id, start, end)).fetchall()}


def count_user_records(conn, user_id: int) -> int:
    return conn.execute("SELECT count(*) FROM symptom_logs WHERE user_id = %s", (user_id,)).fetchone()[0]


def delete_user_records(conn, user_id: int) -> int:
    """その人の記録をすべて消す（症状の段階・記録の天気も ON DELETE CASCADE で消える）。消した件数を返す。

    人（users の行）と住まいの登録は残す。コミットは呼び出し側。
    """
    return conn.execute("DELETE FROM symptom_logs WHERE user_id = %s", (user_id,)).rowcount


def delete_user(conn, user_id: int, cognito_sub: str) -> bool:
    """人（users の行）を消す。id と cognito_sub の両方が合う行だけ。消したら True。

    同意の記録（consents）は ON DELETE CASCADE で消える。記録は先に消しておく。コミットは呼び出し側。
    """
    return conn.execute("DELETE FROM users WHERE id = %s AND cognito_sub = %s", (user_id, cognito_sub)).rowcount == 1


def user_record(conn, user_id: int, record_id: int) -> dict[str, Any] | None:
    """その人の記録1件（天気・場所つき）。ほかの人の記録・ない id は None。"""
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM symptom_with_weather WHERE id = %s AND user_id = %s",
                          (record_id, user_id)).fetchone()
    return localize_row(row) if row else None


def update_symptom_log(conn, user_id: int, record_id: int, *, items: dict[str, str | None] | None = None,
                       note: str | None = None, set_note: bool = False) -> bool:
    """その人の記録1件の、段階（items を丸ごと入れ替え）・メモを直す。None の項目は変えない。

    メモは set_note=True のときだけ note（None なら消す）に置き換える。
    古い severity 列（CLI・Lambda の昔の記録だけが持つ）は触らない。画面と MCP の段階は symptom_items から計算する。
    その人の記録でなければ何もせず False。コミットは呼び出し側。
    """
    owned = conn.execute("SELECT 1 FROM symptom_logs WHERE id = %s AND user_id = %s FOR UPDATE",
                         (record_id, user_id)).fetchone()
    if owned is None:
        return False
    sets, args = [], []
    if items is not None:
        sets.append("symptoms = %s")
        args.append([k for k, v in items.items() if v in ("mild", "severe")])
        conn.execute("DELETE FROM symptom_items WHERE symptom_log_id = %s", (record_id,))
        insert_symptom_items(conn, record_id, items)
    if set_note:
        sets.append("note = %s")
        args.append(note)
    if sets:
        conn.execute(f"UPDATE symptom_logs SET {', '.join(sets)} WHERE id = %s AND user_id = %s",
                     (*args, record_id, user_id))
    return True


def delete_user_record(conn, user_id: int, record_id: int) -> int:
    """その人の記録1件を消す（段階・記録の天気も消える）。消した件数（0 か 1）を返す。コミットは呼び出し側。"""
    return conn.execute("DELETE FROM symptom_logs WHERE id = %s AND user_id = %s",
                        (record_id, user_id)).rowcount


def known_symptoms(conn, user_id: int) -> list[str]:
    """その人がこれまでに記録した症状名（よく使う順）。ほかの人の症状名は混ぜない。"""
    return [r[0] for r in conn.execute(
        """
        SELECT i.symptom FROM symptom_items i JOIN symptom_logs l ON l.id = i.symptom_log_id
        WHERE l.user_id = %s
        GROUP BY 1 ORDER BY count(*) DESC, 1
        """, (user_id,)).fetchall()]


def insert_symptom_items(conn, symptom_log_id: int, items: dict[str, str | None]) -> int:
    """症状ごとの3段階（DB の値 none/mild/severe。None は値なし）を入れる。"""
    for symptom, level in items.items():
        conn.execute(
            "INSERT INTO symptom_items (symptom_log_id, symptom, level) VALUES (%s, %s, %s::symptom_level)",
            (symptom_log_id, symptom, level),
        )
    return len(items)


def insert_symptom(conn, *, user_id: int, symptoms: list[str], severity: int | None,
                   note: str | None = None, recorded_at: datetime | None = None,
                   medicine_name: str | None = None,
                   medicine_taken_at: datetime | None = None, area_id: int | None = None) -> int:
    """症状を1件入れる。area_id は答えた場所（areas.id）。None は場所なし（住まいも未登録）。

    medication_status（薬の前後）はもう記録しない。列は前の記録のために残してあり、新しい行は DB の既定（unknown）になる。
    """
    row = conn.execute(
        """
        INSERT INTO symptom_logs
            (user_id, recorded_at, symptoms, severity, note,
             medicine_name, medicine_taken_at, area_id)
        VALUES (%s, COALESCE(%s, now()), %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (user_id, recorded_at, symptoms, severity, note,
         medicine_name, medicine_taken_at, area_id),
    ).fetchone()
    return row[0]


def upsert_hourly_weather(conn, area_id: int, rows: list[dict[str, Any]]) -> int:
    """1時間ごとの天気を、その地域の分として入れる。同じ時刻があれば上書きする。"""
    for r in rows:
        conn.execute(
            """
            INSERT INTO hourly_weather
                (area_id, time, weather_code, temperature, humidity, precipitation,
                 wind_speed, wind_direction, pressure, pm2_5, pm10, dust)
            VALUES (%(area_id)s, %(time)s, %(weather_code)s, %(temperature)s, %(humidity)s, %(precipitation)s,
                    %(wind_speed)s, %(wind_direction)s, %(pressure)s, %(pm2_5)s, %(pm10)s, %(dust)s)
            ON CONFLICT (area_id, time) DO UPDATE SET
                weather_code = EXCLUDED.weather_code, temperature = EXCLUDED.temperature,
                humidity = EXCLUDED.humidity, precipitation = EXCLUDED.precipitation,
                wind_speed = EXCLUDED.wind_speed, wind_direction = EXCLUDED.wind_direction,
                pressure = EXCLUDED.pressure, pm2_5 = EXCLUDED.pm2_5, pm10 = EXCLUDED.pm10,
                dust = EXCLUDED.dust, fetched_at = now()
            """,
            {"dust": None, **r, "area_id": area_id},
        )
    return len(rows)


def upsert_daily_weather(conn, area_id: int, rows: list[dict[str, Any]]) -> int:
    """日ごとの天気を、その地域の分として入れる。同じ日があれば上書きする（今日の分は後で確定値に置き換わる）。"""
    for r in rows:
        conn.execute(
            """
            INSERT INTO daily_weather
                (area_id, date, weather_code, weather_text, temp_max, temp_min, precipitation_sum,
                 humidity_mean, wind_speed_max, wind_direction_dominant, pm2_5_mean,
                 at7_weather_code, at7_weather_text, at7_temperature, at7_humidity,
                 at7_wind_speed, at7_wind_direction, at7_pm2_5, dust_mean, at7_dust)
            VALUES (%(area_id)s, %(date)s, %(weather_code)s, %(weather_text)s, %(temp_max)s, %(temp_min)s,
                    %(precipitation_sum)s, %(humidity_mean)s, %(wind_speed_max)s,
                    %(wind_direction_dominant)s, %(pm2_5_mean)s,
                    %(at7_weather_code)s, %(at7_weather_text)s, %(at7_temperature)s, %(at7_humidity)s,
                    %(at7_wind_speed)s, %(at7_wind_direction)s, %(at7_pm2_5)s, %(dust_mean)s, %(at7_dust)s)
            ON CONFLICT (area_id, date) DO UPDATE SET
                weather_code = EXCLUDED.weather_code, weather_text = EXCLUDED.weather_text,
                temp_max = EXCLUDED.temp_max, temp_min = EXCLUDED.temp_min,
                precipitation_sum = EXCLUDED.precipitation_sum,
                humidity_mean = EXCLUDED.humidity_mean, wind_speed_max = EXCLUDED.wind_speed_max,
                wind_direction_dominant = EXCLUDED.wind_direction_dominant,
                pm2_5_mean = EXCLUDED.pm2_5_mean,
                at7_weather_code = EXCLUDED.at7_weather_code, at7_weather_text = EXCLUDED.at7_weather_text,
                at7_temperature = EXCLUDED.at7_temperature, at7_humidity = EXCLUDED.at7_humidity,
                at7_wind_speed = EXCLUDED.at7_wind_speed, at7_wind_direction = EXCLUDED.at7_wind_direction,
                at7_pm2_5 = EXCLUDED.at7_pm2_5,
                dust_mean = EXCLUDED.dust_mean, at7_dust = EXCLUDED.at7_dust, fetched_at = now()
            """,
            {"dust_mean": None, "at7_dust": None, **r, "area_id": area_id},
        )
    return len(rows)


def upsert_daily_pollen(conn, area_id: int, rows: list[dict[str, Any]]) -> int:
    """日ごとの花粉（その日の分だけ）を、その地域の分として入れる。同じ日・種類があれば上書きする。"""
    for r in rows:
        conn.execute(
            """
            INSERT INTO daily_pollen (area_id, date, kind, code, display_name, upi, category, in_season)
            VALUES (%(area_id)s, %(date)s, %(kind)s, %(code)s, %(display_name)s, %(upi)s, %(category)s,
                    %(in_season)s)
            ON CONFLICT (area_id, date, kind, code) DO UPDATE SET
                display_name = EXCLUDED.display_name, upi = EXCLUDED.upi, category = EXCLUDED.category,
                in_season = EXCLUDED.in_season, fetched_at = now()
            """,
            {**r, "area_id": area_id},
        )
    return len(rows)


def delete_old_pollen(conn, before) -> int:
    """before より前の日の花粉を消す（Google の規約で、当日の予報の値は365日まで）。"""
    return conn.execute("DELETE FROM daily_pollen WHERE date < %s", (before,)).rowcount


def pollen_by_day(conn, pairs) -> dict[tuple[int, Any], list[dict[str, Any]]]:
    """(area_id, date) の組ごとの花粉の行。pairs が空なら空。"""
    pairs = sorted({(a, d) for a, d in pairs if a is not None and d is not None})
    if not pairs:
        return {}
    out: dict[tuple[int, Any], list[dict[str, Any]]] = {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT p.area_id, p.date, p.kind, p.code, p.display_name, p.upi, p.category, p.in_season
            FROM daily_pollen p
            JOIN unnest(%s::bigint[], %s::date[]) AS q(area_id, date) USING (area_id, date)
            ORDER BY p.area_id, p.date, p.kind DESC, p.code
            """,
            ([a for a, _ in pairs], [d for _, d in pairs]),
        )
        for area_id, day, kind, code, name, upi, category, in_season in cur.fetchall():
            out.setdefault((area_id, day), []).append({
                "kind": kind, "code": code, "display_name": name, "upi": upi,
                "category": category, "in_season": in_season})
    return out


def logs_without_weather(conn, since, settled_minutes: int = 5) -> list[tuple[int, Any, Area]]:
    """since より後の記録のうち、天気がまだないもの（記録の id・時刻・場所）。古い順。

    場所のない記録（住まいが未登録だった）は、天気を取る地点がないので含めない。
    入れてから settled_minutes 分たっていない記録は、記録のときの天気の取得の途中かもしれないので含めない。
    """
    rows = conn.execute(
        """
        SELECT s.id, s.recorded_at, a.id, a.name, a.latitude, a.longitude
        FROM symptom_logs s
        JOIN areas a ON a.id = s.area_id
        LEFT JOIN weather_snapshots w ON w.symptom_log_id = s.id
        WHERE w.id IS NULL AND s.recorded_at >= %s
          AND s.created_at < now() - make_interval(mins => %s)
        ORDER BY s.recorded_at
        """, (since, settled_minutes)).fetchall()
    return [(r[0], r[1], _area(r[2:])) for r in rows]


def insert_weather_snapshot(conn, symptom_log_id: int, snap: dict[str, Any]) -> int | None:
    """記録の天気を入れる。すでにあれば何もせず None（記録のときと取り直しが同時に入れたとき）。"""
    row = conn.execute(
        """
        INSERT INTO weather_snapshots
            (symptom_log_id, observed_at, latitude, longitude, weather_text, weather_code,
             temperature, humidity, wind_speed, wind_direction, pressure,
             pm2_5, pm10, dust, pollen, source, raw)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (symptom_log_id) DO NOTHING
        RETURNING id
        """,
        (
            symptom_log_id, snap["observed_at"], snap["latitude"], snap["longitude"],
            snap["weather_text"], snap["weather_code"], snap["temperature"], snap["humidity"],
            snap["wind_speed"], snap["wind_direction"], snap["pressure"],
            snap["pm2_5"], snap["pm10"], snap.get("dust"),
            Jsonb(snap["pollen"]) if snap["pollen"] is not None else None,
            snap["source"], Jsonb(snap["raw"]),
        ),
    ).fetchone()
    return row[0] if row else None
