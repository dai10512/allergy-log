"""申告前の1時間ごとの天気（before.weather_before）を、本物の Postgres で確かめる通しの試験。

ALLERGY_LOG_PG_URL（使い捨ての Postgres。DB を作って消せる人）があるときだけ動く。.env は読まない。Open-Meteo には繋がない。
"""
from __future__ import annotations

import contextlib
import io
import os
import unittest
import uuid
from datetime import date, datetime, timedelta
from unittest import mock

from allergy_log.config import TZ, Config

URL = os.environ.get("ALLERGY_LOG_PG_URL")
AT = datetime(2026, 12, 27, 10, 38, tzinfo=TZ)
NOW = datetime(2026, 12, 27, 23, 0, tzinfo=TZ)


@unittest.skipUnless(URL, "ALLERGY_LOG_PG_URL があるときだけ動かす")
class BeforeSqlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from allergy_log import db_init, repository

        cls.name = f"al_before_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{cls.name}"')
        cls.conn = repository.connect(psycopg.conninfo.make_conninfo(URL, dbname=cls.name))
        with contextlib.redirect_stdout(io.StringIO()):
            db_init.migrate(cls.conn, db_init.init_files())

    @classmethod
    def tearDownClass(cls):
        import psycopg

        cls.conn.close()
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{cls.name}" WITH (FORCE)')

    def test_home_from_db_other_place_from_source(self):
        from allergy_log import before, repository

        conn = self.conn
        me = conn.execute("SELECT id FROM users").fetchone()[0]
        other = conn.execute("INSERT INTO users (name) VALUES ('other') RETURNING id").fetchone()[0]
        nago = repository.upsert_area(conn, code="47209", name="沖縄県名護市", latitude=26.592, longitude=127.977)
        naha = repository.upsert_area(conn, code="47201", name="沖縄県那覇市", latitude=26.212, longitude=127.679)

        def add(user_id, at, area, level="severe"):
            log_id = repository.insert_symptom(conn, user_id=user_id, symptoms=["鼻の症状"], severity=None,
                                               recorded_at=at, area_id=area.id if area else None)
            repository.insert_symptom_items(conn, log_id, {"鼻の症状": level})
            return log_id

        old = add(me, AT - timedelta(days=30), nago)
        away = add(me, AT - timedelta(days=1), naha, "mild")
        home = add(me, AT, nago)
        theirs = add(other, AT, nago)
        blank = {"weather_code": None, "temperature": None, "wind_speed": None, "wind_direction": None,
                 "pressure": None, "pm2_5": None, "pm10": None}
        repository.upsert_hourly_weather(conn, nago.id, [
            {**blank, "time": t, "humidity": 80, "precipitation": 1.5 if t.hour == 23 else 0} for t in before.window(AT)])
        conn.commit()
        before_rows = conn.execute("SELECT count(*) FROM hourly_weather").fetchone()

        fetch = mock.Mock(return_value={t: {"precipitation": 0.0, "humidity": 60}
                                        for t in before.window(AT - timedelta(days=1))})
        out = before.weather_before(conn, Config(database_url="x"), user_id=me, days=14, now=NOW, fetch=fetch)

        ids = [r["id"] for r in out["records"]]
        self.assertEqual(ids, [away, home])  # 期間の外（old）と、ほかの人（theirs）の記録は入らない
        self.assertNotIn(old, ids)
        self.assertNotIn(theirs, ids)
        fetch.assert_called_once_with(26.212, 127.679, date(2026, 12, 25), date(2026, 12, 26),
                                      timeout=before.FETCH_TIMEOUT_SEC)  # 住まいの分は DB だけで足りる
        a, h = out["records"]
        self.assertEqual((a["place"], a["levels"], a["hours_since_rain"]), ("沖縄県那覇市", {"鼻の症状": "少しある"}, None))
        self.assertEqual((h["place"], h["levels"], h["hours_since_rain"], h["rain_total_mm"]),
                         ("沖縄県名護市", {"鼻の症状": "つらい"}, 11.6, 1.5))
        self.assertEqual(h["hourly"]["humidity_pct"], [80] * 24)
        self.assertEqual(conn.execute("SELECT count(*) FROM hourly_weather").fetchone(), before_rows)  # 取った分は貯めない


if __name__ == "__main__":
    unittest.main()
