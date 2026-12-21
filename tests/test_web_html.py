"""web.html の CSP の決まり（script・style は1つ、style 属性・イベント属性・外部読み込みなし）を確かめる。"""
import re
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "src" / "allergy_log" / "web.html").read_text(encoding="utf-8")


class WebHtmlCspTest(unittest.TestCase):
    def test_one_script_and_one_style(self):
        self.assertEqual(len(re.findall(r"<script\b", HTML)), 1)
        self.assertEqual(len(re.findall(r"<style\b", HTML)), 1)

    def test_no_external_script_or_css(self):
        self.assertIsNone(re.search(r"<script[^>]+\bsrc=", HTML))
        self.assertIsNone(re.search(r"<link[^>]+rel=[\"']stylesheet", HTML))
        self.assertIsNone(re.search(r"https?://", re.sub(r"http://www\.w3\.org/2000/svg", "", HTML)))

    def test_no_style_attribute_in_markup(self):
        body = re.sub(r"<script>.*?</script>", "", HTML, flags=re.S)
        body = re.sub(r"<style>.*?</style>", "", body, flags=re.S)
        self.assertIsNone(re.search(r"<[^>]+\sstyle\s*=", body))

    def test_no_inline_event_attributes(self):
        body = re.sub(r"<script>.*?</script>", "", HTML, flags=re.S)
        self.assertIsNone(re.search(r"<[^>]+\son[a-z]+\s*=", body))


if __name__ == "__main__":
    unittest.main()
