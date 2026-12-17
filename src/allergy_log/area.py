"""住まいの地域（市区町村）を決める。人ごとの天気は、この地域の代表点（役所の座標）で取る。

細かい住所は預からない。天気（気象庁 MSM）の格子が約5km、PM2.5 が約45km なので、市区町村より細かくしても値はほぼ変わらない。
政令市は区まで（「横浜市」だけでは決めず、区を聞き返す）。

1. 名前を、国土地理院の市区町村の一覧（municipalities.txt）と照らして1つに決める（同じ名前が2つ以上なら候補を返す）
2. 決まった市区町村の座標を、国土地理院の住所検索で引く（市区町村そのものの行。役所の位置と同じ）
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from functools import cache
from pathlib import Path

DATA = Path(__file__).with_name("municipalities.txt")  # タブ区切り（.tsv・data/ は記録の書き出しよけで .gitignore に入っている）
SEARCH_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"
MAX_QUERY = 40
MAX_CANDIDATES = 30
WARD_SEP = "　"  # 一覧では、政令市の区は「横浜市　港北区」と全角空白で区切ってある


class AreaError(ValueError):
    """市区町村が1つに決まらない。message と candidates を、そのまま利用者（Claude）に返す。"""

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


def resolve(query: str) -> Municipality:
    """1つに決める。決まらなければ AreaError（候補つき）。"""
    if len(str(query)) > MAX_QUERY:
        raise AreaError(f"市区町村の名前は {MAX_QUERY} 文字までで渡す")
    found = match(query)
    if len(found) == 1:
        return found[0]
    if not found:
        raise AreaError("市区町村が見つかりません。市区町村の名前だけで渡す（例：横浜市港北区・町田市・東京都府中市）。"
                        "町名・番地は入れない")
    raise AreaError("1つに決まりません。どれかをユーザーに確かめて、その名前で渡し直す",
                    [m.full_name for m in found[:MAX_CANDIDATES]])


def coordinates(m: Municipality, timeout: float = 15) -> tuple[float, float]:
    """市区町村の代表点（緯度, 経度）を、国土地理院の住所検索で引く。"""
    url = f"{SEARCH_URL}?{urllib.parse.urlencode({'q': m.full_name})}"
    req = urllib.request.Request(url, headers={"User-Agent": "allergy-log"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return pick_coordinates(m, json.load(res))


def pick_coordinates(m: Municipality, results: object) -> tuple[float, float]:
    """住所検索の応答から、その市区町村そのものの行（郡を挟んでもよい）の座標を選ぶ。町名・施設の行は使わない。"""
    pattern = re.compile(rf"^{re.escape(m.prefecture)}(?:\S+?郡)?{re.escape(m.name)}$")
    for r in results if isinstance(results, list) else []:
        try:
            title = r["properties"]["title"]
            lon, lat = (float(v) for v in r["geometry"]["coordinates"])
        except (KeyError, TypeError, ValueError):
            continue
        if pattern.match(title) and 20 <= lat <= 46 and 122 <= lon <= 154:  # 日本の範囲
            return round(lat, 3), round(lon, 3)
    raise LookupError(f"{m.full_name} の座標が見つかりません")
