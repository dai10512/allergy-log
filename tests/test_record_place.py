"""記録の場所（record.record_place と MCP の record_symptom の place）。DB と通信は偽物に替える。"""
import unittest
from unittest import mock

from allergy_log import mcp_server, record
from allergy_log.config import Config
from allergy_log.repository import Area
from mcp.server.mcpserver.exceptions import ToolError

CFG = Config(database_url="postgresql://x/y", latitude=10.0, longitude=20.0)
HOME = Area(5, "神奈川県横浜市港北区", 35.519, 139.633)
DEFAULT = Area(1, "既定の地点（.env）", None, None)
MACHIDA = Area(9, "東京都町田市", 35.546, 139.438)


class RecordPlaceTest(unittest.TestCase):
    def test_no_place_is_home(self):
        with mock.patch("allergy_log.repository.user_area", return_value=HOME) as ua, \
             mock.patch("allergy_log.repository.upsert_area") as up:
            self.assertEqual(record.record_place(None, 2, CFG, "  "), (HOME, (35.519, 139.633)))
        ua.assert_called_once_with(None, 2)
        up.assert_not_called()

    def test_default_area_uses_env(self):
        with mock.patch("allergy_log.repository.user_area", return_value=DEFAULT):
            self.assertEqual(record.record_place(None, 2, CFG), (DEFAULT, (10.0, 20.0)))

    def test_no_home(self):
        with mock.patch("allergy_log.repository.user_area", return_value=None):
            self.assertEqual(record.record_place(None, 2, CFG), (None, None))

    def test_place_is_resolved_and_saved(self):
        coords = mock.Mock(return_value=(35.546, 139.438))
        with mock.patch("allergy_log.repository.area_by_code", return_value=None), \
             mock.patch("allergy_log.repository.upsert_area", return_value=MACHIDA) as up, \
             mock.patch("allergy_log.repository.user_area") as ua:
            self.assertEqual(record.record_place("conn", 2, CFG, " 町田市 ", coordinates=coords),
                             (MACHIDA, (35.546, 139.438)))
        up.assert_called_once_with("conn", code="13209", name="東京都町田市", latitude=35.546, longitude=139.438)
        ua.assert_not_called()

    def test_town_is_a_place_of_its_own(self):
        """「名護市屋部」は、名護市とは別の場所として入る（記録に地名が残る）。"""
        yabu = Area(12, "沖縄県名護市屋部", 26.609, 127.95)
        with mock.patch("allergy_log.repository.area_by_code", return_value=None) as by_code, \
             mock.patch("allergy_log.repository.upsert_area", return_value=yabu) as up:
            self.assertEqual(record.record_place("conn", 2, CFG, "名護市屋部", coordinates=lambda p: (26.609, 127.95)),
                             (yabu, (26.609, 127.95)))
        by_code.assert_called_once_with("conn", "47209:屋部")
        up.assert_called_once_with("conn", code="47209:屋部", name="沖縄県名護市屋部", latitude=26.609, longitude=127.95)

    def test_unknown_town_writes_nothing(self):
        answer = [{"geometry": {"coordinates": [127.978, 26.592]}, "properties": {"title": "沖縄県名護市"}}]
        with mock.patch("allergy_log.repository.area_by_code", return_value=None), \
             mock.patch("allergy_log.repository.upsert_area") as up:
            with self.assertRaises(record.areas.AreaError) as cm:
                record.record_place("conn", 2, CFG, "名護市藪",
                                    coordinates=lambda p: record.areas.pick_coordinates(p, answer))
        self.assertEqual(cm.exception.candidates, ["沖縄県名護市"])
        up.assert_not_called()

    def test_known_place_skips_lookup(self):
        coords = mock.Mock()
        with mock.patch("allergy_log.repository.area_by_code", return_value=MACHIDA), \
             mock.patch("allergy_log.repository.upsert_area") as up:
            self.assertEqual(record.record_place("conn", 2, CFG, "町田市", coordinates=coords),
                             (MACHIDA, (35.546, 139.438)))
        coords.assert_not_called()
        up.assert_not_called()

    def test_ambiguous_place_writes_nothing(self):
        with mock.patch("allergy_log.repository.upsert_area") as up:
            with self.assertRaises(record.areas.AreaError) as cm:
                record.record_place(None, 2, CFG, "府中市", coordinates=mock.Mock())
        self.assertIn("東京都府中市", cm.exception.candidates)
        up.assert_not_called()


