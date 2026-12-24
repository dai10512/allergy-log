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
        self.conn.execute("UPDATE users SET area_id = NULL WHERE id = %s", (self.other,))
        # 記録が地域を指すので、記録を先に消す
        self.conn.execute("DELETE FROM symptom_logs WHERE user_id IN (%s, %s)", (self.owner, self.other))
        test_areas = "(SELECT id FROM areas WHERE code IN ('14109', '13209'))"
        self.conn.execute(f"DELETE FROM daily_weather WHERE area_id IN {test_areas}")
        self.conn.execute(f"DELETE FROM hourly_weather WHERE area_id IN {test_areas}")
        self.conn.execute("DELETE FROM areas WHERE code IN ('14109', '13209')")
        self.conn.execute("DELETE FROM users WHERE id = %s", (self.other,))
        self.conn.commit()

    def test_records_are_isolated(self):
        from allergy_log import mcp_server
        from allergy_log.dashboard import summary
        from allergy_log.record import record_symptom
        from allergy_log.repository import known_symptoms, resolve_user_id

        a = record_symptom(self.conn, user_id=self.owner, items={"目のかゆみ": "severe"},
                           latitude=0.0, longitude=0.0)["symptom_log_id"]
        b = mcp_server.do_record(self.conn, self.cfg, user_id=self.other,
                                 items={"くしゃみ": "少しある", "ほかの人だけの症状": "つらい"})
        self.assertEqual(b["weather_error"], "NoHomeArea")  # 2人目は住まいが未登録 → 天気を取らない
        self.assertIn("set_home_area", b["hint"])
        owner_rec = mcp_server.do_record(self.conn, self.cfg, user_id=self.owner, items={"目のかゆみ": "少しある"})
        self.assertEqual(owner_rec["weather_error"], "OSError")  # owner は既定の地点（.env）で取りにいく
        self.conn.execute("DELETE FROM symptom_logs WHERE id = %s", (owner_rec["id"],))
        self.conn.commit()

        # 書いた行が、それぞれの人に付いている
        rows = dict(self.conn.execute("SELECT id, user_id FROM symptom_logs WHERE id IN (%s, %s)",
                                      (a, b["id"])).fetchall())
        self.assertEqual(rows, {a: self.owner, b["id"]: self.other})

        # list_symptoms に当たるもの：自分の症状名だけ
        self.assertEqual(known_symptoms(self.conn, self.owner), ["目のかゆみ"])
        self.assertEqual(known_symptoms(self.conn, self.other), ["くしゃみ", "ほかの人だけの症状"])

        # ダッシュボードの summary：日ごとの段階・最近の記録・症状名に、ほかの人の分が入らない
        s = summary(self.conn, self.owner, "7")
        self.assertEqual(s["daily"][-1]["levels"], {"目のかゆみ": "つらい"})
        self.assertEqual([r["id"] for r in s["recent"]], [a])
        self.assertEqual(s["symptoms"], ["目のかゆみ"])
        self.assertEqual(len(s["daily"]), 7)  # 天気の行（日付）は人に関係なく同じだけある

        # get_records に当たるもの
        r = mcp_server.records(self.conn, self.other, 7)
        self.assertEqual(r["daily"][-1]["levels"], {"くしゃみ": "少しある", "ほかの人だけの症状": "つらい"})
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

    def test_update_and_delete_one_record(self):
        from allergy_log import mcp_server

        mine = mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"くしゃみ": "つらい", "鼻水": "少しある"},
                                    note="直す前")
        keep = mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"鼻水": "つらい"})
        theirs = mcp_server.do_record(self.conn, self.cfg, user_id=self.owner, items={"目のかゆみ": "つらい"})

        # 薬の前後は記録しない：新しい行は DB の既定（unknown）。前の記録の値は、直しても残る
        self.assertEqual(self.conn.execute("SELECT medication_status FROM symptom_logs WHERE id = %s",
                                           (mine["id"],)).fetchone()[0], "unknown")
        self.conn.execute("UPDATE symptom_logs SET medication_status = 'after' WHERE id = %s", (mine["id"],))
        self.conn.commit()

        # 直す：段階は丸ごと入れ替え、メモも。渡さない項目は変わらない
        out = mcp_server.do_update_record(self.conn, user_id=self.other, record_id=mine["id"],
                                          items={"くしゃみ": "少しある"})
        self.assertEqual(out["levels"], {"くしゃみ": "少しある"})
        self.assertEqual(out["medication_status"], "after")
        self.assertEqual(out["note"], "直す前")
        self.assertEqual(self.conn.execute("SELECT symptoms FROM symptom_logs WHERE id = %s",
                                           (mine["id"],)).fetchone()[0], ["くしゃみ"])
        self.assertEqual(self.conn.execute("SELECT symptom FROM symptom_items WHERE symptom_log_id = %s",
                                           (mine["id"],)).fetchall(), [("くしゃみ",)])  # 鼻水は消えた
        out = mcp_server.do_update_record(self.conn, user_id=self.other, record_id=mine["id"], items={"くしゃみ": "なし"})
        self.assertEqual(out["levels"], {"くしゃみ": "なし"})
        self.assertEqual(self.conn.execute("SELECT symptoms FROM symptom_logs WHERE id = %s",
                                           (mine["id"],)).fetchone()[0], [])
        mcp_server.do_update_record(self.conn, user_id=self.other, record_id=mine["id"], items={"くしゃみ": "少しある"})
        out = mcp_server.do_update_record(self.conn, user_id=self.other, record_id=mine["id"], note="")
        self.assertNotIn("note", out)
        self.assertEqual(out["levels"], {"くしゃみ": "少しある"})

        # ほかの人の記録は直せない・消せない（見つからない扱い）
        with self.assertRaisesRegex(ValueError, "見つかりません"):
            mcp_server.do_update_record(self.conn, user_id=self.other, record_id=theirs["id"], note="x")
        with self.assertRaisesRegex(ValueError, "見つかりません"):
            mcp_server.do_delete_record(self.conn, user_id=self.other, record_id=theirs["id"],
                                        expected_recorded_at=theirs["recorded_at"])
        self.assertEqual(mcp_server.export_data(self.conn, self.owner)["records"][0]["levels"], {"目のかゆみ": "つらい"})

        # 消す：時刻が違えば消さない。合えば1件だけ消える
        with self.assertRaisesRegex(ValueError, "消していません"):
            mcp_server.do_delete_record(self.conn, user_id=self.other, record_id=mine["id"],
                                        expected_recorded_at="2000-01-01T00:00")
        done = mcp_server.do_delete_record(self.conn, user_id=self.other, record_id=mine["id"],
                                           expected_recorded_at=mine["recorded_at"])
        self.assertEqual(done["deleted_id"], mine["id"])
        ids = [r["id"] for r in mcp_server.export_data(self.conn, self.other)["records"]]
        self.assertEqual(ids, [keep["id"]])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM symptom_items WHERE symptom_log_id = %s",
                                           (mine["id"],)).fetchone()[0], 0)

    def test_export_and_delete_own_records(self):
        from datetime import datetime

        from allergy_log import mcp_server
        from allergy_log.config import TZ

        mine = mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"くしゃみ": "少しある"}, note="書き出しの試験")
        mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"鼻水": "つらい"})
        theirs = mcp_server.do_record(self.conn, self.cfg, user_id=self.owner, items={"目のかゆみ": "つらい"})

        # 書き出し：自分の分だけ、古い順
        out = mcp_server.export_data(self.conn, self.other)
        self.assertEqual(out["count"], 2)
        self.assertEqual(out["records"][0]["id"], mine["id"])
        self.assertEqual(out["records"][0]["levels"], {"くしゃみ": "少しある"})
        self.assertEqual(out["records"][0]["note"], "書き出しの試験")
        self.assertNotIn(theirs["id"], [r["id"] for r in out["records"]])

        self.assertEqual(mcp_server.export_data(self.conn, self.other, count_only=True), {"count": 2})

        # 消す：合言葉か件数が違えば何も消さない
        with self.assertRaises(ValueError):
            mcp_server.do_delete_records(self.conn, user_id=self.other, confirm="消して", expected_count=2)
        with self.assertRaises(ValueError):
            mcp_server.do_delete_records(self.conn, user_id=self.other, confirm=mcp_server.DELETE_PHRASE,
                                         expected_count=1)
        self.assertEqual(mcp_server.export_data(self.conn, self.other)["count"], 2)

        # 記録の天気も消えることを見るため、1件に天気を入れておく
        from allergy_log import repository
        snap = dict.fromkeys(("weather_text", "weather_code", "humidity", "wind_speed", "wind_direction",
                              "pressure", "pm2_5", "pm10", "pollen"))
        snap.update(observed_at=datetime.now(TZ), latitude=0.0, longitude=0.0, temperature=10.0,
                    source="test", raw={})
        repository.insert_weather_snapshot(self.conn, mine["id"], snap)
        self.conn.commit()

        # 自分の分だけ消え、段階・天気も消え、ほかの人の分と人の行は残る
        self.assertEqual(mcp_server.do_delete_records(self.conn, user_id=self.other,
                                                      confirm=mcp_server.DELETE_PHRASE, expected_count=2)["deleted"], 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM weather_snapshots WHERE symptom_log_id = %s",
                                           (mine["id"],)).fetchone()[0], 0)
        # 0件の人：書き出しは空、消すのは 0 件
        self.assertEqual(mcp_server.export_data(self.conn, self.other)["records"], [])
        self.assertEqual(mcp_server.do_delete_records(self.conn, user_id=self.other,
                                                      confirm=mcp_server.DELETE_PHRASE, expected_count=0)["deleted"], 0)
        self.assertEqual(mcp_server.export_data(self.conn, self.other)["count"], 0)
        left = self.conn.execute(
            "SELECT count(*) FROM symptom_items i WHERE i.symptom_log_id = %s", (mine["id"],)).fetchone()[0]
        self.assertEqual(left, 0)
        self.assertEqual([r["id"] for r in mcp_server.export_data(self.conn, self.owner)["records"]], [theirs["id"]])
        self.assertIsNotNone(self.conn.execute("SELECT 1 FROM users WHERE id = %s", (self.other,)).fetchone())

    def test_home_area(self):
        from allergy_log import area, mcp_server, repository
        from datetime import datetime, time, timedelta

        from allergy_log.config import TZ, today_jst

        calls = []

        def fake_collect(conn, area_id, lat, lon, past_days, log):
            calls.append((lat, lon, past_days))
            row = dict.fromkeys(("weather_code", "weather_text", "temp_max", "temp_min", "precipitation_sum",
                                 "humidity_mean", "wind_speed_max", "wind_direction_dominant", "pm2_5_mean",
                                 "at7_weather_code", "at7_weather_text", "at7_temperature", "at7_humidity",
                                 "at7_wind_speed", "at7_wind_direction", "at7_pm2_5"))
            days = [today_jst() - timedelta(days=i) for i in range(past_days + 1)]  # 92日前〜今日
            n = repository.upsert_daily_weather(conn, area_id, [{**row, "date": d} for d in days[1:]]
                                                + [{**row, "date": days[0], "at7_temperature": 12.5}])
            hour = dict.fromkeys(("weather_code", "temperature", "humidity", "precipitation", "wind_speed",
                                  "wind_direction", "pressure", "pm2_5", "pm10"))
            repository.upsert_hourly_weather(conn, area_id, [{**hour, "time": datetime.combine(d, time(7), TZ)}
                                                             for d in days])
            conn.commit()
            return n

        def set_area(name):
            return mcp_server.do_set_home_area(self.conn, self.cfg, user_id=self.other, name=name,
                                               coordinates=lambda m: (35.519, 139.633), collect=fake_collect)

        with self.assertRaises(area.AreaError):  # 同じ名前が2つ → 候補つきで断る
            set_area("府中市")
        self.assertEqual(set_area("港北区"), {"home_area": "神奈川県横浜市港北区", "weather_days_saved": 93})
        self.assertEqual(calls, [(35.519, 139.633, 92)])
        self.assertEqual(set_area("横浜市港北区"), {"home_area": "神奈川県横浜市港北区"})  # 2回目は天気を取り直さない
        self.assertEqual(len(calls), 1)

        # 天気は、その人の住まいの分だけが見える
        r = mcp_server.records(self.conn, self.other, 7)
        self.assertEqual(r["home_area"], "神奈川県横浜市港北区")
        self.assertEqual(r["daily"][-1]["at7"], {"temperature_c": 12.5})
        self.assertNotEqual(mcp_server.records(self.conn, self.owner, 7)["daily"][-1].get("at7"),
                            {"temperature_c": 12.5})
        self.assertEqual(mcp_server.records(self.conn, self.owner, 7)["home_area"], "既定の地点（.env）")
        self.assertIn(self.other, [u for (u,) in self.conn.execute(
            "SELECT id FROM users WHERE area_id = (SELECT id FROM areas WHERE code = '14109')").fetchall()])

        # 記録すると、住まいの座標で天気を取りにいく
        with mock.patch("allergy_log.weather.fetch_snapshot", side_effect=OSError) as fetch:
            mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"くしゃみ": "少しある"})
        fetch.assert_called_once_with(35.519, 139.633)

        # 出先の場所を言えば、その場所の座標で天気を取り、記録に場所が付く（住まいは変わらない）
        with mock.patch("allergy_log.weather.fetch_snapshot", side_effect=OSError) as fetch:
            out = mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"鼻づまり": "つらい"},  # pii:allow（試験の作り物）
                                       place="町田市", coordinates=lambda m: (35.546, 139.438))  # pii:allow（試験の作り物）
        fetch.assert_called_once_with(35.546, 139.438)
        self.assertEqual(out["place"], "東京都町田市")  # pii:allow（試験の作り物）
        with self.assertRaises(area.AreaError):  # 決まらない場所では記録しない
            mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"鼻づまり": "少しある"}, place="府中市")  # pii:allow（試験の作り物）
        r = mcp_server.records(self.conn, self.other, 7)
        self.assertEqual(r["home_area"], "神奈川県横浜市港北区")  # pii:allow（試験の作り物）
        self.assertEqual([x.get("place") for x in r["recent"][:2]], ["東京都町田市", "神奈川県横浜市港北区"])  # pii:allow（試験の作り物）

    def test_refetch_fills_missing_weather(self):
        from allergy_log import mcp_server, refetch
        # 住まいのない人の記録は、天気を取る地点がないので対象外
        mcp_server.do_record(self.conn, self.cfg, user_id=self.other, items={"くしゃみ": "少しある"})
        # owner の住まいは既定の地点（座標なし）なので、天気は .env の座標（試験では 0, 0）で取る
        out = mcp_server.do_record(self.conn, self.cfg, user_id=self.owner, items={"くしゃみ": "少しある"})
        self.assertIn("weather_error", out)  # 記録のときは天気が取れない
        snap = {"observed_at": "2026-12-18T08:00:00+09:00", "latitude": 0.0, "longitude": 0.0,
                "weather_text": "晴れ", "weather_code": 0, "temperature": 8.0, "humidity": 50,
                "wind_speed": 2.0, "wind_direction": 90, "pressure": 1015.0, "pm2_5": 10.0, "pm10": 20.0,
                "pollen": None, "source": "open-meteo-hourly", "raw": {}}
        fetch = mock.Mock(return_value=snap)
        quiet = {"fetch": fetch, "log": lambda *_: None}
        # 入れたばかりの記録は、記録のときの取得の途中かもしれないので触らない
        self.assertEqual(refetch.refetch_missing(self.conn, self.cfg, **quiet)["found"], 0)
        c = refetch.refetch_missing(self.conn, self.cfg, settled_minutes=0, **quiet)
        self.assertEqual((c["found"], c["saved"]), (1, 1))
        self.assertEqual(fetch.call_args.args[:2], (0.0, 0.0))  # 記録の場所（住まい）の座標
        row = self.conn.execute("SELECT temperature FROM symptom_with_weather WHERE id = %s",
                                (out["id"],)).fetchone()
        self.assertEqual(float(row[0]), 8.0)
        # 埋まった記録は、もう対象にならない
        self.assertEqual(refetch.refetch_missing(self.conn, self.cfg, settled_minutes=0, **quiet)["found"], 0)
        # 同じ記録に2回入れても、2回目は何もしない（記録のときと取り直しが重なったとき）
        from allergy_log import repository
        self.assertIsNone(repository.insert_weather_snapshot(self.conn, out["id"], snap))
        self.conn.rollback()


if __name__ == "__main__":
    unittest.main()
