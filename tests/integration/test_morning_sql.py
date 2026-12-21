"""朝の平均の天気（web.MORNING_SQL）を本物の Postgres で確かめる通しの試験（Issue #46）。

ALLERGY_LOG_PG_URL（使い捨ての Postgres。DB を作って消せる人）があるときだけ動く。.env は読まない。
試験用の DB を作って db_init --migrate で表を作り、hourly_weather にダミーの値を入れて、重み（7時=3・6/8時=2・5/9時=1）、
風向きのベクトル平均（北をまたぐ）、丸めて 360 になったら 0、を確かめる。試験用の DB は最後に消す。

    ALLERGY_LOG_PG_URL=postgresql://allergy:...@127.0.0.1:55432/allergy_log \\
      PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_morning_sql -v
"""
from __future__ import annotations

import contextlib
import io
import math
import os
import unittest
import uuid
from datetime import date
from decimal import Decimal

URL = os.environ.get("ALLERGY_LOG_PG_URL")
WEIGHT = {5: 1, 6: 2, 7: 3, 8: 2, 9: 1}


def expected_mean(values: dict[int, float | None], digits: int | None) -> Decimal | None:
    pairs = [(WEIGHT[hh], v) for hh, v in values.items() if hh in WEIGHT and v is not None]
    if not pairs:
        return None
    mean = sum(w * v for w, v in pairs) / sum(w for w, _ in pairs)
    return Decimal(str(round(mean, digits))) if digits else Decimal(round(mean))


def expected_direction(values: dict[int, int | None]) -> int:
    pairs = [(WEIGHT[hh], v) for hh, v in values.items() if hh in WEIGHT and v is not None]
    s = sum(w * math.sin(math.radians(v)) for w, v in pairs)
    c = sum(w * math.cos(math.radians(v)) for w, v in pairs)
    return round((math.degrees(math.atan2(s, c)) + 360) % 360) % 360


@unittest.skipUnless(URL, "ALLERGY_LOG_PG_URL があるときだけ動かす")
class MorningSqlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from allergy_log import db_init, repository

        cls.name = f"al_am_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{cls.name}"')
        cls.url = psycopg.conninfo.make_conninfo(URL, dbname=cls.name)
        cls.conn = repository.connect(cls.url)
        with contextlib.redirect_stdout(io.StringIO()):
            db_init.migrate(cls.conn, db_init.init_files())
        cls.area = cls.conn.execute("SELECT id FROM areas WHERE code IS NULL").fetchone()[0]

    @classmethod
    def tearDownClass(cls):
        import psycopg

        cls.conn.close()
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{cls.name}" WITH (FORCE)')

    def put(self, day: str, rows: dict[int, dict]) -> None:
        for hh, r in rows.items():
            self.conn.execute(
                "INSERT INTO hourly_weather (area_id, time, temperature, humidity, wind_speed, wind_direction, pm2_5, dust,"
                " weather_code) VALUES (%(a)s, (%(d)s::date + make_interval(hours => %(h)s)) AT TIME ZONE 'Asia/Tokyo',"
                " %(t)s, %(hu)s, %(ws)s, %(wd)s, %(pm)s, %(du)s, %(wc)s)",
                {"a": self.area, "d": day, "h": hh, "t": r.get("t"), "hu": r.get("hu"), "ws": r.get("ws"),
                 "wd": r.get("wd"), "pm": r.get("pm"), "du": r.get("du"), "wc": r.get("wc")})
        self.conn.commit()

    def morning(self, start: str, end: str) -> dict:
        from psycopg.rows import dict_row
        from allergy_log import web

        with self.conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(web.MORNING_SQL, {"area_id": self.area, "start": start, "end": end}).fetchall()
        return {str(r["day"]): r for r in rows}

    def test_weights_and_north(self):
        rows = {
            4: {"t": 99, "hu": 99, "wd": 180, "pm": 999, "wc": 95},   # 5〜9時の外は数えない
            5: {"t": 10, "hu": 40, "ws": 1.0, "wd": 350, "pm": 10, "du": 1},
            6: {"t": 20, "hu": 50, "ws": 2.0, "wd": 10, "pm": None, "du": 2},
            7: {"t": 30, "hu": 60, "ws": 3.0, "wd": 0, "pm": 30, "du": None, "wc": 61},
            8: {"t": 40, "hu": 70, "ws": 4.0, "wd": 20, "pm": 40, "du": 4},
            9: {"t": 50, "hu": 80, "ws": 5.0, "wd": 340, "pm": 50, "du": 5},
            10: {"t": -99, "hu": 0, "wd": 180, "pm": 999, "wc": 3},
        }
        self.put("2026-03-01", rows)
        r = self.morning("2026-03-01", "2026-03-01")["2026-03-01"]
        col = lambda k: {hh: v.get(k) for hh, v in rows.items()}  # noqa: E731
        self.assertEqual(r["temperature"], Decimal("30.0"))  # (10+40+90+80+50)/9
        self.assertEqual(r["temperature"], expected_mean(col("t"), 1))
        self.assertEqual(r["humidity"], expected_mean(col("hu"), None))
        self.assertEqual(r["wind_speed"], expected_mean(col("ws"), 1))
        self.assertEqual(r["pm2_5"], expected_mean(col("pm"), 1))   # 値のない6時は、重みからも外す
        self.assertEqual(r["dust"], expected_mean(col("du"), 1))
        self.assertEqual(int(r["wind_direction"]), expected_direction(col("wd")))
        self.assertLess(int(r["wind_direction"]), 10)  # 北をまたいでも 180 度あたりにならない
        self.assertEqual(r["weather_code"], 61)  # 7時の値

    def test_round_to_360_becomes_0(self):
        rows = {6: {"wd": 0}, 7: {"wd": 359}, 8: {"wd": 0}}  # ベクトル平均は 359.57 度 → 丸めると 360 → 0
        self.put("2026-03-02", rows)
        r = self.morning("2026-03-02", "2026-03-02")["2026-03-02"]
        self.assertEqual(int(r["wind_direction"]), 0)
        self.assertIsNone(r["temperature"])
        self.assertIsNone(r["weather_code"])

    def test_attach_morning(self):
        from types import SimpleNamespace
        from allergy_log import web

        self.put("2026-03-03", {7: {"t": 12.3, "wd": 90, "wc": 0}})
        home = SimpleNamespace(id=self.area)  # attach_morning は住まいの id だけを使う
        data = {"daily": [{"day": date(2026, 3, 3)}]}
        with self.assertNoLogs("allergy_log.web", "WARNING"):
            web.attach_morning(self.conn, home, data)
        self.assertEqual(data["daily"][0]["am"]["temperature"], Decimal("12.3"))
        self.assertEqual(data["daily"][0]["am"]["wind_direction"], 90)


if __name__ == "__main__":
    unittest.main()
