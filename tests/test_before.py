"""申告前の1時間ごとの天気（before.py・weather.fetch_hours）。DB と通信は偽物に替える。"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock

from allergy_log import before, weather
from allergy_log.config import TZ, Config
from allergy_log.repository import Area

CFG = Config(database_url="x")
NOW = datetime(2026, 12, 27, 23, 0, tzinfo=TZ)
AT = datetime(2026, 12, 27, 10, 38, tzinfo=TZ)
NAGO = Area(2, "沖縄県名護市", 26.592, 127.977)
NAHA = Area(3, "沖縄県那覇市", 26.212, 127.679)
MOTOBU = Area(4, "沖縄県本部町", 26.658, 127.898)


def hours(at: datetime = AT, rain: dict[int, float] | None = None, humidity=70) -> dict:
    """at の前の全時間の値。rain は {何番目に新しいか（0 が最後の正時）: mm}。"""
    rain = rain or {}
    return {t: {"precipitation": Decimal(str(rain.get(i, 0))), "humidity": humidity}
            for i, t in enumerate(reversed(before.window(at)))}


class WindowTest(unittest.TestCase):
    def test_ends_at_the_last_full_hour(self):
        w = before.window(AT)
        self.assertEqual(len(w), before.HOURS_BEFORE)
        self.assertEqual(w[-1], datetime(2026, 12, 27, 10, 0, tzinfo=TZ))
        self.assertEqual(w[0], datetime(2026, 12, 26, 11, 0, tzinfo=TZ))

    def test_on_the_hour_and_other_timezone(self):
        at = datetime.fromisoformat("2026-12-27T01:00:00+00:00")  # 日本時間 10:00
        self.assertEqual(before.window(at)[-1], datetime(2026, 12, 27, 10, 0, tzinfo=TZ))

    def test_length_is_changed_in_one_place(self):
        with mock.patch.object(before, "HOURS_BEFORE", 12):
            out = before.describe(AT, hours())
        self.assertEqual(len(out["hourly"]["rain_mm"]), 12)


class DescribeTest(unittest.TestCase):
    def test_hours_since_the_last_rain(self):
        out = before.describe(AT, hours(rain={10: 0.5, 11: 1.0, 20: 3.2}))
        self.assertEqual(out["hours_since_rain"], 10.6)  # 27日 0:00 までの雨 → 10:38
        self.assertEqual(out["rain_total_mm"], 4.7)
        self.assertEqual(out["hourly_to"], "2026-12-27T10:00+09:00")
        self.assertEqual(out["hourly"]["rain_mm"][-11:-9], [0.5, 0.0])  # 古い順
        self.assertEqual(out["hourly"]["humidity_pct"], [70] * 24)

    def test_drizzle_below_the_threshold_is_not_rain(self):
        out = before.describe(AT, hours(rain={3: 0.4}))
        self.assertIsNone(out["hours_since_rain"])
        self.assertEqual(out["rain_total_mm"], 0.4)

    def test_missing_hours_are_not_reported_as_dry(self):
        v = hours(rain={10: 2.0})
        del v[before.window(AT)[-6]]  # 雨より新しい時間が欠けている → 最後の雨は決まらない
        out = before.describe(AT, v)
        self.assertNotIn("hours_since_rain", out)
        self.assertNotIn("rain_total_mm", out)
        self.assertIsNone(out["hourly"]["rain_mm"][-6])

    def test_missing_hours_before_the_last_rain_do_not_matter(self):
        v = hours(rain={10: 2.0})
        del v[before.window(AT)[0]]
        out = before.describe(AT, v)
        self.assertEqual(out["hours_since_rain"], 10.6)
        self.assertNotIn("rain_total_mm", out)


class WeatherBeforeTest(unittest.TestCase):
    def run_it(self, rows, stored=None, fetch=None, cfg=CFG, days=14):
        """rows は [(id, 時刻, 場所)]、stored は {area_id: {正時: 値}}（hourly_weather の中身）。"""
        rows = [{"id": i, "recorded_at": at, "levels": {"鼻の症状": "つらい"}, "area": area} for i, at, area in rows]
        fetch = fetch or mock.Mock(side_effect=AssertionError("取りに行かないはず"))
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.records_with_area", return_value=rows) as r, \
             mock.patch("allergy_log.repository.hourly_between",
                        side_effect=lambda c, a, s, e: dict((stored or {}).get(a, {}))):
            out = before.weather_before(conn, cfg, user_id=1, days=days, now=NOW, fetch=fetch)
        conn.execute.assert_not_called()  # 書き込みはしない
        conn.commit.assert_not_called()
        return out, fetch, r

    def test_home_is_read_from_the_db_without_fetching(self):
        out, fetch, _ = self.run_it([(22, AT, NAGO)], {2: hours(rain={10: 0.5})})
        fetch.assert_not_called()
        rec = out["records"][0]
        self.assertEqual((rec["id"], rec["place"], rec["hours_since_rain"]), (22, "沖縄県名護市", 10.6))
        self.assertNotIn("weather_error", rec)

    def test_other_place_is_fetched_once_with_its_location(self):
        earlier = AT - timedelta(days=2)
        fetch = mock.Mock(return_value={**hours(earlier, {1: 1}), **hours(AT, {2: 1})})
        out, fetch, _ = self.run_it([(1, earlier, NAHA), (2, AT, NAHA)], fetch=fetch)
        fetch.assert_called_once_with(26.212, 127.679, date(2026, 12, 24), date(2026, 12, 27),
                                      timeout=before.FETCH_TIMEOUT_SEC)
        self.assertEqual([r["hours_since_rain"] for r in out["records"]], [1.6, 2.6])

    def test_only_hours_missing_from_the_db_are_filled(self):
        all_hours = hours(rain={0: 0, 10: 2})
        stored = {t: v for t, v in all_hours.items() if t.hour <= 7 or t.date() < AT.date()}  # 朝7時に取ったあと
        fetch = mock.Mock(return_value={t: {"precipitation": 9.9 if t in stored else 0.0, "humidity": 1}
                                        for t in all_hours})
        out, fetch, _ = self.run_it([(1, AT, NAGO)], {2: stored}, fetch)
        self.assertEqual(fetch.call_args.args[2:], (date(2026, 12, 27), date(2026, 12, 27)))
        self.assertEqual(out["records"][0]["rain_total_mm"], 2.0)  # DB にある時刻は DB の値のまま

    def test_source_down_keeps_records_and_does_not_retry_every_place(self):
        fetch = mock.Mock(side_effect=OSError("https://example.invalid/?latitude=26.212"))
        out, fetch, _ = self.run_it([(1, AT, NAHA), (2, AT, MOTOBU), (3, AT, NAGO)], {2: hours()}, fetch)
        self.assertEqual(fetch.call_count, 1)
        naha, motobu, nago = out["records"]
        self.assertEqual((naha["levels"], naha["weather_error"]), ({"鼻の症状": "つらい"}, "OSError"))
        self.assertEqual(motobu["weather_error"], "OSError")
        self.assertNotIn("hourly", naha)
        self.assertNotIn("weather_error", nago)  # 貯めてある分は、取得元が落ちていても読める
        self.assertNotIn("26.212", str(out))     # 座標は出さない

    def test_partly_missing_keeps_what_is_known(self):
        stored = hours()
        del stored[before.window(AT)[-1]]
        out, _, _ = self.run_it([(1, AT, NAGO)], {2: stored}, mock.Mock(side_effect=TimeoutError()))
        rec = out["records"][0]
        self.assertEqual(rec["weather_error"], "TimeoutError")
        self.assertNotIn("hours_since_rain", rec)
        self.assertEqual(rec["hourly"]["humidity_pct"][0], 70)

    def test_source_without_values(self):
        out, _, _ = self.run_it([(1, AT, NAHA)], fetch=mock.Mock(return_value={}))
        self.assertEqual(out["records"][0]["weather_error"], "NoData")

    def test_record_without_place_or_location(self):
        out, fetch, _ = self.run_it([(1, AT, None), (2, AT, Area(1, "既定の地点（.env）", None, None))])
        fetch.assert_not_called()
        self.assertEqual([r["weather_error"] for r in out["records"]], ["NoHomeArea", "NoHomeArea"])

    def test_days_are_clamped_and_start_at_midnight_jst(self):
        for days, first in ((1, date(2026, 12, 21)), (14, date(2026, 12, 14)), (999, date(2026, 9, 29))):
            with self.subTest(days=days):
                out, _, r = self.run_it([], days=days)
                self.assertEqual(out["from"], first.isoformat())
                self.assertEqual(r.call_args.args[2], datetime(first.year, first.month, first.day, tzinfo=TZ))


class FetchHoursTest(unittest.TestCase):
    def test_request_and_shape(self):
        body = {"hourly": {"time": ["2026-12-26T23:00", "2026-12-27T00:00"],
                           "precipitation": [0.5, None], "relative_humidity_2m": [88, 90]}}
        with mock.patch("allergy_log.weather._get_json", return_value=body) as g:
            out = weather.fetch_hours(26.2, 127.6, date(2026, 12, 26), date(2026, 12, 27), timeout=5)
        url, params = g.call_args.args
        self.assertEqual(url, weather.FORECAST_URL)
        self.assertEqual((params["start_date"], params["end_date"], params["timezone"]),
                         ("2026-12-26", "2026-12-27", "Asia/Tokyo"))
        self.assertEqual(g.call_args.kwargs, {"timeout": 5})
        self.assertEqual(out[datetime(2026, 12, 26, 23, tzinfo=TZ)], {"precipitation": 0.5, "humidity": 88})
        self.assertEqual(out[datetime(2026, 12, 27, 0, tzinfo=TZ)], {"precipitation": None, "humidity": 90})


class ToolTest(unittest.TestCase):
    def test_tool_is_read_only_and_says_the_length(self):
        import asyncio

        from allergy_log.mcp_server import mcp
        tool = {t.name: t for t in asyncio.run(mcp.list_tools())}["get_weather_before"]
        self.assertTrue(tool.annotations.read_only_hint)
        self.assertIn(f"{before.HOURS_BEFORE} 時間", tool.description)


if __name__ == "__main__":
    unittest.main()
