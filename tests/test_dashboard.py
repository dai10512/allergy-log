"""ローカルのダッシュボード（dashboard.page）の HTML と CSP。DB は使わない。"""
from __future__ import annotations

import unittest

from allergy_log import dashboard, signup


class PageTest(unittest.TestCase):
    def test_favicon_and_csp(self):
        body, csp = dashboard.page()
        text = body.decode()
        self.assertNotIn("{FAVICON}", text)  # 置き換え忘れがない
        self.assertIn(f'<link rel="icon" href="{signup.FAVICON}">', text)  # Web 版と同じロゴ
        self.assertIn("img-src 'self' data:", csp)  # data: の SVG を読める
        self.assertRegex(csp, r"script-src 'sha256-[A-Za-z0-9+/=]+';")


if __name__ == "__main__":
    unittest.main()
