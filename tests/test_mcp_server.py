"""MCP サーバーの、DB にも外部の API にも繋がない関数のテスト（標準ライブラリの unittest だけ）。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
"""
from __future__ import annotations

import asyncio
import json
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest import mock

from mcp.server.mcpserver.exceptions import ToolError

from allergy_log import agent, mcp_server
from allergy_log.config import TZ
from allergy_log.mcp_server import (
    DEFAULT_MCP_PORT, clamp_days, clean_items, clean_note, compact_day, compact_record, dir16, parse_port,
    mcp, parse_bind_host, parse_recorded_at, public_host, transport_security, use_http,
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
        self.assertEqual(clean_items({" 目のかゆみ ": "つらい", "鼻水": "なし", "鼻": "少しある", "くしゃみ": None}),
                         {"目のかゆみ": "severe", "鼻水": "none", "鼻": "mild", "くしゃみ": None})

    def test_null_is_kept_as_not_applicable(self):
        self.assertEqual(clean_items({"鼻": None}), {"鼻": None})

    def test_numbers_are_rejected_with_a_hint(self):
        for bad in (0, 1, 2, "2", True, 1.5):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "言葉で渡す"):
                clean_items({"目のかゆみ": bad})

    def test_rejects_bad_shapes(self):
        for bad in ({}, [], "目のかゆみ=2", {"": "なし"}, {"目のかゆみ": "ひどい"}, {"目のかゆみ": "ちょっと"},
                    {"あ" * 31: "なし"}):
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
               "place": "東京都町田市", "weather_text": "晴れ", "temperature": Decimal("5.0"), "humidity": 60,
               "wind_speed": None, "wind_dir_16": "北", "pm2_5": Decimal("12.3")}
        self.assertEqual(compact_record(row), {
            "id": 5, "recorded_at": "2026-12-17T08:00+09:00", "levels": {"鼻水": 1},
            "place": "東京都町田市", "weather": "晴れ", "temperature_c": 5.0,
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


class TrendToolTest(unittest.TestCase):
    """画面の「AI に聞く」と MCP で、同じ記録から同じ数字が出ること。"""
    CONDITIONS = [{"field": "humidity", "min": 70}, {"field": "pollen", "min": 3, "pollen_name": "スギ"}]

    def setUp(self):
        self.data = {"days": 12, "pollen_source": "出典", "daily": [
            {"day": date(2026, 12, n), "at7_humidity": Decimal(80 if n % 2 else 50), "precipitation_sum": Decimal(n % 3),
             "levels": {"目のかゆみ": "つらい" if n % 2 else "なし", "鼻水": None if n == 5 else "少しある"} if n != 9 else None,
             "pollen": {"types": {"樹木": 2}, "plants": {"スギ": 4 if n > 4 else 0}}} for n in range(1, 13)]}
        for target, kw in (("_connect", {"return_value": mock.MagicMock()}), ("_user_id", {"return_value": 7})):
            p = mock.patch.object(mcp_server, target, **kw)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(mcp_server.web, "page_data", return_value=self.data)
        self.page_data = p.start()
        self.addCleanup(p.stop)

    def test_same_numbers_as_the_page(self):
        box = agent.Toolbox(self.data)
        args = {"symptom": "目のかゆみ", "conditions": self.CONDITIONS}
        for name, a, got in (("summarize_trends", {}, mcp_server.summarize_trends()),
                             ("compare_conditions", args, mcp_server.compare_conditions(**args))):
            with self.subTest(name):
                want = json.loads(box.run(name, a))
                self.assertEqual({k: got[k] for k in want}, want)
                self.assertEqual((got["from"], got["to"], got["pollen_source"]), ("2026-12-01", "2026-12-12", "出典"))

    def test_period(self):
        for kw, period in (({}, "30"), ({"days": 1}, "7"), ({"days": 999}, "365"), ({"days": 14, "this_month": True}, "month")):
            mcp_server.summarize_trends(**kw)
            self.assertEqual(self.page_data.call_args.args[1:], (7, period))

    def test_errors_tell_how_to_fix(self):
        with self.assertRaisesRegex(ToolError, "目のかゆみ"):  # ある症状の名前を返す
            mcp_server.compare_conditions("頭痛", self.CONDITIONS)
        with self.assertRaisesRegex(ToolError, "min か max"):
            mcp_server.compare_conditions("鼻水", [{"field": "humidity"}])
        self.data["daily"] = [{"day": date(2026, 12, 1), "levels": None}]
        with self.assertRaisesRegex(ToolError, "記録はありません"):
            mcp_server.summarize_trends()

    def test_rain_averages_are_the_same(self):
        records = [{"recorded_at": f"2026-12-{n:02}T09:00+09:00", "levels": {"鼻水": "つらい" if n < 5 else "なし", "目": None},
                    **({"hours_since_rain": h} if h != "?" else {})}
                   for n, h in enumerate((1.0, 5.9, 6.0, 13.0, None, "?"), 1)]
        found = {"records": records}
        want = json.loads(agent.Toolbox(self.data, lambda: found).run("weather_before_records", {}))
        with mock.patch.object(mcp_server.before, "weather_before", return_value=found), \
                mock.patch.object(mcp_server, "_cfg"):
            got = mcp_server.get_weather_before()
        self.assertEqual(got["averages_by_hours_since_rain"], want["averages_by_hours_since_rain"])
        self.assertEqual(got["averages_by_hours_since_rain"]["鼻水"]["雨がやんで6時間未満"]["records"], 2)

    def test_schema_is_shared_and_read_only(self):
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
        shared = next(t for t in agent.TOOLS if t["name"] == "compare_conditions")["input_schema"]["properties"]
        schema = tools["compare_conditions"].input_schema
        self.assertEqual(schema["properties"]["conditions"]["items"], shared["conditions"]["items"])
        self.assertEqual(sorted(schema["required"]), ["conditions", "symptom"])
        for name in ("summarize_trends", "compare_conditions"):
            self.assertTrue(tools[name].annotations.read_only_hint)
            self.assertNotIn("user", " ".join(tools[name].input_schema["properties"]))  # だれの記録かは選べない


class TransportSecurityTest(unittest.TestCase):
    def test_only_this_port_on_loopback(self):
        s = transport_security(8766)
        self.assertTrue(s.enable_dns_rebinding_protection)
        self.assertEqual(s.allowed_hosts, ["127.0.0.1:8766", "localhost:8766"])
        self.assertEqual(s.allowed_origins, ["http://127.0.0.1:8766", "http://localhost:8766"])
        self.assertFalse(any(h.endswith(":*") for h in s.allowed_hosts + s.allowed_origins))

    def test_local_public_url_adds_nothing(self):
        for url in (None, "", "http://127.0.0.1:8766/mcp"):
            with self.subTest(url=url):
                s = transport_security(8766, url)
                self.assertEqual(s.allowed_hosts, ["127.0.0.1:8766", "localhost:8766"])

    def test_public_url_adds_only_that_host(self):
        s = transport_security(8766, "https://MCP.Example.com/mcp")
        self.assertEqual(s.allowed_hosts, ["127.0.0.1:8766", "localhost:8766", "mcp.example.com"])
        self.assertEqual(s.allowed_origins[-1], "https://mcp.example.com")
        self.assertFalse(any("*" in h for h in s.allowed_hosts + s.allowed_origins))

    def test_public_url_keeps_explicit_port(self):
        self.assertEqual(public_host("https://mcp.example.com:8443/mcp"), "mcp.example.com:8443")

    def test_public_url_rejects_bad(self):
        for bad in ("https://mcp.example.com/", "https://mcp.example.com/other", "https://user:pw@mcp.example.com/mcp"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                public_host(bad)


class BindHostTest(unittest.TestCase):
    def test_default_is_loopback(self):
        self.assertEqual(parse_bind_host(None), "127.0.0.1")
        self.assertEqual(parse_bind_host(" "), "127.0.0.1")

    def test_container(self):
        self.assertEqual(parse_bind_host("0.0.0.0"), "0.0.0.0")

    def test_rejects_others(self):
        for bad in ("192.168.0.10", "localhost", "::"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                parse_bind_host(bad)


class HealthzTest(unittest.TestCase):
    def test_ok_without_auth(self):
        from fastapi.testclient import TestClient
        from allergy_log.http_app import create_app
        app = create_app(mcp, transport_security(8766))
        with TestClient(app, base_url="http://10.0.1.5:8766") as client:  # ロードバランサーは IP で叩いてくる
            r = client.get("/healthz")
            head, docs, spec = client.head("/healthz"), client.get("/docs"), client.get("/openapi.json")
        self.assertEqual((r.status_code, r.text), (200, "ok"))
        self.assertEqual(head.status_code, 200)
        self.assertEqual((docs.status_code, spec.status_code), (404, 404))  # 本番では仕様の画面を出さない

    def test_docs_only_when_asked(self):
        """手元では /docs が出て、載るのは画面の API だけ（ログインの窓口などは載せない）。"""
        from fastapi.testclient import TestClient
        from allergy_log import web
        from allergy_log.http_app import create_app
        from tests.test_web import CS, S
        routes = web.routes(S, CS, lambda: None, decode=lambda t: {}, analyzer=object())
        client = TestClient(create_app(mcp, transport_security(8766), routes, web.API_SPECS, docs=True))
        self.assertEqual(client.get("/docs").status_code, 200)
        self.assertEqual(set(client.get("/openapi.json").json()["paths"]), {web.API_PATH, web.ANALYSIS_PATH})


class ExportDeleteTest(unittest.TestCase):
    def test_export_record_adds_extras(self):
        from allergy_log.mcp_server import export_record
        row = {"id": 1, "recorded_at": datetime(2026, 12, 18, 8, 0, tzinfo=TZ), "levels": {"目のかゆみ": 1},
               "medication_status": "after", "medicine_name": "抗ヒスタミン", "pressure": Decimal("1012.3"),
               "pm10": None, "temperature": Decimal("8.5")}
        rec = export_record(row)
        self.assertEqual(rec["medicine_name"], "抗ヒスタミン")
        self.assertEqual(rec["medication_status"], "after")  # 前の記録の値は書き出しに残す
        self.assertNotIn("medication_status", export_record({**row, "medication_status": "unknown"}))  # 今の記録
        self.assertEqual(rec["pressure_hpa"], 1012.3)
        self.assertEqual(rec["temperature_c"], 8.5)
        self.assertNotIn("pm10", rec)

    def test_delete_needs_exact_phrase(self):
        from unittest import mock

        from allergy_log.mcp_server import DELETE_PHRASE, do_delete_records
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.delete_user_records", return_value=3) as d, \
             mock.patch("allergy_log.repository.count_user_records", return_value=3):
            for bad in ("", "消す", "はい", None):
                with self.assertRaises(ValueError):
                    do_delete_records(conn, user_id=1, confirm=bad, expected_count=3)
            with self.assertRaisesRegex(ValueError, "3 件"):  # 件数が違えば消さず、今の件数を伝える
                do_delete_records(conn, user_id=1, confirm=DELETE_PHRASE, expected_count=2)
            d.assert_not_called()
            self.assertEqual(do_delete_records(conn, user_id=1, confirm=f" {DELETE_PHRASE} ",
                                               expected_count=3)["deleted"], 3)
        d.assert_called_once_with(conn, 1)
        conn.commit.assert_called_once()

    def test_delete_rolls_back_when_count_changed_meanwhile(self):
        from unittest import mock

        from allergy_log.mcp_server import DELETE_PHRASE, do_delete_records
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.count_user_records", return_value=3), \
             mock.patch("allergy_log.repository.delete_user_records", return_value=4):
            with self.assertRaisesRegex(ValueError, "4 件"):
                do_delete_records(conn, user_id=1, confirm=DELETE_PHRASE, expected_count=3)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_update_record_checks_input_before_db(self):
        from unittest import mock

        from allergy_log.mcp_server import do_update_record
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.update_symptom_log") as u:
            for kwargs in ({}, {"items": {}}, {"items": {"目": 3}}, {"items": {"目": "ひどい"}},
                           {"note": "あ" * 201}):
                with self.assertRaises(ValueError):
                    do_update_record(conn, user_id=1, record_id=5, **kwargs)
            u.assert_not_called()
            u.return_value = False  # ほかの人の記録・ない id
            with self.assertRaisesRegex(ValueError, "見つかりません"):
                do_update_record(conn, user_id=1, record_id=5, note="x")
            conn.commit.assert_not_called()
            conn.rollback.assert_called_once()
            # 直した直後に消されていた
            u.return_value = True
            with mock.patch("allergy_log.repository.user_record", return_value=None):
                with self.assertRaisesRegex(ValueError, "見つかりません"):
                    do_update_record(conn, user_id=1, record_id=5, note="x")
            conn.reset_mock()
            # note="" はメモを消す（set_note=True, note=None）
            u.return_value = True
            with mock.patch("allergy_log.repository.user_record", return_value={
                    "id": 5, "recorded_at": datetime(2026, 12, 17, 8, 0, tzinfo=TZ), "levels": {"目": 1}}):
                out = do_update_record(conn, user_id=1, record_id=5, note="")
            self.assertEqual(u.call_args.kwargs["note"], None)
            self.assertTrue(u.call_args.kwargs["set_note"])
            self.assertEqual(out["levels"], {"目": 1})
            conn.commit.assert_called_once()

    def test_delete_record_needs_matching_minute(self):
        from unittest import mock

        from allergy_log.mcp_server import do_delete_record
        conn = mock.MagicMock()
        row = {"id": 5, "recorded_at": datetime(2026, 12, 17, 8, 30, 42, tzinfo=TZ), "levels": {"目": 1}}
        with mock.patch("allergy_log.repository.user_record", return_value=row), \
             mock.patch("allergy_log.repository.delete_user_record", return_value=1) as d:
            for bad in ("2026-12-17T08:31", "2026-12-17T08:29:59", "2026-12-17T08:30Z", "2026-12-17"):
                with self.assertRaisesRegex(ValueError, "消していません"):
                    do_delete_record(conn, user_id=1, record_id=5, expected_recorded_at=bad)
            with self.assertRaisesRegex(ValueError, "ISO 8601"):
                do_delete_record(conn, user_id=1, record_id=5, expected_recorded_at="あした")
            d.assert_not_called()
            # 秒は見ない。別の時差で書いても同じ時刻なら消す
            out = do_delete_record(conn, user_id=1, record_id=5, expected_recorded_at="2026-12-16T23:30:00+00:00")
            self.assertEqual(out["recorded_at"], "2026-12-17T08:30+09:00")
            d.assert_called_once_with(conn, 1, 5)
        with mock.patch("allergy_log.repository.user_record", return_value=None):
            with self.assertRaisesRegex(ValueError, "見つかりません"):
                do_delete_record(conn, user_id=1, record_id=5, expected_recorded_at="2026-12-17T08:30")
        # 確かめてから消すまでに、ほかの呼び出しで消されていた
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.user_record", return_value=row), \
             mock.patch("allergy_log.repository.delete_user_record", return_value=0):
            with self.assertRaisesRegex(ValueError, "見つかりません"):
                do_delete_record(conn, user_id=1, record_id=5, expected_recorded_at="2026-12-17T08:30")
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_tool_annotations_and_schemas(self):
        import asyncio

        from allergy_log.mcp_server import mcp
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
        self.assertTrue(tools["delete_my_records"].annotations.destructive_hint)
        self.assertTrue(tools["export_my_records"].annotations.read_only_hint)
        self.assertIn("expected_count", tools["delete_my_records"].input_schema["required"])
        for name in ("update_record", "delete_record"):
            self.assertTrue(tools[name].annotations.destructive_hint)
            self.assertFalse(tools[name].annotations.read_only_hint)
        props = tools["update_record"].input_schema["properties"]
        self.assertEqual(tools["update_record"].input_schema["required"], ["record_id"])
        self.assertEqual(props["record_id"]["minimum"], 1)
        self.assertIn("null", str(props["items"]))
        self.assertEqual(sorted(tools["delete_record"].input_schema["required"]),
                         ["expected_recorded_at", "record_id"])


if __name__ == "__main__":
    unittest.main()



class LevelDescriptionTest(unittest.TestCase):
    """道具の説明に、段階の定義と値なし（null）の扱いがあること。"""

    def test_record_description_has_definitions(self):
        from allergy_log.mcp_server import RECORD_DESCRIPTION
        for word in ("少しある", "つらい", "まぶたがちょっと重い", "開けるのもつらい", "薬を使わなくても", "ほとんど呼吸ができない", "null", "「なし」とは別物"):
            self.assertIn(word, RECORD_DESCRIPTION)
        self.assertNotIn("ひどい", RECORD_DESCRIPTION)

    def test_does_not_ask_medication(self):
        """薬の前後は聞かない・受け取らない。薬が効いていそうな症状は null にする。"""
        import asyncio

        from allergy_log.mcp_server import RECORD_DESCRIPTION, mcp
        self.assertIn("ユーザーに聞かない", RECORD_DESCRIPTION)
        self.assertIn("薬が効いていそうな症状（点鼻薬なら鼻、目薬なら目など）は null", RECORD_DESCRIPTION)
        for tool in asyncio.run(mcp.list_tools()):
            self.assertNotIn("medication_status", tool.input_schema.get("properties", {}), tool.name)
            self.assertNotIn("medication_status", tool.description, tool.name)

    def test_schema_takes_words(self):
        import asyncio

        from allergy_log.mcp_server import mcp
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
        for name in ("record_symptom", "update_record"):
            items = tools[name].input_schema["properties"]["items"]
            self.assertEqual(items["additionalProperties"]["enum"], ["なし", "少しある", "つらい", None])
        self.assertIn("つらい", tools["get_records"].description)