class DoRecordPlaceTest(unittest.TestCase):
    def run_record(self, area, loc, place=None):
        conn = mock.MagicMock()
        conn.execute.return_value.fetchone.return_value = (mcp_server.datetime(2026, 12, 18, 8, 0, tzinfo=mcp_server.TZ),)
        with mock.patch.object(mcp_server, "record_place", return_value=(area, loc)) as rp, \
             mock.patch.object(mcp_server, "record_symptom",
                               return_value={"symptom_log_id": 3, "weather": None, "weather_error": "OSError"}) as rs:
            out = mcp_server.do_record(conn, CFG, user_id=2, items={"鼻づまり": "つらい"}, place=place)
        return out, rp, rs

    def test_place_goes_to_record_and_weather(self):
        out, rp, rs = self.run_record(MACHIDA, (35.546, 139.438), place="町田市")
        self.assertEqual(rp.call_args.args[1:], (2, CFG, "町田市"))
        kw = rs.call_args.kwargs
        self.assertEqual((kw["area_id"], kw["latitude"], kw["longitude"]), (9, 35.546, 139.438))
        self.assertEqual(out["place"], "東京都町田市")

    def test_no_home(self):
        out, _, rs = self.run_record(None, None)
        kw = rs.call_args.kwargs
        self.assertEqual((kw["area_id"], kw["latitude"], kw["longitude"]), (None, None, None))
        self.assertIsNone(out["place"])


class RecordToolPlaceErrorTest(unittest.TestCase):
    def call(self, error):
        with mock.patch.object(mcp_server, "_connect", return_value=mock.MagicMock()), \
             mock.patch.object(mcp_server, "_user_id", return_value=2), \
             mock.patch.object(mcp_server, "_cfg", return_value=CFG), \
             mock.patch.object(mcp_server, "do_record", side_effect=error):
            with self.assertRaises(ToolError) as cm:
                mcp_server.record_symptom_tool({"鼻づまり": "つらい"}, place="府中市")
        return str(cm.exception)

    def test_candidates_in_message(self):
        msg = self.call(mcp_server.areas.AreaError("1つに決まりません", ["東京都府中市", "広島県府中市"]))
        self.assertIn("候補：東京都府中市、広島県府中市", msg)

    def test_lookup_failure_does_not_leak(self):
        msg = self.call(OSError("http://x?q=secret"))
        self.assertNotIn("secret", msg)
        self.assertIn("place を省いて", msg)

    def test_broken_response_does_not_leak(self):
        msg = self.call(mcp_server.json.JSONDecodeError("Expecting value", "secret", 0))
        self.assertNotIn("Expecting", msg)
        self.assertIn("place を省いて", msg)


class LambdaPlaceTest(unittest.TestCase):
    def call(self, **rp):
        from allergy_log import lambda_handler
        conn = mock.MagicMock()
        with mock.patch.object(lambda_handler, "get_config", return_value=CFG), \
             mock.patch.object(lambda_handler, "_connection", return_value=conn), \
             mock.patch.object(lambda_handler.repository, "resolve_user_id", return_value=2), \
             mock.patch.object(lambda_handler, "record_place", **rp), \
             mock.patch.object(lambda_handler, "record_symptom", return_value={"symptom_log_id": 3}) as rs:
            out = lambda_handler.handler({"items": {"鼻づまり": "つらい"}, "place": "町田市"}, None)
        return out, conn, rs

    def test_place_in_result(self):
        out, _, rs = self.call(return_value=(MACHIDA, (35.546, 139.438)))
        self.assertEqual((out["statusCode"], out["place"]), (200, "東京都町田市"))
        self.assertEqual(rs.call_args.kwargs["area_id"], 9)

    def test_ambiguous_is_400_with_candidates(self):
        out, conn, rs = self.call(side_effect=record.areas.AreaError("1つに決まりません", ["東京都府中市"]))
        self.assertEqual((out["statusCode"], out["candidates"]), (400, ["東京都府中市"]))
        conn.rollback.assert_called_once()
        rs.assert_not_called()

    def test_lookup_failure_is_502(self):
        out, conn, rs = self.call(side_effect=OSError("http://x?q=secret"))
        self.assertEqual(out["statusCode"], 502)
        self.assertNotIn("secret", out["error"])
        conn.rollback.assert_called_once()
        rs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
