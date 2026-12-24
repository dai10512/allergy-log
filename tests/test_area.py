"""住まい・記録の場所を決める処理のテスト。通信しない（住所検索の応答は手で作る）。"""
import unittest

from allergy_log import area
from allergy_log.config import parse_location
from allergy_log.repository import Area


def names(query):
    return [m.full_name for m in area.match(query)]


class MatchTest(unittest.TestCase):
    def test_ward_by_any_form(self):
        for q in ("港北区", "横浜市港北区", "神奈川県横浜市港北区", " 横浜市 港北区 "):
            self.assertEqual(names(q), ["神奈川県横浜市港北区"], q)

    def test_same_name_in_two_prefectures(self):
        self.assertEqual(names("府中市"), ["東京都府中市", "広島県府中市"])
        self.assertEqual(names("東京都府中市"), ["東京都府中市"])

    def test_ward_name_shared_by_cities(self):
        self.assertEqual(names("港区"), ["東京都港区", "愛知県名古屋市港区", "大阪府大阪市港区"])

    def test_designated_city_returns_wards(self):
        wards = names("横浜市")
        self.assertEqual(len(wards), 18)
        self.assertTrue(all(w.startswith("神奈川県横浜市") and w.endswith("区") for w in wards))
        self.assertEqual(names("神奈川県横浜市"), wards)

    def test_designated_city_itself_is_not_a_candidate(self):
        self.assertNotIn("神奈川県横浜市", [m.full_name for m in area.municipalities()])
        self.assertNotIn("北海道札幌市", [m.full_name for m in area.municipalities()])

    def test_town_and_tokyo_ward(self):
        self.assertEqual(names("町田市"), ["東京都町田市"])
        self.assertEqual(names("千代田区"), ["東京都千代田区"])

    def test_no_match_for_town_level_or_empty(self):
        self.assertEqual(names("千代田区神田神保町"), [])
        self.assertEqual(names(""), [])

    def test_codes_are_five_digits(self):
        self.assertTrue(all(len(m.code) == 5 and m.code.isdigit() for m in area.municipalities()))


class ResolveTest(unittest.TestCase):
    def test_one(self):
        p = area.resolve("港北区")
        self.assertEqual((p.code, p.town, p.full_name), ("14109", "", "神奈川県横浜市港北区"))

    def test_town(self):
        for q in ("名護市屋部", "沖縄県名護市屋部", "名護市 字屋部", "名護市大字屋部"):
            p = area.resolve(q)
            self.assertEqual((p.code, p.full_name), ("47209:屋部", "沖縄県名護市屋部"), q)

    def test_town_cuts_at_the_longest_municipality(self):
        self.assertEqual(area.resolve("横浜市港北区日吉").full_name, "神奈川県横浜市港北区日吉")
        self.assertEqual(area.resolve("町田市原町田").full_name, "東京都町田市原町田")
        self.assertEqual(area.resolve("四日市市諏訪町").full_name, "三重県四日市市諏訪町")

    def test_chome_becomes_kanji(self):
        for q, town in (("港北区日吉1丁目", "日吉一丁目"), ("港北区日吉１丁目", "日吉一丁目"),
                        ("札幌市中央区北一条西10丁目", "北一条西十丁目"), ("札幌市中央区北一条西28丁目", "北一条西二十八丁目")):
            if q.startswith("港北区"):
                q = "横浜市" + q
            self.assertEqual(area.resolve(q).town, town, q)

    def test_house_number_is_refused(self):
        for q in ("名護市屋部30", "名護市屋部３０番地", "名護市屋部三十番地", "横浜市港北区日吉1丁目2-3", "横浜市港北区日吉1-2-3"):
            with self.assertRaises(area.AreaError, msg=q) as cm:
                area.resolve(q)
            self.assertIn("番地は入れない", str(cm.exception))
            self.assertNotIn("30", str(cm.exception))

    def test_ambiguous_municipality_keeps_town_in_candidates(self):
        with self.assertRaises(area.AreaError) as cm:
            area.resolve("府中市宮町")
        self.assertEqual(cm.exception.candidates, ["東京都府中市宮町", "広島県府中市宮町"])
        self.assertEqual(area.resolve("東京都府中市宮町").code, "13206:宮町")

    def test_town_without_municipality(self):
        with self.assertRaises(area.AreaError) as cm:
            area.resolve("屋部")
        self.assertIn("市区町村から始まる", str(cm.exception))

    def test_ambiguous_has_candidates(self):
        with self.assertRaises(area.AreaError) as cm:
            area.resolve("府中市")
        self.assertEqual(cm.exception.candidates, ["東京都府中市", "広島県府中市"])

    def test_not_found(self):
        with self.assertRaises(area.AreaError) as cm:
            area.resolve("どこにもない市")
        self.assertEqual(cm.exception.candidates, [])

    def test_too_long(self):
        with self.assertRaises(area.AreaError):
            area.resolve("あ" * (area.MAX_QUERY + 1))


