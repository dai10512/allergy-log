"""DB にも外部の API にも繋がずに確かめられる、純粋な関数のテスト（標準ライブラリの unittest だけ）。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from allergy_log.parse import normalize_parsed
from allergy_log.config import TZ, parse_user_id
from allergy_log.record import check_recorded_at, parse_items, validate
from allergy_log.repository import choose_user_id
from allergy_log.weather import at_hour, daily_mean, weather_text


class ParseItemsTest(unittest.TestCase):
    def test_words_and_numbers(self):
        self.assertEqual(parse_items("目のかゆみ=ひどい, 鼻づまり=ちょっと,くしゃみ=0"),
                         {"目のかゆみ": 2, "鼻づまり": 1, "くしゃみ": 0})

    def test_empty_parts_are_skipped(self):
        self.assertEqual(parse_items("目のかゆみ=なし,,"), {"目のかゆみ": 0})

    def test_missing_equal(self):
        with self.assertRaises(ValueError):
            parse_items("目のかゆみ")

    def test_missing_name(self):
        with self.assertRaises(ValueError):
            parse_items("=ひどい")

    def test_bad_level(self):
        for bad in ("目のかゆみ=3", "目のかゆみ=すごい", "目のかゆみ="):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_items(bad)


class ValidateTest(unittest.TestCase):
    def test_ok(self):
        validate({"目のかゆみ": 2, "鼻づまり": 0}, "before")

    def test_bool_level_is_rejected(self):
        with self.assertRaises(ValueError):
            validate({"目のかゆみ": True}, "before")

    def test_bad_level_and_status(self):
        with self.assertRaises(ValueError):
            validate({"目のかゆみ": 3}, "before")
        with self.assertRaises(ValueError):
            validate({"目のかゆみ": 1.0}, "before")
        with self.assertRaises(ValueError):
            validate({"目のかゆみ": 1}, "later")


class CheckRecordedAtTest(unittest.TestCase):
    NOW = datetime(2026, 12, 17, 8, 0, tzinfo=TZ)

    def test_none_and_past_are_ok(self):
        check_recorded_at(None, self.NOW)
        check_recorded_at(self.NOW - timedelta(days=3), self.NOW)

    def test_small_clock_skew_is_ok(self):
        check_recorded_at(self.NOW + timedelta(minutes=10), self.NOW)

    def test_future_is_rejected(self):
        with self.assertRaises(ValueError):
            check_recorded_at(self.NOW + timedelta(minutes=11), self.NOW)

    def test_other_timezone_is_compared_as_instant(self):
        # UTC の 23:30（前日）は日本時間の 8:30 なので、30分先で弾く
        with self.assertRaises(ValueError):
            check_recorded_at(datetime.fromisoformat("2026-12-16T23:30:00+00:00"), self.NOW)
        check_recorded_at(datetime.fromisoformat("2026-12-16T22:55:00+00:00"), self.NOW)

    def test_one_year_ago_is_ok(self):
        check_recorded_at(self.NOW - timedelta(days=365), self.NOW)

    def test_older_than_one_year_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "1年より前"):
            check_recorded_at(self.NOW - timedelta(days=365, minutes=1), self.NOW)

    def test_naive_is_rejected(self):
        with self.assertRaises(ValueError):
            check_recorded_at(datetime(2026, 12, 17, 7, 0), self.NOW)


class WeatherTextTest(unittest.TestCase):
    def test_known_unknown_none(self):
        self.assertEqual(weather_text(0), "快晴")
        self.assertEqual(weather_text(63), "雨")
        self.assertEqual(weather_text(42), "不明（42）")
        self.assertIsNone(weather_text(None))


class HourlyHelpersTest(unittest.TestCase):
    HOURLY = {
        "time": ["2026-12-16T06:00", "2026-12-16T07:00", "2026-12-16T08:00",
                 "2026-12-17T07:00", "2026-12-17T08:00"],
        "rh": [60, 70, None, 50, 54],
    }

    def test_daily_mean_skips_none(self):
        self.assertEqual(daily_mean(self.HOURLY, "rh"), {"2026-12-16": 65.0, "2026-12-17": 52.0})

    def test_daily_mean_missing_key(self):
        self.assertEqual(daily_mean(self.HOURLY, "pm2_5"), {})
        self.assertEqual(daily_mean({}, "rh"), {})

    def test_at_hour_default_is_7am(self):
        self.assertEqual(at_hour(self.HOURLY, "rh"), {"2026-12-16": 70, "2026-12-17": 50})

    def test_at_hour_other_time(self):
        self.assertEqual(at_hour(self.HOURLY, "rh", "08:00"), {"2026-12-16": None, "2026-12-17": 54})


class NormalizeParsedTest(unittest.TestCase):
    def test_valid(self):
        raw = {"items": [{"symptom": " 目のかゆみ ", "level": 2}, {"symptom": "鼻水", "level": 0}],
               "medication_status": "before", "note": " 朝から ", "minutes_ago": 30,
               "place": " 町田市 "}
        self.assertEqual(normalize_parsed(raw), {"items": {"目のかゆみ": 2, "鼻水": 0},
                                                 "medication_status": "before", "note": "朝から",
                                                 "minutes_ago": 30, "place": "町田市"})

    def test_drops_bad_values(self):
        raw = {"items": [{"symptom": "目のかゆみ", "level": True},   # bool は段階として認めない
                         {"symptom": "鼻づまり", "level": 3},
                         {"symptom": "", "level": 1},
                         {"symptom": "くしゃみ", "level": 1.0},
                         "くしゃみ"],
               "medication_status": "maybe", "note": "  ", "minutes_ago": True,
               "place": 13}
        self.assertEqual(normalize_parsed(raw), {"items": {}, "medication_status": "before",
                                                 "note": None, "minutes_ago": 0, "place": None})

    def test_minutes_are_clamped(self):
        self.assertEqual(normalize_parsed({"minutes_ago": -5})["minutes_ago"], 0)
        self.assertEqual(normalize_parsed({"minutes_ago": 99999})["minutes_ago"], 24 * 60)
        self.assertEqual(normalize_parsed({"minutes_ago": "30"})["minutes_ago"], 0)

    def test_missing_fields(self):
        self.assertEqual(normalize_parsed({}), {"items": {}, "medication_status": "before",
                                                "note": None, "minutes_ago": 0, "place": None})

    def test_place_is_trimmed(self):
        self.assertIsNone(normalize_parsed({"place": "  "})["place"])
        self.assertEqual(len(normalize_parsed({"place": "あ" * 100})["place"]), 40)

    def test_not_a_place_is_home(self):
        for v in ("家", " 自宅 ", "会社", "null"):
            self.assertIsNone(normalize_parsed({"place": v})["place"], v)
        self.assertEqual(normalize_parsed({"place": "那覇市"})["place"], "那覇市")

    def test_broken_shape_raises(self):
        with self.assertRaises(ValueError):
            normalize_parsed(["目のかゆみ"])
        with self.assertRaises(ValueError):
            normalize_parsed({"items": "目のかゆみ=2"})


if __name__ == "__main__":
    unittest.main()


class ParseUserIdTest(unittest.TestCase):
    def test_empty_is_none(self):
        self.assertIsNone(parse_user_id(None))
        self.assertIsNone(parse_user_id("  "))

    def test_value(self):
        self.assertEqual(parse_user_id(" 2 "), 2)

    def test_rejects_bad(self):
        for bad in ("0", "-1", "abc", "1.5"):
            with self.assertRaises(SystemExit, msg=bad):
                parse_user_id(bad)


class ChooseUserIdTest(unittest.TestCase):
    def test_single_user_when_not_configured(self):
        self.assertEqual(choose_user_id(None, [1]), 1)

    def test_configured_must_exist(self):
        self.assertEqual(choose_user_id(2, [1, 2]), 2)
        with self.assertRaises(LookupError):
            choose_user_id(3, [1, 2])

    def test_ambiguous_or_empty_stops(self):
        # 2人以上で指定がないときは、取り違えないように止める
        with self.assertRaises(LookupError):
            choose_user_id(None, [1, 2])
        with self.assertRaises(LookupError):
            choose_user_id(None, [])
