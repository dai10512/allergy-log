"""人ごとの記録が混ざらないことを、使い捨ての DB で確かめる通しの試験（段階3）。

本物の DB（allergy_log）には書かない。test_mcp_stdio と同じ使い捨ての allergy_log_test を使う
（作り方・消し方は test_mcp_stdio の説明のとおり）。ALLERGY_LOG_MCP_IT=1 のときだけ動く。
天気の取得は失敗させる（Open-Meteo に繋がない。症状だけが残る）。
2人目の人と、入れた記録は最後に消す（ほかの試験が「空の DB・owner だけ」から始められるように）。

    ALLERGY_LOG_MCP_IT=1 PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_users -v
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from tests.integration.test_mcp_stdio import test_database_url


def _no_weather(*args, **kwargs):
    raise OSError("試験では天気を取らない")


@unittest.skipUnless(os.environ.get("ALLERGY_LOG_MCP_IT") == "1", "ALLERGY_LOG_MCP_IT=1 のときだけ動かす")
class UserIsolationTest(unittest.TestCase):
    def setUp(self):
        from allergy_log import repository
        from allergy_log.config import Config

        self.url = test_database_url()
        self.conn = repository.connect(self.url)
        self.addCleanup(self.conn.close)
        # 使い捨ての DB なので、ほかの試験（test_mcp_stdio は記録を残す）の記録を消して、空から始める
        self.conn.execute("DELETE FROM symptom_logs")
        self.owner = self.conn.execute("SELECT id FROM users WHERE name = 'owner'").fetchone()[0]
        self.other = self.conn.execute(
            "INSERT INTO users (name) VALUES ('it-other') RETURNING id").fetchone()[0]
        self.conn.commit()
        self.addCleanup(self._cleanup)
        self.cfg = Config(database_url=self.url, latitude=0.0, longitude=0.0)
        for name in ("fetch_snapshot", "fetch_snapshot_at"):
            p = mock.patch(f"allergy_log.weather.{name}", _no_weather)
            p.start()
            self.addCleanup(p.stop)

    def _cleanup(self):
        self.conn.rollback()
        self.conn.execute("DELETE FROM symptom_logs WHERE user_id IN (%s, %s)", (self.owner, self.other))
        self.conn.execute("DELETE FROM users WHERE id = %s", (self.other,))
        self.conn.commit()

    def test_records_are_isolated(self):
        from allergy_log import mcp_server
        from allergy_log.dashboard import summary
        from allergy_log.record import record_symptom
        from allergy_log.repository import known_symptoms, resolve_user_id

        a = record_symptom(self.conn, user_id=self.owner, items={"目のかゆみ": 2},
                           latitude=0.0, longitude=0.0)["symptom_log_id"]
        b = mcp_server.do_record(self.conn, self.cfg, user_id=self.other,
                                 items={"くしゃみ": 1, "ほかの人だけの症状": 2})
        self.assertEqual(b["weather_error"], "OSError")

        # 書いた行が、それぞれの人に付いている
        rows = dict(self.conn.execute("SELECT id, user_id FROM symptom_logs WHERE id IN (%s, %s)",
                                      (a, b["id"])).fetchall())
        self.assertEqual(rows, {a: self.owner, b["id"]: self.other})

        # list_symptoms に当たるもの：自分の症状名だけ
        self.assertEqual(known_symptoms(self.conn, self.owner), ["目のかゆみ"])
        self.assertEqual(known_symptoms(self.conn, self.other), ["くしゃみ", "ほかの人だけの症状"])

        # ダッシュボードの summary：日ごとの段階・最近の記録・症状名に、ほかの人の分が入らない
        s = summary(self.conn, self.owner, "7")
        self.assertEqual(s["daily"][-1]["levels"], {"目のかゆみ": 2})
        self.assertEqual([r["id"] for r in s["recent"]], [a])
        self.assertEqual(s["symptoms"], ["目のかゆみ"])
        self.assertEqual(len(s["daily"]), 7)  # 天気の行（日付）は人に関係なく同じだけある

        # get_records に当たるもの
        r = mcp_server.records(self.conn, self.other, 7)
        self.assertEqual(r["daily"][-1]["levels"], {"くしゃみ": 1, "ほかの人だけの症状": 2})
        self.assertEqual([x["id"] for x in r["recent"]], [b["id"]])
        self.assertEqual(r["symptoms"], ["くしゃみ", "ほかの人だけの症状"])

        # 2人いるのに指定がなければ、取り違えないように止める
        with self.assertRaises(LookupError):
            resolve_user_id(self.conn, None)
        self.assertEqual(resolve_user_id(self.conn, self.other), self.other)

        # MCP の道具：設定（ALLERGY_LOG_USER_ID に当たる）で選んだ人の分だけを返す
        with mock.patch.object(mcp_server, "_config", self.cfg.__class__(
                database_url=self.url, latitude=0.0, longitude=0.0, user_id=self.owner)):
            self.assertEqual(mcp_server.list_symptoms(), {"symptoms": ["目のかゆみ"]})
            self.assertEqual([x["id"] for x in mcp_server.get_records(7)["recent"]], [a])
        with mock.patch.object(mcp_server, "_config", self.cfg):  # 指定なし・2人 → 道具のエラー
            from mcp.server.mcpserver.exceptions import ToolError
            with self.assertRaises(ToolError):
                mcp_server.list_symptoms()


if __name__ == "__main__":
    unittest.main()
