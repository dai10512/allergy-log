import unittest
from datetime import date
from unittest import mock

from allergy_log import pollen
from allergy_log.record import pollen_for_record

TODAY = date(2026, 12, 19)

# Google Pollen API（forecast:lookup）の応答の形。2日分（今日と明日）
RESPONSE = {
    "regionCode": "JP",
    "dailyInfo": [
        {
            "date": {"year": 2026, "month": 12, "day": 19},
            "pollenTypeInfo": [
                {"code": "GRASS", "displayName": "イネ科", "inSeason": True,
                 "indexInfo": {"code": "UPI", "value": 2, "category": "低い"}},
                {"code": "TREE", "displayName": "樹木", "inSeason": False},  # 季節外は indexInfo なし
            ],
            "plantInfo": [
                {"code": "JAPANESE_CEDAR", "displayName": "スギ", "inSeason": False,
                 "indexInfo": {"value": 0, "category": "なし"}},
                {"code": "GRAMINALES", "displayName": "イネ科", "inSeason": True,
                 "indexInfo": {"value": 2, "category": "低い"}},
            ],
        },
        {
            "date": {"year": 2026, "month": 12, "day": 20},
            "pollenTypeInfo": [{"code": "GRASS", "displayName": "イネ科",
                                "indexInfo": {"value": 4, "category": "高い"}}],
        },
    ],
}


class ParseForecastTest(unittest.TestCase):
    def test_keeps_only_today(self):
        rows = pollen.parse_forecast(RESPONSE, TODAY)
        self.assertEqual({r["date"] for r in rows}, {TODAY})  # 明日の予報は保存しない（規約）
        self.assertEqual(len(rows), 4)
        grass = next(r for r in rows if r["kind"] == "type" and r["code"] == "GRASS")
        self.assertEqual((grass["upi"], grass["category"], grass["in_season"]), (2, "低い", True))
        tree = next(r for r in rows if r["code"] == "TREE")
        self.assertIsNone(tree["upi"])

    def test_no_today_is_empty(self):
        self.assertEqual(pollen.parse_forecast(RESPONSE, date(2026, 12, 18)), [])
        self.assertEqual(pollen.parse_forecast({}, TODAY), [])

    def test_rejects_odd_values(self):
        data = {"dailyInfo": [{"date": {"year": 2026, "month": 12, "day": 19}, "pollenTypeInfo": [
            {"code": "GRASS", "indexInfo": {"value": 9}},
            {"code": "TREE", "indexInfo": {"value": True}},
            {"displayName": "コードなし", "indexInfo": {"value": 1}},
        ]}]}
        rows = pollen.parse_forecast(data, TODAY)
        self.assertEqual([r["upi"] for r in rows], [None, None])

    def test_fetch_sends_key_and_keeps_today(self):
        with mock.patch("allergy_log.pollen._get_json", return_value=RESPONSE) as g:
            rows = pollen.fetch_today(26.59, 127.98, "k", TODAY)
        url, params, key, _ = g.call_args.args
        self.assertEqual((key, params["days"], params["languageCode"]), ("k", 2, "ja"))
        self.assertNotIn("key", params)  # 鍵は URL に入れない（ヘッダーで渡す）
        self.assertEqual(len(rows), 4)


class CompactTest(unittest.TestCase):
    def test_splits_types_and_plants_and_drops_missing(self):
        out = pollen.compact(pollen.parse_forecast(RESPONSE, TODAY))
        self.assertEqual(out, {"types": {"イネ科": 2}, "plants": {"スギ": 0, "イネ科": 2}})

    def test_empty_is_none(self):
        self.assertIsNone(pollen.compact([]))


class PollenForRecordTest(unittest.TestCase):
    def call(self, have, *, day=TODAY, key="k", fetched=None, fetch_error=None):
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.pollen_by_day", return_value={(5, TODAY): have} if have else {}), \
             mock.patch("allergy_log.repository.upsert_daily_pollen") as up, \
             mock.patch("allergy_log.pollen.fetch_today", return_value=fetched or [],
                        side_effect=fetch_error) as f:
            rows = pollen_for_record(conn, area_id=5, latitude=26.6, longitude=128.0, day=day, api_key=key,
                                     today=TODAY)
        return rows, f, up, conn

    def test_uses_stored(self):
        rows, f, _, _ = self.call([{"kind": "type", "code": "GRASS", "upi": 1}])
        self.assertEqual(rows[0]["upi"], 1)
        f.assert_not_called()

    def test_fetches_today_when_missing(self):
        got = [{"kind": "type", "code": "GRASS", "upi": 3}]
        rows, f, up, conn = self.call([], fetched=got)
        self.assertEqual(rows, got)
        up.assert_called_once()
        conn.commit.assert_called_once()

    def test_no_fetch_for_past_day_or_without_key(self):
        for kwargs in ({"day": date(2026, 12, 18)}, {"key": None}):
            rows, f, _, _ = self.call([], **kwargs)
            self.assertEqual(rows, [])
            f.assert_not_called()

    def test_fetch_failure_is_quiet(self):
        rows, _, up, conn = self.call([], fetch_error=OSError("https://...key=secret"))
        self.assertEqual(rows, [])
        up.assert_not_called()
        conn.rollback.assert_called_once()

    def test_fetch_uses_short_timeout(self):
        _, f, _, _ = self.call([], fetched=[])
        self.assertLessEqual(f.call_args.kwargs["timeout"], 10)

    def test_read_failure_is_quiet(self):
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.pollen_by_day", side_effect=RuntimeError("no table")):
            self.assertEqual(pollen_for_record(conn, area_id=5, latitude=1.0, longitude=2.0, day=TODAY,
                                               api_key="k", today=TODAY), [])
        conn.rollback.assert_called_once()

    def test_no_area(self):
        self.assertEqual(pollen_for_record(mock.MagicMock(), area_id=None, latitude=None, longitude=None,
                                           day=TODAY, api_key="k"), [])


if __name__ == "__main__":
    unittest.main()
