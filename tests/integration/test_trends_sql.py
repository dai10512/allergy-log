"""画面の「AI に聞く」と MCP の傾向の道具が、同じ記録から同じ数字を出すことを、本物の Postgres で確かめる通しの試験。

ALLERGY_LOG_PG_URL（使い捨ての Postgres。DB を作って消せる人）があるときだけ動く。.env は読まない。Bedrock・Open-Meteo には繋がない。
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import unittest
import uuid
from datetime import datetime, time, timedelta
from unittest import mock

from allergy_log.config import TZ, Config, today_jst

URL = os.environ.get("ALLERGY_LOG_PG_URL")


@unittest.skipUnless(URL, "ALLERGY_LOG_PG_URL があるときだけ動かす")
class TrendsSqlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from allergy_log import db_init, repository

        cls.name = f"al_trends_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{cls.name}"')
        cls.db_url = psycopg.conninfo.make_conninfo(URL, dbname=cls.name)
        cls.conn = repository.connect(cls.db_url)
        with contextlib.redirect_stdout(io.StringIO()):
            db_init.migrate(cls.conn, db_init.init_files())

    @classmethod
    def tearDownClass(cls):
        import psycopg

        cls.conn.close()
        with psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{cls.name}" WITH (FORCE)')

    def test_page_and_mcp_agree(self):
        from allergy_log import agent, mcp_server, repository, web

        conn = self.conn
        me = conn.execute("SELECT id FROM users").fetchone()[0]
        other = conn.execute("INSERT INTO users (name) VALUES ('other') RETURNING id").fetchone()[0]
        home = repository.upsert_area(conn, code="47209", name="沖縄県名護市", latitude=26.592, longitude=127.977)
        conn.execute("UPDATE users SET area_id = %s", (home.id,))
        blank = dict.fromkeys((
            "weather_code", "weather_text", "temp_max", "temp_min", "humidity_mean", "wind_speed_max",
            "wind_direction_dominant", "pm2_5_mean", "dust_mean", "at7_weather_code", "at7_weather_text",
            "at7_temperature", "at7_wind_speed", "at7_wind_direction", "at7_pm2_5", "at7_dust"))
        for back in range(20):
            day, wet = today_jst() - timedelta(days=back), back % 2 == 0
            repository.upsert_daily_weather(conn, home.id, [
                {**blank, "date": day, "at7_humidity": 85 if wet else 55, "precipitation_sum": 3 if back % 4 == 0 else 0}])
            for user, level in ((me, "severe" if wet else "none"), (other, "mild")):
                at = datetime.combine(day, time(0, 0), TZ)
                log_id = repository.insert_symptom(conn, user_id=user, symptoms=["鼻水"], severity=None,
                                                   recorded_at=at, area_id=home.id)
                repository.insert_symptom_items(conn, log_id, {"鼻水": level})
        conn.commit()

        args = {"symptom": "鼻水", "conditions": [{"field": "humidity", "min": 70}]}

        async def call(name, a):
            r = await mcp_server.mcp.call_tool(name, a)
            return r.structured_content if hasattr(r, "structured_content") else r[1]

        with mock.patch.object(mcp_server, "_config", Config(database_url=self.db_url, user_id=me)):
            for period, kw in (("30", {}), ("14", {"days": 14}), ("month", {"this_month": True})):
                box = agent.Toolbox(web.page_data(conn, me, period))  # 画面の「AI に聞く」と同じ組み立て
                for name, a in (("summarize_trends", {}), ("compare_conditions", args)):
                    with self.subTest(period=period, tool=name):
                        want = json.loads(box.run(name, a))
                        got = asyncio.run(call(name, {**a, **kw}))
                        self.assertEqual({k: got[k] for k in want}, want)
            got = asyncio.run(call("compare_conditions", args))
        # ほかの人（いつも「少しある」）の記録は混ざらない
        self.assertEqual((got["matched"]["days"], got["matched"]["average"]), (10, 2.0))
        self.assertEqual((got["others"]["days"], got["others"]["average"]), (10, 0.0))


if __name__ == "__main__":
    unittest.main()
