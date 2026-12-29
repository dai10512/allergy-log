"""画面の AI が使う道具（agent.py）のテスト。DB もネットワークも使わない。"""
from __future__ import annotations

import json
import unittest
from datetime import date
from unittest import mock

from allergy_log import agent


def day(n: int, level=None, **kw) -> dict:
    return {"day": date(2026, 12, n), "levels": {"鼻": level} if level else None, **kw}


DATA = {"days": 8, "daily": [
    day(1, "つらい", at7_humidity=80, at7_wind_speed=9, at7_wind_direction=350, precipitation_sum=0),
    day(2, "つらい", at7_humidity=75, at7_wind_speed=8, at7_wind_direction=10, precipitation_sum=0),
    day(3, "少しある", at7_humidity=85, at7_wind_speed=2, at7_wind_direction=180, precipitation_sum=0),
    day(4, "なし", at7_humidity=50, at7_wind_speed=9, at7_wind_direction=90, precipitation_sum=0),
    day(5, None, at7_humidity=90, at7_wind_speed=1, precipitation_sum=12),
    day(6, "つらい", at7_humidity=40, at7_wind_speed=1, precipitation_sum=0,
        pollen={"types": {"樹木": 4}, "plants": {"スギ": None, "ヒノキ": 1}}),
    day(7, "なし", at7_wind_speed=1),
]}


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.box = agent.Toolbox(DATA)

    def compare(self, *conditions, symptom="鼻"):
        return json.loads(self.box.run("compare_conditions", {"symptom": symptom, "conditions": list(conditions)}))

    def test_one_condition(self):
        r = self.compare({"field": "humidity", "min": 70})
        self.assertEqual(r["matched"], {"days": 3, "average": 1.67, "levels": {"なし": 0, "少しある": 1, "つらい": 2}})
        self.assertEqual(r["others"]["days"], 2)
        self.assertEqual(r["days_without_weather"], 1)  # 7日は湿度がない
        self.assertIn("caution", r)

    def test_combination(self):
        r = self.compare({"field": "humidity", "min": 70}, {"field": "wind_ms", "min": 7})
        self.assertEqual(r["matched_days"], ["2026-12-01", "2026-12-02"])
        self.assertEqual(r["matched"]["average"], 2.0)
        self.assertEqual(r["days_without_weather"], 0)  # 7日は風が弱いので、湿度がなくても合わないと決まる

    def test_wind_direction_wraps_north(self):
        r = self.compare({"field": "wind_from_deg", "min": 315, "max": 45})
        self.assertEqual(r["matched_days"], ["2026-12-01", "2026-12-02"])

    def test_day_before_uses_days_without_records(self):
        r = self.compare({"field": "rain_mm", "min": 5, "days_before": 1})
        self.assertEqual(r["matched_days"], ["2026-12-06"])  # 前の日（5日）は記録がないが、雨は分かる

    def test_pollen(self):
        self.assertEqual(self.compare({"field": "pollen", "min": 3})["matched"]["days"], 1)
        self.assertEqual(self.compare({"field": "pollen", "min": 3, "pollen_name": "ヒノキ"})["matched"]["days"], 0)
        self.assertEqual(self.compare({"field": "pollen", "min": 0, "pollen_name": "スギ"})["matched"]["days"], 0)

    def test_bad_arguments(self):
        good = {"field": "humidity", "min": 1}
        for bad in ([], [good] * 5, "x", [{"field": "note", "min": 1}], [{"field": "humidity"}], [{**good, "min": "70"}],
                    [{**good, "max": 0}], [{**good, "days_before": 9}], [{**good, "days_before": -1}], ["x"]):
            with self.subTest(bad), self.assertRaises(agent.ToolError):
                self.box.run("compare_conditions", {"symptom": "鼻", "conditions": bad})
        with self.assertRaises(agent.ToolError):
            self.compare(good, symptom="目")

    def test_unknown_tool(self):
        for name in ("delete_records", "weather_before_records"):  # 後ろは load_before がないので出していない
            with self.subTest(name), self.assertRaises(agent.ToolError):
                self.box.run(name, {})
        with self.assertRaises(agent.ToolError):
            self.box.run("read_records", [])


