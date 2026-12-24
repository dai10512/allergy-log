"""db_init --migrate を本物の Postgres で確かめる通しの試験（Issue #44）。

ALLERGY_LOG_PG_URL（使い捨ての Postgres。DB を作って消せる人）があるときだけ動く。.env は読まない。
その中に試験用の DB（al_mig_*）を作り、いろいろな途中の状態から --migrate して、最後の形が同じになることを見る。
試験用の DB は最後に消す。

    ALLERGY_LOG_PG_URL=postgresql://allergy:...@127.0.0.1:55432/allergy_log \\
      PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_db_migrate -v
"""
from __future__ import annotations

import contextlib
import io
import os
import unittest
import uuid
from unittest import mock

URL = os.environ.get("ALLERGY_LOG_PG_URL")

# 最後の形として比べるもの：public の表・ビューの列（名前・型・順）と、型 symptom_level の値
SHAPE_SQL = """
SELECT c.relname, c.relkind, a.attnum, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_attribute a ON a.attrelid = c.oid
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v') AND a.attnum > 0 AND NOT a.attisdropped
  AND c.relname <> 'schema_migrations'
ORDER BY 1, 3
"""
ENUM_SQL = "SELECT enum_range(NULL::symptom_level)::text"


@unittest.skipUnless(URL, "ALLERGY_LOG_PG_URL があるときだけ動かす")
class MigrateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from allergy_log import db_init

        cls.psycopg, cls.db_init = psycopg, db_init
        cls.files = db_init.init_files()
        cls.names = [f.name for f in cls.files]

    def new_db(self) -> str:
        """空の試験用 DB を作り、その URL を返す（試験の最後に消す）。"""
        name = f"al_mig_{uuid.uuid4().hex[:10]}"
        with self.psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{name}"')
        self.addCleanup(self._drop, name)
        return self.psycopg.conninfo.make_conninfo(URL, dbname=name)

    def _drop(self, name: str) -> None:
        with self.psycopg.connect(URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    def run_sql(self, url: str, texts: list[str]) -> None:
        """psql で手で流したのと同じ（記録は残さない）。"""
        with self.db_init.repository.connect(url) as conn:
            for text in texts:
                conn.execute(text)
                conn.commit()

    def text_of(self, name: str) -> str:
        return (self.db_init.INIT_DIR / name).read_text()

    def migrate(self, url: str) -> list[str]:
        with self.db_init.repository.connect(url) as conn, contextlib.redirect_stdout(io.StringIO()):
            return self.db_init.migrate(conn, self.files)

    def shape(self, url: str):
        with self.db_init.repository.connect(url) as conn:
            cols = conn.execute(SHAPE_SQL).fetchall()
            enum = conn.execute(ENUM_SQL).fetchone()[0]
            recorded = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY name").fetchall()]
        return cols, enum, recorded

    def reference(self):
        url = self.new_db()
        self.migrate(url)
        return self.shape(url)

    def check_final(self, url: str, ref) -> None:
        cols, enum, recorded = self.shape(url)
        self.assertEqual(recorded, self.names)
        self.assertEqual(enum, "{none,mild,severe}")
        self.assertEqual(cols, ref[0])
        view = [c[3] for c in cols if c[0] == "symptom_with_weather"]
        self.assertEqual(view[-1], "dust")
        level = [c[4] for c in cols if c[0] == "symptom_items" and c[3] == "level"]
        self.assertEqual(level, ["symptom_level"])
        self.assertEqual(self.migrate(url), [])  # 2回目は何もしない

    def test_from_empty(self):
        url = self.new_db()
        self.assertEqual(self.migrate(url), self.names)
        self.check_final(url, self.shape(url))

    def test_states(self):
        ref = self.reference()
        upto = lambda n: [self.text_of(x) for x in self.names if x <= n]  # noqa: E731
        cases = {
            "001〜010": (upto("010_daily_pollen.sql"), ["011_symptom_level_enum.sql", "012_dust.sql", "013_area_town.sql"]),
            "011 なしで 012 まで": (upto("010_daily_pollen.sql") + [self.text_of("012_dust.sql")],
                                ["011_symptom_level_enum.sql", "013_area_town.sql"]),
            "011 まで": (upto("011_symptom_level_enum.sql"), ["012_dust.sql", "013_area_town.sql"]),
            "012 まで": (upto("012_dust.sql"), ["013_area_town.sql"]),
            "全部（docker の初回起動と同じ）": (upto("999"), []),
            # 前の 011（dust を足し直さない）を 012 のあとに手で流した：ビューの dust だけが消えている
            "012 のあとに前の 011": (upto("010_daily_pollen.sql") + [self.text_of("012_dust.sql"),
                                   self.text_of("011_symptom_level_enum.sql").split("\nDO $$")[0]],
                                  ["012_dust.sql", "013_area_town.sql"]),
        }
        for label, (texts, expected) in cases.items():
            with self.subTest(label):
                url = self.new_db()
                self.run_sql(url, texts)
                self.assertEqual(self.migrate(url), expected)
                self.check_final(url, ref)

    def test_area_town_keeps_existing_places(self):
        """013：今ある市区町村の行・住まい・記録の場所はそのまま。地名の行は別に入り、番地の付いたコードは入らない。"""
        from allergy_log import repository as repo

        url = self.new_db()
        self.run_sql(url, [self.text_of(x) for x in self.names if x[:3] <= "012"])
        with repo.connect(url) as conn:
            city = repo.upsert_area(conn, code="47209", name="沖縄県名護市", latitude=26.592, longitude=127.978)
            user = conn.execute("SELECT min(id) FROM users").fetchone()[0]
            repo.set_user_area(conn, user, city.id)
            log_id = repo.insert_symptom(conn, user_id=user, symptoms=["鼻水"], severity=None, area_id=city.id)
            conn.commit()
        self.assertEqual(self.migrate(url), ["013_area_town.sql"])
        with repo.connect(url) as conn:
            self.assertEqual(repo.user_area(conn, user), city)
            self.assertEqual(repo.user_record(conn, user, log_id)["place"], "沖縄県名護市")
            town = repo.upsert_area(conn, code="47209:屋部", name="沖縄県名護市屋部", latitude=26.609, longitude=127.95)
            self.assertNotEqual(town.id, city.id)
            self.assertEqual(repo.area_by_code(conn, "47209"), city)
            self.assertEqual(repo.area_by_code(conn, "47209:屋部"), town)
            town_log = repo.insert_symptom(conn, user_id=user, symptoms=["鼻水"], severity=None, area_id=town.id)
            self.assertEqual(repo.user_record(conn, user, town_log)["place"], "沖縄県名護市屋部")
            conn.commit()
            with self.assertRaises(self.psycopg.errors.CheckViolation):
                repo.upsert_area(conn, code="47209:屋部30", name="x", latitude=26.6, longitude=127.9)

    def test_undecidable_stops(self):
        url = self.new_db()
        # 009 だけ抜けている（番号の飛び）。勝手に流さずに止まり、何も書かない
        self.run_sql(url, [self.text_of(x) for x in self.names if x[:3] <= "010" and not x.startswith("009")])
        with self.assertRaises(SystemExit) as e:
            self.migrate(url)
        self.assertIn("009_signup_consent.sql", str(e.exception.code))
        with self.db_init.repository.connect(url) as conn:
            self.assertFalse(self.db_init.has_records_table(conn))
            self.assertIsNone(conn.execute("SELECT to_regclass('consents')").fetchone()[0])

    def test_apply_records(self):
        url = self.new_db()
        self.run_sql(url, [self.text_of(x) for x in self.names if x[:3] <= "011"])
        with self.db_init.repository.connect(url) as conn, contextlib.redirect_stdout(io.StringIO()):
            self.db_init.apply_one(conn, "012_dust.sql", self.files)
            with self.assertRaises(SystemExit):  # 記録済みは流し直さない
                self.db_init.apply_one(conn, "012_dust.sql", self.files)
        self.assertEqual(self.shape(url)[2], [x for x in self.names if x[:3] <= "012"])
        self.assertEqual(self.migrate(url), ["013_area_town.sql"])

    def test_warn_pending(self):
        url = self.new_db()
        self.run_sql(url, [self.text_of(x) for x in self.names if x[:3] <= "011"])
        with self.assertLogs("allergy_log.db_init", "WARNING") as logs:
            self.assertEqual(self.db_init.warn_pending(url), ["012_dust.sql", "013_area_town.sql"])
        self.assertIn("012_dust.sql", logs.output[0])
        self.migrate(url)
        self.assertEqual(self.db_init.warn_pending(url), [])

    def test_check_exit_code(self):
        """--check は何も変えず、流すものがあれば CHECK_PENDING で終わる（scripts/deploy_ecs.py が読む）。"""
        url = self.new_db()
        self.assertEqual(self.check(url), self.db_init.CHECK_PENDING)
        with self.db_init.repository.connect(url) as conn:
            self.assertFalse(self.db_init.has_records_table(conn))
        self.migrate(url)
        self.assertEqual(self.check(url), 0)

    def check(self, url: str) -> int:
        cfg = mock.Mock(database_url=url)
        with mock.patch.object(self.db_init, "get_config", return_value=cfg), \
                mock.patch("sys.argv", ["db_init", "--check"]), contextlib.redirect_stdout(io.StringIO()):
            try:
                self.db_init.main()
            except SystemExit as e:
                return e.code
        return 0


if __name__ == "__main__":
    unittest.main()
