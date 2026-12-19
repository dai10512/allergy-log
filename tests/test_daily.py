import io
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from allergy_log import daily


class DailyRefetchTest(unittest.TestCase):
    def run_main(self, refetch_side_effect):
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["daily"]), \
             mock.patch("allergy_log.daily.get_config"), \
             mock.patch("allergy_log.repository.connect", return_value=conn), \
             mock.patch("allergy_log.repository.areas_in_use", return_value=[]), \
             mock.patch("allergy_log.daily.refetch_missing", side_effect=refetch_side_effect) as rf, \
             redirect_stdout(out):
            daily.main()  # SystemExit にならない
        return conn, out.getvalue(), rf

    def test_refetch_failure_keeps_exit_code(self):
        conn, out, _ = self.run_main(RuntimeError("boom"))
        conn.rollback.assert_called_once()
        self.assertIn("取り直しに失敗しました（RuntimeError）", out)

    def test_refetch_days_at_least_three(self):
        _, out, rf = self.run_main(lambda *a, **k: {"found": 0, "saved": 0, "failed": 0, "skipped": 0, "already": 0})
        self.assertEqual(rf.call_args.kwargs["days"], 3)
        self.assertIn("天気のない記録: 0 件", out)


class DailyPollenTest(unittest.TestCase):
    def test_pollen_is_collected_even_when_weather_fails(self):
        # 花粉は過去の分を取り戻せないので、天気が失敗した地域でもその日の分を取る
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        area = mock.MagicMock(id=7)
        area.name = "沖縄県浦添市"
        area.location.return_value = (26.2, 127.7)
        cfg = mock.MagicMock(pollen_api_key="k")
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["daily"]), \
             mock.patch("allergy_log.daily.get_config", return_value=cfg), \
             mock.patch("allergy_log.repository.connect", return_value=conn), \
             mock.patch("allergy_log.repository.areas_in_use", return_value=[area]), \
             mock.patch("allergy_log.daily.collect_daily_weather", side_effect=OSError("down")), \
             mock.patch("allergy_log.daily.collect_daily_pollen", return_value=3) as cp, \
             mock.patch("allergy_log.daily.purge_old_pollen", return_value=0), \
             mock.patch("allergy_log.daily.refetch_missing", return_value={}), \
             mock.patch("allergy_log.daily.summary_text", return_value=""), \
             redirect_stdout(out), self.assertRaises(SystemExit):
            daily.main()  # 天気の失敗で終了コードは 1
        cp.assert_called_once_with(conn, 7, 26.2, 127.7, "k")
        self.assertIn("daily_pollen: 3 件を保存", out.getvalue())

    def test_purge_keeps_365_days(self):
        from datetime import date
        conn = mock.MagicMock()
        with mock.patch("allergy_log.repository.delete_old_pollen", return_value=2) as d:
            self.assertEqual(daily.purge_old_pollen(conn, today=date(2026, 12, 19)), 2)
        self.assertEqual(d.call_args.args[1], date(2025, 12, 20))  # これより前を消す＝今日を含めて365日残る
        conn.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
