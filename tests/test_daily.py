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


if __name__ == "__main__":
    unittest.main()
