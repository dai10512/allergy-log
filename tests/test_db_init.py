"""db_init の、DB に繋がない部分のテスト。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from allergy_log import config
from allergy_log.db_init import (INIT_DIR, MARKERS, OUT_OF_ORDER_OK, apply_one, check_sub, init_files, judge,
                                  needs_migrate, plan_from_records)


class InitFilesTest(unittest.TestCase):
    def test_in_order(self):
        names = [f.name for f in init_files()]
        self.assertEqual(names, sorted(names))
        self.assertEqual(names[0][:4], "001_")
        self.assertIn("006_users_cognito.sql", names)

    def test_empty_dir_stops(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(SystemExit):
            init_files(Path(d))

    def test_init_dir(self):
        self.assertTrue(INIT_DIR.is_dir())


class ApplyOneTest(unittest.TestCase):
    def conn(self, has_users=True):
        conn = mock.MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (has_users,)
        return conn, cur

    def test_applies_one_file(self):
        conn, cur = self.conn()
        apply_one(conn, "009_signup_consent.sql", init_files())
        sqls = [c.args[0] for c in cur.execute.call_args_list]
        self.assertTrue(any("CREATE TABLE consents" in q for q in sqls))
        self.assertIn(("009_signup_consent.sql",), [c.args[1] for c in cur.execute.call_args_list if len(c.args) > 1])
        conn.commit.assert_called_once()

    def test_unknown_or_empty_db_stops(self):
        conn, cur = self.conn()
        with self.assertRaises(SystemExit):
            apply_one(conn, "../secret.sql", init_files())
        conn, cur = self.conn(has_users=False)
        with self.assertRaises(SystemExit):
            apply_one(conn, "009_signup_consent.sql", init_files())
        conn.commit.assert_not_called()


NAMES = [f.name for f in init_files()]


class JudgeTest(unittest.TestCase):
    """記録の表がない DB の判定（印の状態 → 流すもの・問題）。"""

    def states(self, applied, partial=()):
        return {n: "applied" if n in applied else "partial" if n in partial else "missing" for n in NAMES}

    def test_every_file_has_markers(self):  # db/init に足したら、MARKERS にも印を足す
        self.assertEqual(sorted(MARKERS), NAMES)

    def test_empty_db_runs_all(self):
        p = judge(NAMES, self.states(set()))
        self.assertEqual((p.applied, p.pending, p.problems), ([], NAMES, []))

    def test_prefix(self):
        for k in range(1, len(NAMES) + 1):
            with self.subTest(k=k):
                p = judge(NAMES, self.states(set(NAMES[:k])))
                self.assertEqual((p.applied, p.pending, p.problems), (NAMES[:k], NAMES[k:], []))

    def test_011_may_be_missing_before_012(self):
        applied = set(NAMES) - {"011_symptom_level_enum.sql"}
        p = judge(NAMES, self.states(applied))
        self.assertEqual((p.pending, p.problems), (["011_symptom_level_enum.sql"], []))

    def test_other_gap_stops(self):
        p = judge(NAMES, self.states(set(NAMES) - {"009_signup_consent.sql"}))
        self.assertTrue(p.problems)
        self.assertIn("009_signup_consent.sql", p.problems[0])

    def test_partial(self):
        p = judge(NAMES, self.states(set(NAMES[:11]), partial={"012_dust.sql"}))  # 前の 011 で dust だけ消えた
        self.assertEqual((p.pending, p.problems), (NAMES[11:], []))
        p = judge(NAMES, self.states(set(NAMES[:4]), partial={"005_users.sql"}))
        self.assertTrue(p.problems)

    def test_unknown_file_stops_unless_empty(self):
        names = NAMES + ["099_future.sql"]
        states = {**self.states(set(NAMES)), "099_future.sql": None}
        self.assertTrue(judge(names, states).problems)
        self.assertEqual(judge(names, {n: None for n in names}).pending, names)

    def test_records(self):
        p = plan_from_records(NAMES, set(NAMES) - {"011_symptom_level_enum.sql"})
        self.assertEqual((p.pending, p.problems), (["011_symptom_level_enum.sql"], []))
        self.assertTrue(plan_from_records(NAMES, {NAMES[0], NAMES[2]}).problems)
        self.assertEqual(OUT_OF_ORDER_OK, {"011_symptom_level_enum.sql"})

    def test_needs_migrate(self):
        self.assertFalse(needs_migrate(plan_from_records(NAMES, set(NAMES))))
        self.assertTrue(needs_migrate(plan_from_records(NAMES, set(NAMES[:-1]))))
        self.assertTrue(needs_migrate(judge(NAMES, self.states(set(NAMES)))))  # 記録の表を作るため


class CheckSubTest(unittest.TestCase):
    def test_sub(self):
        self.assertEqual(check_sub(" 0A1B2C3D-0000-4000-8000-000000000000 "), "0a1b2c3d-0000-4000-8000-000000000000")
        for bad in ("", "owner", "0a1b2c3d-0000-4000-8000-00000000000", "x' OR '1'='1"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                check_sub(bad)


class PasswordEscapeTest(unittest.TestCase):
    def test_symbols_are_escaped(self):
        env = {"POSTGRES_USER": "allergy", "POSTGRES_PASSWORD": "a@b/c:d#e%f?g", "POSTGRES_HOST": "db.example",
               "POSTGRES_PORT": "5432", "POSTGRES_DB": "allergy_log", "LOCATION_LAT": "0", "LOCATION_LON": "0"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(config, "load_dotenv"):
            url = config.get_config().database_url
        self.assertEqual(url, "postgresql://allergy:a%40b%2Fc%3Ad%23e%25f%3Fg@db.example:5432/allergy_log")


if __name__ == "__main__":
    unittest.main()
