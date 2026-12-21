import io
import unittest
from datetime import date
from unittest import mock

from allergy_log import mcp_server, pollen, record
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
    def setUp(self):
        record._pollen_tried.clear()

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

    def test_tries_once_per_area_and_day(self):
        _, f1, _, _ = self.call([], fetched=[])  # Google が今日の分を返さない地域など
        _, f2, _, _ = self.call([], fetched=[])
        f1.assert_called_once()
        f2.assert_not_called()

    def test_failure_is_not_remembered(self):  # 一時の通信エラーで、その日の花粉をあきらめない（Issue #52）
        _, f1, _, _ = self.call([], fetch_error=OSError("timeout"))
        got = [{"kind": "type", "code": "GRASS", "upi": 2}]
        rows, f2, _, _ = self.call([], fetched=got)
        f1.assert_called_once()
        f2.assert_called_once()
        self.assertEqual(rows, got)

    def test_save_failure_is_not_remembered(self):
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.pollen_by_day", return_value={}), \
             mock.patch("allergy_log.repository.upsert_daily_pollen", side_effect=RuntimeError("db")), \
             mock.patch("allergy_log.pollen.fetch_today", return_value=[{"kind": "type"}]):
            self.assertEqual(pollen_for_record(conn, area_id=5, latitude=26.6, longitude=128.0, day=TODAY,
                                               api_key="k", today=TODAY), [])
        self.assertNotIn((5, TODAY), record._pollen_tried)

    def test_rollback_failure_is_quiet(self):
        conn = mock.MagicMock()
        conn.rollback.side_effect = RuntimeError("closed")
        with mock.patch("allergy_log.repository.pollen_by_day", side_effect=RuntimeError("lost")):
            self.assertEqual(pollen_for_record(conn, area_id=5, latitude=1.0, longitude=2.0, day=TODAY,
                                               api_key="k", today=TODAY), [])

    def test_no_area(self):
        self.assertEqual(pollen_for_record(mock.MagicMock(), area_id=None, latitude=None, longitude=None,
                                           day=TODAY, api_key="k"), [])


class GetJsonTest(unittest.TestCase):
    def test_key_in_header_not_url(self):
        res = mock.MagicMock()
        res.__enter__.return_value = io.BytesIO(b"{}")
        with mock.patch("urllib.request.urlopen", return_value=res) as op:
            pollen._get_json(pollen.LOOKUP_URL, {"days": 2}, "secret", timeout=3)
        req = op.call_args.args[0]
        self.assertNotIn("secret", req.full_url)
        self.assertEqual(req.get_header("X-goog-api-key"), "secret")
        self.assertEqual(op.call_args.kwargs["timeout"], 3)


class RecordsPollenTest(unittest.TestCase):
    SUMMARY = {
        "daily": [{"day": TODAY, "weather_text": "晴れ"}],
        "recent": [{"id": 1, "recorded_at": "2026-12-19T08:00+09:00", "area_id": 9, "day": TODAY}],
        "symptoms": [],
    }

    def run_records(self, by_day=None, error=None):
        home = mock.MagicMock(id=5)
        home.name = "沖縄県浦添市"
        with mock.patch("allergy_log.mcp_server.summary", return_value=self.SUMMARY), \
             mock.patch("allergy_log.mcp_server.compact_day", side_effect=lambda r: {"date": r["day"].isoformat()}), \
             mock.patch("allergy_log.repository.user_area", return_value=home), \
             mock.patch("allergy_log.repository.pollen_by_day", return_value=by_day or {}, side_effect=error):
            return mcp_server.records(mock.MagicMock(), 1, 7)

    def test_attaches_home_and_record_place_with_source(self):
        out = self.run_records({
            (5, TODAY): [{"kind": "type", "code": "GRASS", "display_name": "イネ科", "upi": 2}],
            (9, TODAY): [{"kind": "plant", "code": "JAPANESE_CEDAR", "display_name": "スギ", "upi": 4}],
        })
        self.assertEqual(out["daily"][0]["pollen"], {"types": {"イネ科": 2}})
        self.assertEqual(out["recent"][0]["pollen"], {"plants": {"スギ": 4}})
        self.assertEqual(out["pollen_source"], pollen.ATTRIBUTION)

    def test_no_pollen_no_source(self):
        out = self.run_records({})
        self.assertNotIn("pollen", out["daily"][0])
        self.assertNotIn("pollen_source", out)

    def test_db_error_returns_without_pollen(self):
        out = self.run_records(error=RuntimeError("relation daily_pollen does not exist"))
        self.assertEqual(len(out["daily"]), 1)
        self.assertNotIn("pollen_source", out)


if __name__ == "__main__":
    unittest.main()
