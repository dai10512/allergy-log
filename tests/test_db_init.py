"""db_init の、DB に繋がない部分のテスト。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from allergy_log import config
from allergy_log.db_init import INIT_DIR, apply_one, check_sub, init_files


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
        self.assertIn("CREATE TABLE consents", cur.execute.call_args.args[0])
        conn.commit.assert_called_once()

    def test_unknown_or_empty_db_stops(self):
        conn, cur = self.conn()
        with self.assertRaises(SystemExit):
            apply_one(conn, "../secret.sql", init_files())
        conn, cur = self.conn(has_users=False)
        with self.assertRaises(SystemExit):
            apply_one(conn, "009_signup_consent.sql", init_files())
        conn.commit.assert_not_called()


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
