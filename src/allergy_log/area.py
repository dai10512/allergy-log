"""住まい・記録の場所を決める。市区町村だけでも、その中の地名（町・字。例：名護市屋部）まででもよい。

天気は、場所の代表点（市区町村だけなら役所、地名まであればその地名の位置）で取る。
番地は預からない。天気（気象庁 MSM）の格子が約5km、PM2.5 が約45km なので、地名まで細かくしても天気の値はほぼ変わらない
（地名は、どこにいたかを記録に残すためのもの）。
政令市は区まで（「横浜市」だけでは決めず、区を聞き返す）。

1. 頭の市区町村を、国土地理院の市区町村の一覧（municipalities.txt）と照らして1つに決める（同じ名前が2つ以上なら候補を返す）
2. 座標を、国土地理院の住所検索で引く。渡した名前そのものの行だけを使う（市区町村だけなら役所の位置と同じ）。
   地名の一覧は持たない。住所検索にない地名は断り、近い行があれば候補として返す（黙って市区町村や隣の町にしない）
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from functools import cache
from pathlib import Path

DATA = Path(__file__).with_name("municipalities.txt")  # タブ区切り（.tsv・data/ は記録の書き出しよけで .gitignore に入っている）
SEARCH_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"
MAX_QUERY = 40
MAX_CANDIDATES = 30
KANJI_DIGITS = "〇一二三四五六七八九"
WARD_SEP = "　"  # 一覧では、政令市の区は「横浜市　港北区」と全角空白で区切ってある


class AreaError(ValueError):
    """場所が1つに決まらない。message と candidates を、そのまま利用者（Claude）に返す。"""

    def __init__(self, message: str, candidates: list[str] | None = None):
        super().__init__(message)
        self.candidates = candidates or []


@dataclass(frozen=True)
class Municipality:
    code: str        # 全国地方公共団体コード（5桁。検査数字なし）
    prefecture: str  # 例: 神奈川県
    city: str        # 例: 横浜市（政令市の区のとき）・町田市
    ward: str = ""   # 例: 港北区（政令市の区のときだけ）

    @property
    def name(self) -> str:
        return self.city + self.ward

    @property
    def full_name(self) -> str:
        return self.prefecture + self.name

    def names(self) -> set[str]:
        """この市区町村を指す書き方（県あり・なし、政令市の区は区の名前だけでも）。"""
        out = {self.name, self.full_name}
        if self.ward:
            out.add(self.ward)
        return out


@dataclass(frozen=True)
class Place:
    """場所。市区町村と、その中の地名（町・字。例：屋部・日吉一丁目）。地名が空なら市区町村だけ。"""
    municipality: Municipality
    town: str = ""

    @property
    def code(self) -> str:
        """areas.code に入れる値。市区町村だけなら5桁のコード、地名まであれば「47209:屋部」。"""
        return f"{self.municipality.code}:{self.town}" if self.town else self.municipality.code

    @property
    def full_name(self) -> str:
        return self.municipality.full_name + self.town


@cache
def municipalities() -> tuple[Municipality, ...]:
    """一覧から、決められる市区町村だけを返す。区を持つ政令市そのもの（「横浜市」）は入れない（区まで聞くため）。"""
    rows = []
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            code, pref, name = line.split("\t")
            city, _, ward = name.partition(WARD_SEP)
            rows.append(Municipality(code, pref, city, ward))
    parents = {(m.prefecture, m.city) for m in rows if m.ward}
    return tuple(m for m in rows if m.ward or (m.prefecture, m.city) not in parents)


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", str(text))


def match(query: str) -> list[Municipality]:
    """名前に合う市区町村の候補。「港北区」「横浜市港北区」「神奈川県横浜市港北区」のどれでも引ける。

    政令市の名前だけ（「横浜市」「神奈川県横浜市」）なら、その区をすべて返す（区を選んでもらう）。
    """
    q = normalize(query)
    if not q:
        return []
    found = [m for m in municipalities() if q in m.names()]
    if found:
        return found
    return [m for m in municipalities() if m.ward and q in (m.city, m.prefecture + m.city)]


def split(query: str) -> tuple[list[Municipality], str]:
    """「名護市屋部」を、市区町村の候補と残りの地名に分ける。市区町村だけなら地名は空、市区町村で始まらなければ候補も空。

    市区町村は、いちばん長く合うところで切る（「横浜市港北区日吉」は「横浜市」ではなく「横浜市港北区」で切る）。
    """
    q = normalize(query)
    for end in range(len(q), 0, -1):
        found = match(q[:end])
        if found:
            return found, q[end:]
    return [], ""


def kanji_number(n: int) -> str:
    """1〜99 を漢数字にする（丁目に使う）。"""
    tens, ones = divmod(n, 10)
    head = "" if tens == 0 else ("十" if tens == 1 else KANJI_DIGITS[tens] + "十")
    return head + (KANJI_DIGITS[ones] if ones else "")


def clean_town(text: str) -> str:
    """地名を、住所検索が返す書き方にそろえる：頭の「字」「大字」を除き、「1丁目」は「一丁目」にする。

    番地まで入っていたら AreaError（番地は、住所検索にも送らず、保存もしない）。
    """
    town = unicodedata.normalize("NFKC", text)
    town = re.sub(r"^(?:大字|字)", "", town)
    town = re.sub(r"(?<![0-9])([1-9][0-9]?)丁目", lambda m: kanji_number(int(m[1])) + "丁目", town)
    if re.search(r"[0-9]|番地", town):
        raise AreaError("番地は入れない。地名（町・字・丁目）までで渡し直す（例：名護市屋部・横浜市港北区日吉一丁目）")
    return town


def resolve(query: str) -> Place:
    """市区町村を1つに決め、地名（あれば）を付けて返す。決まらなければ AreaError（候補つき）。通信しない。

    地名が本当にあるかは、coordinates で住所検索に当てるときに分かる。
    """
    if len(str(query)) > MAX_QUERY:
        raise AreaError(f"場所の名前は {MAX_QUERY} 文字までで渡す")
    found, rest = split(query)
    if not found:
        raise AreaError("市区町村が見つかりません。市区町村から始まる名前で渡す"
                        "（例：町田市・東京都府中市・横浜市港北区・名護市屋部）")
    town = clean_town(rest)
    if len(found) == 1:
        return Place(found[0], town)
    raise AreaError("1つに決まりません。どれかをユーザーに確かめて、その名前で渡し直す",
                    [Place(m, town).full_name for m in found[:MAX_CANDIDATES]])


def coordinates(p: Place, timeout: float = 15) -> tuple[float, float]:
    """場所の代表点（緯度, 経度）を、国土地理院の住所検索で引く。その地名が見つからなければ AreaError（候補つき）。"""
    url = f"{SEARCH_URL}?{urllib.parse.urlencode({'q': p.full_name})}"
    req = urllib.request.Request(url, headers={"User-Agent": "allergy-log"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return pick_coordinates(p, json.load(res))


def pick_coordinates(p: Place, results: object) -> tuple[float, float]:
    """住所検索の応答から、その場所そのものの行（郡を挟んでもよい）の座標を選ぶ。ほかの町・施設の行は使わない。

    住所検索は、地名が見つからないと、分かったところまで（市区町村や、手前の町）の行を返す。
    それを使うと違う場所で記録してしまうので、AreaError にして候補として返す。
    """
    m = p.municipality
    pattern = re.compile(rf"^{re.escape(m.prefecture)}(?:\S+?郡)?{re.escape(m.name)}(.*)$")
    others: list[str] = []
    for r in results if isinstance(results, list) else []:
        try:
            title = r["properties"]["title"]
            lon, lat = (float(v) for v in r["geometry"]["coordinates"])
            hit = pattern.match(title)
        except (KeyError, TypeError, ValueError):
            continue
        if not hit or not (20 <= lat <= 46 and 122 <= lon <= 154):  # 日本の範囲
            continue
        if hit[1] == p.town:
            return round(lat, 3), round(lon, 3)
        name = m.full_name + hit[1]
        if name not in others:
            others.append(name)
    if p.town and others:
        raise AreaError(f"「{p.full_name}」という地名が見つかりません。漢字の違いや、施設・駅の名前でないかを確かめ、"
                        "候補か、正しい地名で渡し直す（地名が分からなければ市区町村だけでもよい）", others[:MAX_CANDIDATES])
    raise LookupError(f"{p.full_name} の座標が見つかりません")
