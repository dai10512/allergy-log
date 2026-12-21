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
    def test_words_and_null(self):
        self.assertEqual(parse_items("目のかゆみ=つらい, 鼻づまり=少しある,くしゃみ=なし,鼻水=null"),
                         {"目のかゆみ": "severe", "鼻づまり": "mild", "くしゃみ": "none", "鼻水": None})

    def test_empty_parts_are_skipped(self):
        self.assertEqual(parse_items("目のかゆみ=なし,,"), {"目のかゆみ": "none"})

    def test_missing_equal(self):
        with self.assertRaises(ValueError):
            parse_items("目のかゆみ")

    def test_missing_name(self):
        with self.assertRaises(ValueError):
            parse_items("=つらい")

    def test_numbers_are_rejected_with_a_hint(self):
        for bad in ("目のかゆみ=0", "目のかゆみ=2"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "言葉で渡す"):
                parse_items(bad)

    def test_bad_level(self):
        for bad in ("目のかゆみ=すごい", "目のかゆみ=", "目のかゆみ=ちょっと", "目のかゆみ=ひどい"):  # 前の言葉も受け付けない
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_items(bad)


class ValidateTest(unittest.TestCase):
    def test_ok(self):
        validate({"目のかゆみ": "severe", "鼻づまり": "none", "鼻水": "mild", "くしゃみ": None}, "before")

    def test_numbers_and_bool_are_rejected(self):
        for bad in (0, 1, 2, True, 1.0, "つらい", "ひどい"):  # DB の値（none/mild/severe）か None だけ
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate({"目のかゆみ": bad}, "before")

    def test_bad_status(self):
        with self.assertRaises(ValueError):
            validate({"目のかゆみ": "mild"}, "later")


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
        raw = {"items": [{"symptom": " 目のかゆみ ", "level": "つらい"}, {"symptom": "鼻水", "level": "なし"},
                         {"symptom": "くしゃみ", "level": None}],
               "medication_status": "before", "note": " 朝から ", "minutes_ago": 30,
               "place": " 町田市 "}
        self.assertEqual(normalize_parsed(raw), {"items": {"目のかゆみ": "つらい", "鼻水": "なし", "くしゃみ": None},
                                                 "medication_status": "before", "note": "朝から",
                                                 "minutes_ago": 30, "place": "町田市"})

    def test_drops_bad_values(self):
        raw = {"items": [{"symptom": "目のかゆみ", "level": True},   # bool・数字は段階として認めない
                         {"symptom": "鼻づまり", "level": 3},
                         {"symptom": "", "level": "少しある"},
                         {"symptom": "くしゃみ", "level": 1},
                         {"symptom": "鼻水", "level": "ひどい"},
                         {"symptom": "咳"},  # level がない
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


class LevelHelpersTest(unittest.TestCase):
    """段階（ENUM none < mild < severe ＋ 値なし）の変換と最大。"""

    def test_word_to_db_and_back(self):
        from allergy_log import repository as r
        self.assertEqual([r.level_from_word(w) for w in ("なし", "少しある", "つらい")], ["none", "mild", "severe"])
        self.assertIsNone(r.level_from_word(None))
        self.assertEqual([r.level_word(v) for v in ("none", "mild", "severe", None)], ["なし", "少しある", "つらい", None])

    def test_unknown_db_value_is_none_with_warning(self):  # Issue #52：KeyError で全体を落とさない
        from allergy_log import repository as r
        with self.assertLogs("allergy_log.repository", "WARNING") as logs:
            self.assertIsNone(r.level_word("moderate"))
            self.assertEqual(r.words_of_levels({"鼻水": "moderate", "目": "mild"}), {"鼻水": None, "目": "少しある"})
        self.assertIn("moderate", logs.output[0])

    def test_numbers_and_old_words_are_rejected(self):
        from allergy_log import repository as r
        for bad in (0, 2, "1", True, "ちょっと", "ひどい", "", "severe"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                r.level_from_word(bad)

    def test_max_level_skips_null(self):
        from allergy_log import repository as r
        self.assertEqual(r.max_level(["none", None, "mild"]), "mild")
        self.assertEqual(r.max_level(["mild", "severe", None, "none"]), "severe")
        self.assertEqual(r.max_level(["none", None]), "none")  # なし と 値なし は別物
        self.assertIsNone(r.max_level([None, None]))
        self.assertIsNone(r.max_level([]))

    def test_level_score_for_charts(self):
        from allergy_log import repository as r
        self.assertEqual([r.level_score(v) for v in ("none", "mild", "severe")], [0, 1, 2])
        self.assertEqual([r.level_score(v) for v in ("なし", "少しある", "つらい")], [0, 1, 2])
        self.assertIsNone(r.level_score(None))  # 値なしは点を打たない

    def test_localize_row(self):
        from allergy_log import repository as r
        row = r.localize_row({"levels": {"目": "severe", "鼻": None}, "max_level": "severe", "id": 1})
        self.assertEqual(row, {"levels": {"目": "つらい", "鼻": None}, "max_level": "つらい", "id": 1})
        self.assertEqual(r.localize_row({"levels": None, "max_level": None}), {"levels": None, "max_level": None})


class DustMigrationTest(unittest.TestCase):
    """012（黄砂）の SQL の形。"""

    def test_dust_columns_and_view(self):
        from allergy_log.db_init import INIT_DIR, init_files
        self.assertEqual(init_files()[-1].name, "012_dust.sql")
        sql = (INIT_DIR / "012_dust.sql").read_text()
        for col in ("weather_snapshots ADD COLUMN IF NOT EXISTS dust", "hourly_weather    ADD COLUMN IF NOT EXISTS dust",
                    "ADD COLUMN IF NOT EXISTS dust_mean", "ADD COLUMN IF NOT EXISTS at7_dust"):
            self.assertIn(col, sql)
        self.assertIn("CREATE OR REPLACE VIEW symptom_with_weather", sql)
        self.assertNotIn("DROP VIEW", sql)
        # ビューの列は最後に足すことしかできない
        self.assertLess(sql.index("a.name AS place"), sql.index("w.dust"))


class MigrationFileTest(unittest.TestCase):
    """011 の SQL の形（DB に繋がずに確かめられる範囲。実際の流れ方は README の手順で docker で確かめる）。"""

    def setUp(self):
        from allergy_log.db_init import INIT_DIR
        self.sql = (INIT_DIR / "011_symptom_level_enum.sql").read_text()

    def test_is_last_and_has_no_record_ids(self):
        from allergy_log.db_init import init_files
        self.assertIn("011_symptom_level_enum.sql", [f.name for f in init_files()])
        import re
        self.assertNotRegex(self.sql, r"\bid\s*=\s*\d")  # 特定の記録の id を書かない

    def test_enum_order_and_conversion(self):
        self.assertIn("CREATE TYPE symptom_level AS ENUM ('none', 'mild', 'severe')", self.sql)
        self.assertIn("WHEN 0 THEN 'none' WHEN 1 THEN 'mild' WHEN 2 THEN 'severe'", self.sql)
        self.assertIn("DROP CONSTRAINT", self.sql)
        self.assertIn("DROP NOT NULL", self.sql)

    def test_view_is_dropped_before_alter_and_recreated(self):
        self.assertLess(self.sql.index("DROP VIEW symptom_with_weather"), self.sql.index("ALTER COLUMN level TYPE"))
        self.assertLess(self.sql.index("ALTER COLUMN level TYPE"), self.sql.index("CREATE VIEW symptom_with_weather"))
