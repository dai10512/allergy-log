"""値を渡して流す SQL に、生のパーセント記号がないこと（Issue #46）。

psycopg は値を渡すと、SQL の中の % を置き換えの印として読む（コメントの中でも）。% 360 のような剰余は
ProgrammingError になるので、mod() で書く。モジュールの *_SQL（文字列）をすべて見る。
"""
from __future__ import annotations

import importlib
import pkgutil
import re
import unittest

import allergy_log

PLACEHOLDER = re.compile(r"%\([A-Za-z_][A-Za-z0-9_]*\)s|%s|%%")


class SqlPercentTest(unittest.TestCase):
    def test_no_raw_percent(self):
        checked = 0
        for m in pkgutil.iter_modules(allergy_log.__path__):
            mod = importlib.import_module(f"allergy_log.{m.name}")
            for name, value in vars(mod).items():
                if name.endswith("_SQL") and isinstance(value, str):
                    checked += 1
                    with self.subTest(f"{m.name}.{name}"):
                        self.assertNotIn("%", PLACEHOLDER.sub("", value))
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
