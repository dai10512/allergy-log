"""DB のパスワードが替わったときの繋ぎ直し（repository.connect）のテスト。DB と Secrets Manager は偽物に替える。

使い方:
    PYTHONPATH=src:. .venv/bin/python -m unittest tests.test_db_reconnect
"""
from __future__ import annotations

import unittest
from unittest import mock

import psycopg

from allergy_log import repository

ARN = "arn:aws:secretsmanager:ap-northeast-1:000000000000:secret:test"
URL = "postgresql://app:old@db.example/test"
NEW = {"user": "app", "password": "new"}
DENIED = psycopg.OperationalError('FATAL:  password authentication failed for user "app"')


class ReconnectTest(unittest.TestCase):
    def setUp(self):
        repository._fresh_login.clear()
        self.addCleanup(repository._fresh_login.clear)

    def connect(self, results, *, arn=ARN, fetch=None):
        env = {repository.SECRET_ARN_ENV: arn} if arn else {}
        fetch = fetch or mock.Mock(return_value=dict(NEW))
        with mock.patch.dict("os.environ", env, clear=True), \
             mock.patch("allergy_log.repository._fetch_login", fetch), \
             mock.patch("allergy_log.repository.psycopg.connect", side_effect=results) as pg:
            try:
                out = repository.connect(URL, connect_timeout=5)
            except psycopg.OperationalError as e:
                out = e
        return out, pg, fetch

    def test_retries_once_with_the_new_password_and_keeps_it(self):
        out, pg, fetch = self.connect([DENIED, "conn"])
        self.assertEqual(out, "conn")
        fetch.assert_called_once_with(ARN)
        self.assertEqual(pg.call_args.kwargs["password"], "new")
        self.assertEqual(pg.call_args.kwargs["connect_timeout"], 5)
        self.assertIn("Asia/Tokyo", pg.call_args.kwargs["options"])
        out, pg, fetch = self.connect(["conn2"])  # 次からは、はじめから新しいものを使う
        self.assertEqual(out, "conn2")
        self.assertEqual(pg.call_args.kwargs["password"], "new")
        fetch.assert_not_called()

    def test_gives_up_after_one_retry(self):
        with self.assertLogs("allergy_log.repository", "WARNING") as logs:
            out, pg, _ = self.connect([DENIED, DENIED])
        self.assertIsInstance(out, psycopg.OperationalError)
        self.assertEqual(pg.call_count, 2)
        self.assertEqual(repository._fresh_login, {})
        self.assertIn("DB に繋がりませんでした", logs.output[-1])

    def test_other_failures_and_local_do_not_fetch(self):
        for error, arn in ((psycopg.OperationalError("timeout"), ARN), (DENIED, None)):
            with self.subTest(error=str(error)), self.assertLogs("allergy_log.repository", "WARNING"):
                out, pg, fetch = self.connect([error], arn=arn)
                self.assertIs(out, error)
                self.assertEqual(pg.call_count, 1)
                fetch.assert_not_called()

    def test_fetch_failure_returns_the_original_error_without_details(self):
        with self.assertLogs("allergy_log.repository", "WARNING") as logs:
            out, _, _ = self.connect([DENIED], fetch=mock.Mock(side_effect=RuntimeError("himitsu")))
        self.assertIs(out, DENIED)
        self.assertNotIn("himitsu", "".join(logs.output))


if __name__ == "__main__":
    unittest.main()