class TrendsTest(unittest.TestCase):
    def trends(self, daily):
        return json.loads(agent.Toolbox({"days": len(daily), "daily": daily}).run("summarize_trends", {}))

    def test_groups_and_conditions(self):
        daily = []
        for n in range(1, 13):  # 目はスギの多い日だけ、鼻は湿度の低い日だけ、つらい
            sugi, dry = n % 2 == 0, n <= 6
            daily.append({"day": date(2026, 12, n), "at7_humidity": 50 if dry else 80, "precipitation_sum": 0,
                          "levels": {"目の症状": "つらい" if sugi else "なし", "鼻水": "つらい" if dry else "なし",
                                     "くしゃみ": None, "のど": "少しある", "あ" * 31: "つらい"},
                          "pollen": {"types": {}, "plants": {"スギ": 4 if sugi else 0}}})
        r = self.trends(daily)
        eye, nose, both = r["目"], r["鼻"], r["全体"]
        self.assertEqual((eye["symptoms"], nose["symptoms"]), (["目の症状"], ["鼻水"]))
        self.assertEqual(eye["related"][0]["worse_when"], "スギの花粉が多い日（指数3以上）")
        self.assertEqual((eye["related"][0]["worse"]["average"], eye["related"][0]["others"]["average"]), (2.0, 0.0))
        self.assertEqual(nose["related"][0]["worse_when"], "湿度が80%未満の日")  # 重い方を先に出す
        self.assertEqual((nose["first_half"]["average"], nose["second_half"]["average"]), (2.0, 0.0))
        self.assertIn("湿度が80%以上の日", eye["no_clear_difference"])
        self.assertIn("雨の日", eye["too_few_days"])
        self.assertEqual(both["levels"], {"なし": 0, "少しある": 3, "つらい": 9})  # その日のいちばん重い段階
        self.assertEqual(r["each_symptom"]["のど"]["average"], 1.0)
        self.assertNotIn("あ" * 31, json.dumps(r, ensure_ascii=False))

    def test_missing_values(self):
        r = self.trends(DATA["daily"])  # 目の記録も、一部の天気もない
        self.assertIsNone(r["目"])
        self.assertEqual(r["鼻"]["days"], 6)
        with self.assertRaises(agent.ToolError):
            self.trends([day(5, None, precipitation_sum=1)])


class ReadTest(unittest.TestCase):
    def test_range(self):
        box = agent.Toolbox(DATA)
        r = json.loads(box.run("read_records", {"from_day": "2026-12-03", "to_day": "2026-12-06"}))
        self.assertEqual([d["day"] for d in r["days"]], ["2026-12-03", "2026-12-04", "2026-12-06"])
        with self.assertRaises(agent.ToolError):
            box.run("read_records", {"from_day": "昨日"})

    def test_overview(self):
        o = agent.Toolbox(DATA).overview()
        self.assertEqual((o["from"], o["to"], o["days_with_records"]), ("2026-12-01", "2026-12-07", 6))
        self.assertEqual(o["symptoms_and_days"], {"鼻": 6})


class WeatherBeforeTest(unittest.TestCase):
    def rec(self, n, level, **kw):
        return {"id": 987654, "place": "那覇市", "recorded_at": f"2026-12-{n:02}T09:00+09:00", "levels": level, **kw}

    def test_summary_and_private_fields(self):
        load = mock.Mock(return_value={"records": [
            self.rec(1, {"鼻": "つらい", "あ" * 31: "つらい"}, hours_since_rain=3.0, rain_total_mm=5.0,
                     hourly={"rain_mm": [], "humidity_pct": [80, None, 90]}),
            self.rec(2, {"鼻": "なし"}, hours_since_rain=None, rain_total_mm=0.0),
            self.rec(3, {"鼻": "つらい"}, weather_error="NoData"),
            self.rec(4, {"鼻": None}),
            self.rec(20, {"鼻": "つらい"}, hours_since_rain=1.0),  # 選んだ期間の外
        ]})
        box = agent.Toolbox(DATA, load)
        text = box.run("weather_before_records", {})
        r = json.loads(text)
        self.assertEqual(r["records_total"], 3)
        self.assertEqual((r["records"][0]["humidity_average"], r["records"][0]["humidity_latest"]), (85, 90))
        by = r["averages_by_hours_since_rain"]["鼻"]
        self.assertEqual((by["雨がやんで6時間未満"]["records"], by["雨がやんで6時間未満"]["average"]), (1, 2.0))
        self.assertEqual(by["24時間以内に雨なし"]["records"], 1)  # 分からない3日は入れない
        for secret in ("那覇市", "987654", "あ" * 31):
            self.assertNotIn(secret, text)
        box.run("weather_before_records", {})
        load.assert_called_once()  # 2回目は読み直さない


if __name__ == "__main__":
    unittest.main()