def feature(title, lon, lat):
    return {"geometry": {"coordinates": [lon, lat], "type": "Point"}, "type": "Feature",
            "properties": {"addressCode": "", "title": title}}


class PickCoordinatesTest(unittest.TestCase):
    def test_skips_town_rows(self):
        m = area.resolve("港北区")
        results = [feature("神奈川県横浜市港北区綱島西二丁目", 139.64, 35.54),
                   feature("神奈川県横浜市港北区", 139.63312, 35.51911)]
        self.assertEqual(area.pick_coordinates(m, results), (35.519, 139.633))

    def test_county_between(self):
        m = area.resolve("奥多摩町")
        self.assertEqual(area.pick_coordinates(m, [feature("東京都西多摩郡奥多摩町", 139.0963, 35.8101)]),
                         (35.81, 139.096))

    def test_town_row(self):
        p = area.resolve("名護市屋部")
        self.assertEqual(area.pick_coordinates(p, [feature("沖縄県名護市屋部", 127.950233, 26.609001)]), (26.609, 127.95))
        p = area.resolve("奥多摩町氷川")
        self.assertEqual(area.pick_coordinates(p, [feature("東京都西多摩郡奥多摩町氷川", 139.093445, 35.823605)]),
                         (35.824, 139.093))

    def test_unknown_town_is_not_replaced(self):
        """住所検索は、見つからない地名を市区町村や手前の町に読み替えて返す。それでは記録せず、候補にする。"""
        for q, title in (("名護市藪", "沖縄県名護市"), ("名護市屋部公民館", "沖縄県名護市屋部")):
            with self.assertRaises(area.AreaError) as cm:
                area.pick_coordinates(area.resolve(q), [feature(title, 127.95, 26.6)])
            self.assertEqual(cm.exception.candidates, [title])

    def test_town_with_only_chome_rows(self):
        rows = [feature(f"北海道札幌市中央区北一条西{n}丁目", 141.35, 43.06) for n in ("一", "二")]
        with self.assertRaises(area.AreaError) as cm:
            area.pick_coordinates(area.resolve("札幌市中央区北一条西"), rows)
        self.assertEqual(cm.exception.candidates, [r["properties"]["title"] for r in rows])

    def test_none_found(self):
        m = area.resolve("町田市")
        for results in ([], [feature("東京都町田市原町田", 139.44, 35.54)], {"error": "x"},
                        [feature("東京都町田市", 0, 0)], [{"broken": True}]):
            with self.assertRaises(LookupError):
                area.pick_coordinates(m, results)


class KanjiNumberTest(unittest.TestCase):
    def test_1_to_99(self):
        self.assertEqual([area.kanji_number(n) for n in (1, 9, 10, 11, 20, 42, 99)],
                         ["一", "九", "十", "十一", "二十", "四十二", "九十九"])


class LocationTest(unittest.TestCase):
    def test_parse_location(self):
        self.assertEqual(parse_location(None, None), (None, None))
        self.assertEqual(parse_location(" ", ""), (None, None))
        self.assertEqual(parse_location("35.5", "139.6"), (35.5, 139.6))
        for lat, lon in (("35.5", ""), ("", "139.6"), ("a", "1")):
            with self.assertRaises(SystemExit):
                parse_location(lat, lon)

    def test_area_location(self):
        self.assertEqual(Area(2, "x", 35.5, 139.6).location(1.0, 2.0), (35.5, 139.6))
        self.assertEqual(Area(1, "既定", None, None).location(1.0, 2.0), (1.0, 2.0))
        self.assertIsNone(Area(1, "既定", None, None).location(None, None))


if __name__ == "__main__":
    unittest.main()
