"""MCP サーバーの、DB にも外部の API にも繋がない関数のテスト（標準ライブラリの unittest だけ）。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
"""
from __future__ import annotations

import asyncio
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from allergy_log.config import TZ
from allergy_log.mcp_server import (
    DEFAULT_MCP_PORT, ApiKeyMiddleware, bearer_ok, clamp_days, clean_items, clean_note, compact_day, compact_record, dir16, parse_port,
    parse_api_key, parse_recorded_at, transport_security, use_http,
)


class Dir16Test(unittest.TestCase):
    def test_main_directions(self):
        self.assertEqual(dir16(0), "北")
        self.assertEqual(dir16(90), "東")
        self.assertEqual(dir16(Decimal("180")), "南")
        self.assertEqual(dir16(359), "北")
        self.assertIsNone(dir16(None))

    def test_half_rounds_up_like_sql(self):
        # 11.25 度はちょうど北と北北東の間。SQL の round と同じく切り上げて北北東
        self.assertEqual(dir16(11.25), "北北東")
        self.assertEqual(dir16(11.24), "北")
        self.assertEqual(dir16(348.75), "北")


class CleanItemsTest(unittest.TestCase):
    def test_strips_names(self):
        self.assertEqual(clean_items({" 目のかゆみ ": 2, "鼻水": 0}), {"目のかゆみ": 2, "鼻水": 0})

    def test_rejects_bad_shapes(self):
        for bad in ({}, [], "目のかゆみ=2", {"": 1}, {"目のかゆみ": 3}, {"目のかゆみ": True},
                    {"目のかゆみ": "2"}, {"あ" * 31: 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                clean_items(bad)


class CleanNoteTest(unittest.TestCase):
    def test_note(self):
        self.assertIsNone(clean_note(None))
        self.assertIsNone(clean_note("  "))
        self.assertEqual(clean_note(" 朝から "), "朝から")
        with self.assertRaises(ValueError):
            clean_note("あ" * 201)


class ParseRecordedAtTest(unittest.TestCase):
    NOW = datetime(2026, 12, 17, 8, 0, tzinfo=TZ)

    def test_empty_is_now(self):
        self.assertIsNone(parse_recorded_at(None, self.NOW))
        self.assertIsNone(parse_recorded_at(" ", self.NOW))

    def test_naive_is_jst(self):
        self.assertEqual(parse_recorded_at("2026-12-17T07:30", self.NOW),
                         datetime(2026, 12, 17, 7, 30, tzinfo=TZ))

    def test_with_offset(self):
        self.assertEqual(parse_recorded_at("2026-12-16T22:30:00+00:00", self.NOW),
                         datetime(2026, 12, 16, 22, 30, tzinfo=timezone.utc))

    def test_rejects_bad_text_future_and_old(self):
        for bad in ("きのう", "2026-13-01", "2026-12-17T09:00", "2025-12-01T08:00"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_recorded_at(bad, self.NOW)


class CompactTest(unittest.TestCase):
    def test_day_with_weather_and_levels(self):
        row = {"day": date(2026, 12, 16), "levels": {"目のかゆみ": 2},
               "precipitation_sum": Decimal("3.5"), "at7_weather_text": "雨",
               "at7_temperature": Decimal("6.1"), "at7_humidity": 88, "at7_wind_speed": Decimal("2.4"),
               "at7_wind_direction": 315, "at7_beaufort": 2, "at7_pm2_5": None,
               "day_is_forecast": False, "at7_is_forecast": True}
        self.assertEqual(compact_day(row), {
            "date": "2026-12-16",
            "at7": {"weather": "雨", "temperature_c": 6.1, "humidity_pct": 88, "wind_speed_ms": 2.4,
                    "wind_dir": "北西", "beaufort": 2},
            "rain_day_mm": 3.5, "forecast": ["at7"], "levels": {"目のかゆみ": 2}})

    def test_empty_day(self):
        self.assertEqual(compact_day({"day": date(2026, 12, 1), "levels": None}), {"date": "2026-12-01"})

    def test_record(self):
        row = {"id": 5, "recorded_at": datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc),
               "levels": {"鼻水": 1}, "medication_status": "before", "note": None,
               "weather_text": "晴れ", "temperature": Decimal("5.0"), "humidity": 60,
               "wind_speed": None, "wind_dir_16": "北", "pm2_5": Decimal("12.3")}
        self.assertEqual(compact_record(row), {
            "id": 5, "recorded_at": "2026-12-17T08:00+09:00", "levels": {"鼻水": 1},
            "medication_status": "before", "weather": "晴れ", "temperature_c": 5.0,
            "humidity_pct": 60, "wind_dir": "北", "pm2_5": 12.3})


class ClampDaysTest(unittest.TestCase):
    def test_clamp(self):
        self.assertEqual(clamp_days(1), 7)
        self.assertEqual(clamp_days(14), 14)
        self.assertEqual(clamp_days(1000), 365)


class UseHttpTest(unittest.TestCase):
    def test_default_is_stdio(self):
        self.assertFalse(use_http([], {}))
        self.assertFalse(use_http([], {"MCP_TRANSPORT": "stdio"}))

    def test_flag_or_env(self):
        self.assertTrue(use_http(["--http"], {}))
        self.assertTrue(use_http([], {"MCP_TRANSPORT": " HTTP "}))
        self.assertTrue(use_http(["--http"], {"MCP_TRANSPORT": "stdio"}))  # 引数が優先

    def test_rejects_unknown(self):
        with self.assertRaises(SystemExit):
            use_http([], {"MCP_TRANSPORT": "sse"})


class ParsePortTest(unittest.TestCase):
    def test_default_and_value(self):
        self.assertEqual(parse_port(None), DEFAULT_MCP_PORT)
        self.assertEqual(parse_port(" "), DEFAULT_MCP_PORT)
        self.assertEqual(parse_port("9000"), 9000)

    def test_rejects_bad(self):
        for bad in ("abc", "0", "65536", "-1", "80.5"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                parse_port(bad)


class TransportSecurityTest(unittest.TestCase):
    def test_only_this_port_on_loopback(self):
        s = transport_security(8766)
        self.assertTrue(s.enable_dns_rebinding_protection)
        self.assertEqual(s.allowed_hosts, ["127.0.0.1:8766", "localhost:8766"])
        self.assertEqual(s.allowed_origins, ["http://127.0.0.1:8766", "http://localhost:8766"])
        self.assertFalse(any(h.endswith(":*") for h in s.allowed_hosts + s.allowed_origins))


if __name__ == "__main__":
    unittest.main()


KEY = "k" * 43


class ParseApiKeyTest(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(parse_api_key(f"  {KEY} "), KEY)

    def test_rejects_missing_short_dummy_and_spaces(self):
        for bad in (None, "", "   ", "change-me", "CHANGE-ME", "k" * 31, "k" * 20 + " " + "k" * 20):
            with self.assertRaises(SystemExit, msg=repr(bad)) as cm:
                parse_api_key(bad)
            if bad and len(bad) >= 32:
                self.assertNotIn(bad.strip(), str(cm.exception))  # 鍵の中身をメッセージに出さない


class BearerOkTest(unittest.TestCase):
    def test_match(self):
        self.assertTrue(bearer_ok(f"Bearer {KEY}".encode(), KEY))
        self.assertTrue(bearer_ok(f"bearer {KEY}".encode(), KEY))  # 方式名は大文字・小文字を問わない

    def test_mismatch(self):
        for bad in (None, b"", KEY.encode(), f"Basic {KEY}".encode(), b"Bearer ", f"Bearer {KEY}x".encode(),
                    f"Bearer {KEY[:-1]}".encode(), "Bearer ｋ".encode()):
            self.assertFalse(bearer_ok(bad, KEY), bad)


class ApiKeyMiddlewareTest(unittest.TestCase):
    def call(self, scope):
        reached, sent = [], []

        async def app(scope, receive, send):
            reached.append(scope["type"])

        async def receive():
            return {}

        async def send(msg):
            sent.append(msg)

        asyncio.run(ApiKeyMiddleware(app, KEY)(scope, receive, send))
        return reached, sent

    def test_passes_with_key(self):
        reached, sent = self.call({"type": "http", "headers": [(b"authorization", f"Bearer {KEY}".encode())]})
        self.assertEqual(reached, ["http"])
        self.assertEqual(sent, [])

    def test_rejects_without_key(self):
        for headers in ([], [(b"authorization", b"Bearer wrong")]):
            reached, sent = self.call({"type": "http", "headers": headers})
            self.assertEqual(reached, [])  # MCP には届かない
            self.assertEqual(sent[0]["status"], 401)
            self.assertIn((b"www-authenticate", b'Bearer realm="allergy-log"'), sent[0]["headers"])

    def test_lifespan_passes(self):
        reached, _ = self.call({"type": "lifespan"})
        self.assertEqual(reached, ["lifespan"])
