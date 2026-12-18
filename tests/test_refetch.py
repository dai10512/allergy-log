"""天気の取り直し（refetch.refetch_missing）。DB と通信は偽物に替える。"""
import unittest
from datetime import datetime
from unittest import mock

from allergy_log import refetch
from allergy_log.config import TZ, Config
from allergy_log.repository import Area

CFG = Config(database_url="postgresql://x/y", latitude=10.0, longitude=20.0)
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=TZ)
AT = datetime(2026, 12, 17, 8, 30, tzinfo=TZ)
MACHIDA = Area(9, "東京都町田市", 35.546, 139.438)
DEFAULT = Area(1, "既定の地点（.env）", None, None)
SNAP = {"temperature": 8.1, "weather_code": 1}


class RefetchTest(unittest.TestCase):
    def run_refetch(self, logs, fetch=None, cfg=CFG, **kw):
        conn = mock.MagicMock()
        fetch = fetch or mock.Mock(return_value=SNAP)
        lines = []
        with mock.patch("allergy_log.repository.logs_without_weather", return_value=logs) as lw, \
             mock.patch("allergy_log.repository.insert_weather_snapshot") as ins:
            c = refetch.refetch_missing(conn, cfg, fetch=fetch, now=NOW, log=lines.append, **kw)
        return c, conn, fetch, ins, lw, lines

    def test_saves_with_place_and_time(self):
        c, conn, fetch, ins, _, _ = self.run_refetch([(3, AT, MACHIDA)])
        fetch.assert_called_once_with(35.546, 139.438, AT)
        ins.assert_called_once_with(conn, 3, SNAP)
        conn.commit.assert_called_once()
        self.assertEqual(c, {"found": 1, "saved": 1, "failed": 0, "skipped": 0, "already": 0})

    def test_default_area_uses_env(self):
        _, _, fetch, _, _, _ = self.run_refetch([(4, AT, DEFAULT)])
        fetch.assert_called_once_with(10.0, 20.0, AT)

    def test_default_area_without_env_is_skipped(self):
        c, _, fetch, _, _, _ = self.run_refetch([(4, AT, DEFAULT)], cfg=Config(database_url="x"))
        fetch.assert_not_called()
        self.assertEqual(c["skipped"], 1)

    def test_one_failure_does_not_stop_others(self):
        fetch = mock.Mock(side_effect=[OSError("http://x?latitude=35.5"), SNAP])
        c, conn, _, ins, _, lines = self.run_refetch([(3, AT, MACHIDA), (5, AT, MACHIDA)], fetch=fetch)
        self.assertEqual((c["saved"], c["failed"]), (1, 1))
        conn.rollback.assert_called_once()
        ins.assert_called_once_with(conn, 5, SNAP)
        self.assertNotIn("35.5", "".join(lines))  # 座標は出さない

    def test_empty_values_are_not_saved(self):
        c, _, _, ins, _, _ = self.run_refetch([(3, AT, MACHIDA)],
                                             fetch=mock.Mock(return_value={"temperature": None, "weather_code": None}))
        ins.assert_not_called()
        self.assertEqual(c["failed"], 1)

    def test_already_inserted_by_other(self):
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.logs_without_weather", return_value=[(3, AT, MACHIDA)]), \
             mock.patch("allergy_log.repository.insert_weather_snapshot", return_value=None):
            c = refetch.refetch_missing(conn, CFG, fetch=mock.Mock(return_value=SNAP), now=NOW)
        self.assertEqual((c["saved"], c["already"], c["failed"]), (0, 1, 0))

    def test_dry_run_fetches_nothing(self):
        c, _, fetch, ins, _, _ = self.run_refetch([(3, AT, MACHIDA)], dry_run=True)
        fetch.assert_not_called()
        ins.assert_not_called()
        self.assertEqual((c["found"], c["saved"]), (1, 0))

    def test_days_are_capped(self):
        _, _, _, _, lw, _ = self.run_refetch([], days=500)
        self.assertEqual((NOW - lw.call_args.args[1]).days, refetch.MAX_DAYS)



class SummaryTextTest(unittest.TestCase):
    def test_counts_add_up(self):
        c = {"found": 3, "saved": 1, "failed": 1, "skipped": 0, "already": 1}
        self.assertEqual(refetch.summary_text(c),
                         "天気のない記録: 3 件 → 保存 1・失敗 1・座標なし 0・先に入っていた 1")

    def test_no_already(self):
        c = {"found": 1, "saved": 1, "failed": 0, "skipped": 0, "already": 0}
        self.assertNotIn("先に入っていた", refetch.summary_text(c))

    def test_dry_run(self):
        c = {"found": 2, "saved": 0, "failed": 0, "skipped": 1, "already": 0}
        self.assertIn("--dry-run", refetch.summary_text(c, dry_run=True))


if __name__ == "__main__":
    unittest.main()
