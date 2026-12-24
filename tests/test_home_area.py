"""住まいの登録（MCP の set_home_area）と、毎日の天気の地域ごとのループ。DB と通信は偽物に替える。"""
import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

from allergy_log import daily, mcp_server
from allergy_log.config import Config
from allergy_log.repository import Area
from mcp.server.mcpserver.exceptions import ToolError

CFG = Config(database_url="postgresql://x/y")
KOHOKU = Area(5, "神奈川県横浜市港北区", 35.519, 139.633)


class FakeConn:
    def __init__(self):
        self.commits = self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class DoSetHomeAreaTest(unittest.TestCase):
    def setUp(self):
        self.conn = FakeConn()
        for name, value in (("upsert_area", KOHOKU), ("set_user_area", None)):
            p = mock.patch(f"allergy_log.repository.{name}", return_value=value)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def run_set(self, has_history, collect):
        with mock.patch("allergy_log.repository.has_weather_days", return_value=has_history):
            return mcp_server.do_set_home_area(self.conn, CFG, user_id=2, name="港北区",
                                               coordinates=lambda m: (35.519, 139.633), collect=collect)

    def test_fetches_history_once(self):
        collect = mock.Mock(return_value=92)
        self.assertEqual(self.run_set(False, collect), {"home_area": KOHOKU.name, "weather_days_saved": 92})
        self.upsert_area.assert_called_once_with(self.conn, code="14109", name=KOHOKU.name,
                                                 latitude=35.519, longitude=139.633)
        self.set_user_area.assert_called_once_with(self.conn, 2, 5)
        self.assertEqual(collect.call_args.args[1:], (5, 35.519, 139.633))
        self.assertEqual(collect.call_args.kwargs["past_days"], 92)

        collect.reset_mock()
        self.assertEqual(self.run_set(True, collect), {"home_area": KOHOKU.name})
        collect.assert_not_called()

    def test_town(self):
        self.upsert_area.return_value = Area(12, "沖縄県名護市屋部", 26.609, 127.95)
        with mock.patch("allergy_log.repository.has_weather_days", return_value=True):
            out = mcp_server.do_set_home_area(self.conn, CFG, user_id=2, name="名護市字屋部",
                                              coordinates=lambda p: (26.609, 127.95), collect=mock.Mock())
        self.assertEqual(out, {"home_area": "沖縄県名護市屋部"})
        self.upsert_area.assert_called_once_with(self.conn, code="47209:屋部", name="沖縄県名護市屋部",
                                                 latitude=26.609, longitude=127.95)
        self.set_user_area.assert_called_once_with(self.conn, 2, 12)

    def test_weather_failure_keeps_registration(self):
        out = self.run_set(False, mock.Mock(side_effect=OSError("http://x?latitude=35.5")))
        self.assertEqual(out, {"home_area": KOHOKU.name, "weather_error": "OSError"})  # 座標入りの文は返さない
        self.assertEqual((self.conn.commits, self.conn.rollbacks), (1, 1))

    def test_ambiguous_does_not_write(self):
        with self.assertRaises(mcp_server.areas.AreaError):
            mcp_server.do_set_home_area(self.conn, CFG, user_id=2, name="府中市",
                                        coordinates=lambda m: (0, 0), collect=mock.Mock())
        self.upsert_area.assert_not_called()


class SetHomeAreaToolTest(unittest.TestCase):
    def call(self, error):
        conn = mock.MagicMock()
        with mock.patch.object(mcp_server, "_connect", return_value=conn), \
             mock.patch.object(mcp_server, "_user_id", return_value=2), \
             mock.patch.object(mcp_server, "_cfg", return_value=CFG), \
             mock.patch.object(mcp_server, "do_set_home_area", side_effect=error):
            with self.assertRaises(ToolError) as cm:
                mcp_server.set_home_area("府中市")
        return str(cm.exception)

    def test_candidates_in_message(self):
        msg = self.call(mcp_server.areas.AreaError("1つに決まりません", ["東京都府中市", "広島県府中市"]))
        self.assertIn("候補：東京都府中市、広島県府中市", msg)

    def test_lookup_failure(self):
        for e in (OSError("x"), LookupError("x")):
            self.assertIn("位置を取れませんでした", self.call(e))


class DailyMainTest(unittest.TestCase):
    def run_main(self, areas, cfg, collect):
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        out = io.StringIO()
        with mock.patch("sys.argv", ["daily"]), mock.patch.object(daily, "get_config", return_value=cfg), \
             mock.patch("allergy_log.repository.connect", return_value=conn), \
             mock.patch("allergy_log.repository.areas_in_use", return_value=areas), \
             mock.patch.object(daily, "collect_daily_weather", collect), redirect_stdout(out):
            daily.main()
        return out.getvalue()

    def test_skips_default_without_env_and_continues_after_failure(self):
        default = Area(1, "既定の地点（.env）", None, None)
        other = Area(6, "東京都町田市", 35.546, 139.439)
        collect = mock.Mock(side_effect=[OSError("x"), 3])
        with self.assertRaises(SystemExit) as cm:
            self.run_main([default, KOHOKU, other], CFG, collect)
        self.assertIn("1 地域で失敗", str(cm.exception))
        self.assertEqual([c.args[1:] for c in collect.call_args_list], [(5, 35.519, 139.633), (6, 35.546, 139.439)])

    def test_default_area_uses_env(self):
        collect = mock.Mock(return_value=3)
        out = self.run_main([Area(1, "既定の地点（.env）", None, None)],
                            Config(database_url="x", latitude=1.0, longitude=2.0), collect)
        self.assertEqual(collect.call_args.args[1:], (1, 1.0, 2.0))
        self.assertIn("3 日分", out)


if __name__ == "__main__":
    unittest.main()
