"""MCP サーバーを stdio で起動し、MCP のクライアントから道具を呼ぶ通しの試験。

本物の DB（allergy_log）には書かない。使い捨ての allergy_log_test を作って流し、終わったら消す。
ALLERGY_LOG_MCP_IT=1 のときだけ動く（ふだんの unittest では飛ばす）。天気の取得で Open-Meteo に繋がる。

    docker compose exec -T db createdb -U allergy allergy_log_test
    for f in db/init/00*.sql; do docker compose exec -T db psql -U allergy -d allergy_log_test -q -v ON_ERROR_STOP=1 -f /dev/stdin < "$f"; done
    ALLERGY_LOG_MCP_IT=1 PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_mcp_stdio -v
    docker compose exec -T db dropdb -U allergy allergy_log_test
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest

from allergy_log.config import PROJECT_ROOT

TEST_DB = "allergy_log_test"


def test_database_url() -> str:
    """.env の接続先の DB 名だけを allergy_log_test に替えた URL。"""
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from allergy_log.config import get_config
    url = make_conninfo(get_config().database_url, dbname=TEST_DB)
    if conninfo_to_dict(url).get("dbname") != TEST_DB:  # 本物の DB に書かないための念押し
        raise RuntimeError("テスト用の DB 名にできませんでした")
    return url


@unittest.skipUnless(os.environ.get("ALLERGY_LOG_MCP_IT") == "1", "ALLERGY_LOG_MCP_IT=1 のときだけ動かす")
class McpStdioTest(unittest.TestCase):
    def test_tools_over_stdio(self):
        asyncio.run(self._run())

    async def _run(self):
        from mcp import Client, StdioServerParameters

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "allergy_log.mcp_server"],
            env={"PYTHONPATH": str(PROJECT_ROOT / "src"), "DATABASE_URL": test_database_url()},
            cwd=str(PROJECT_ROOT),
        )
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            self.assertEqual(names, {"record_symptom", "list_symptoms", "set_home_area", "get_records",
                                         "export_my_records", "delete_my_records", "update_record", "delete_record"})

            r = await c.call_tool("list_symptoms", {})
            self.assertFalse(r.is_error, r.content)
            self.assertEqual(r.structured_content, {"symptoms": []})  # 空の DB から始める

            r = await c.call_tool("record_symptom", {
                "items": {"目のかゆみ": "つらい", "鼻づまり": "少しある"}, "medication_status": "before", "note": "試験"})
            self.assertFalse(r.is_error, r.content)
            saved = r.structured_content
            self.assertEqual(saved["levels"], {"目のかゆみ": "つらい", "鼻づまり": "少しある"})
            self.assertTrue("weather" in saved or "weather_error" in saved)

            # 入力の誤りは、道具のエラー（is_error）として返り、記録されない
            for bad in ({"items": {}}, {"items": {"目のかゆみ": 2}}, {"items": {"目のかゆみ": True}},
                        {"items": {"目のかゆみ": "少しある"}, "recorded_at": "2999-01-01T00:00"},
                        {"items": {"目のかゆみ": "少しある"}, "medication_status": "later"}):
                r = await c.call_tool("record_symptom", bad)
                self.assertTrue(r.is_error, bad)

            r = await c.call_tool("list_symptoms", {})
            self.assertEqual(r.structured_content["symptoms"], ["目のかゆみ", "鼻づまり"])

            r = await c.call_tool("get_records", {"days": 7})
            self.assertFalse(r.is_error, r.content)
            data = r.structured_content
            self.assertEqual(len(data["daily"]), 7)
            self.assertEqual(data["daily"][-1]["levels"], {"目のかゆみ": "つらい", "鼻づまり": "少しある"})
            self.assertEqual([x["id"] for x in data["recent"]], [saved["id"]])
            print("\n", saved, "\n", data["daily"][-1], file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
