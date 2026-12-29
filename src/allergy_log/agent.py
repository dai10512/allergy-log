"""画面の AI（analysis.py）が使う道具。どれを、どの順で使うかは AI が選び、実行はこちらで行う。

傾向のまとめ・条件で比べる・雨がやんでからの時間ごとの平均は、MCP の道具（mcp_server.py）も同じものを使う（どちらで聞いても同じ数字になるように）。

- 読み取りだけ。書き込み・削除の道具は置かない
- だれの記録かは、サーバーがログインから決める。AI の入力では選べない（道具の引数に利用者はない）
- メモ・薬・場所・記録の id は、道具の結果に入れない。30字を超える症状名も入れない
- 平均や件数は、AI に暗算させず、ここで数える
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from typing import Any

MAX_SYMPTOM_NAME = 30           # 症状名は自由入力なので、長いもの（メモのような文）は渡さない
MAX_CONDITIONS = 4              # 1回の比べ方で組み合わせる条件の数
MAX_DAYS_BEFORE = 3             # 何日前の天気まで比べられるか
MAX_LISTED_DAYS = 10            # 比べた結果に並べる日付の数
MAX_BEFORE_RECORDS = 100        # 記録の前の雨・湿度を返す件数（新しい方から）
FEW_DAYS = 5                    # どちらかの日数がこれより少なければ「少ない」と添える
SCORES = {"なし": 0, "少しある": 1, "つらい": 2}

# 天気の項目：page_data の名前 → AI に見せる名前
FIELDS = (("at7_temperature", "temp_c"), ("at7_humidity", "humidity"), ("at7_wind_speed", "wind_ms"),
          ("at7_wind_direction", "wind_from_deg"), ("at7_pm2_5", "pm2_5"), ("at7_dust", "dust"),
          ("precipitation_sum", "rain_mm"))
FIELD_NAMES = tuple(name for _, name in FIELDS)
# 傾向のまとめ（summarize_trends）
GROUPS = {"目": ("目", "眼"), "鼻": ("鼻", "くしゃみ")}  # 症状名にこの語があれば、その仲間に入れる
MEDIAN_FIELDS = (("temp_c", "気温", "℃"), ("humidity", "湿度", "%"), ("wind_ms", "風速", "m/s"),
                 ("pm2_5", "PM2.5", "μg/m³"), ("dust", "黄砂", "μg/m³"))  # 期間の真ん中の値で2つに分ける
WIND_SIDES = (("北寄り", 315, 45), ("東寄り", 45, 135), ("南寄り", 135, 225), ("西寄り", 225, 315))
RAINY_MM = 1                    # 1日にこれ以上降ったら「雨の日」
HIGH_POLLEN = 3                 # 花粉の指数（0〜5）がこれ以上なら「多い日」
MIN_GROUP_DAYS = 3              # 分けた片方がこれより少なければ、比べない
CLEAR_DIFFERENCE = 0.3          # 平均の差がこれより小さければ「差は見られない」とする
MAX_RELATED = 5                 # 差の大きい条件を返す数
RAIN_BINS = ((0, 6, "雨がやんで6時間未満"), (6, 12, "6〜12時間"), (12, 25, "12時間以上"))
NO_RAIN = "24時間以内に雨なし"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "summarize_trends",
        "description": (
            "期間全体の傾向を、1回でまとめて計算する。目・鼻・全体（その日のいちばん重い症状）のそれぞれについて、重さの平均と日数、"
            "期間の前半と後半の平均、重くなりやすかった条件（気温・湿度・風・PM2.5・黄砂・雨・花粉）が、差の大きい順に返る。"
            "「傾向をまとめて」「どういうときに症状が出やすい？」のように、広く聞かれたときに使う。"
            "決まった条件1つや、条件の組み合わせを聞かれたときは compare_conditions を使う。"),
        "input_schema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "read_records",
        "description": (
            "本人の記録を、日ごとに読む。症状の段階と、その日の朝7時ごろの天気・1日の雨・花粉の指数が返る。"
            "特定の日のこと、時間の流れ（いつから重いか・続いているか）、全体のようすを知りたいときに使う。"
            "天気と症状の関係の数字（平均・件数）は、自分で数えず compare_conditions で出す。記録のない日は返らない。"),
        "input_schema": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "from_day": {"type": "string", "description": "この日から（YYYY-MM-DD）。省くと期間の初め"},
                "to_day": {"type": "string", "description": "この日まで（YYYY-MM-DD）。省くと期間の終わり"},
            },
        },
    },
    {
        "name": "compare_conditions",
        "description": (
            "症状1つについて、条件に合う日と合わない日に分け、重さの平均（0＝なし・1＝少しある・2＝つらい）と日数を計算して返す。"
            "天気・花粉との関係を聞かれたら、これで確かめる。conditions を2つ以上渡すと「すべてに合う日」になり、"
            "「湿度が高く風も強い日」のような組み合わせを見られる。いくつかの条件を見比べるときは、一度に並べて呼んでよい。"),
        "input_schema": {
            "type": "object", "additionalProperties": False,
            "required": ["symptom", "conditions"],
            "properties": {
                "symptom": {"type": "string", "description": "症状の名前。最初に渡した一覧のとおりに書く"},
                "conditions": {
                    "type": "array", "description": f"1〜{MAX_CONDITIONS}個。すべてに合う日を「合う日」とする",
                    "items": {
                        "type": "object", "additionalProperties": False, "required": ["field"],
                        "properties": {
                            "field": {
                                "type": "string", "enum": [*FIELD_NAMES, "pollen"],
                                "description": (
                                    "temp_c＝気温℃、humidity＝湿度%、wind_ms＝風速m/s、wind_from_deg＝風が吹いてくる方角の角度"
                                    "（0＝北・90＝東）、pm2_5・dust（黄砂）＝μg/m³、rain_mm＝1日の雨mm、pollen＝花粉の指数0〜5")},
                            "min": {"type": "number", "description": "この値以上。min か max の少なくとも片方を渡す"},
                            "max": {"type": "number", "description": (
                                "この値以下。wind_from_deg で北をまたぐときは min を大きくする（北寄り＝min 315・max 45）")},
                            "pollen_name": {"type": "string", "description": "pollen のときの種類（例：スギ）。省くと、いちばん高い種類"},
                            "days_before": {"type": "integer", "description": (
                                f"何日前の値で見るか（0〜{MAX_DAYS_BEFORE}。省くと当日）。「雨の翌日」は rain_mm で 1")},
                        },
                    },
                },
            },
        },
    },
    {
        "name": "weather_before_records",
        "description": (
            "記録ごとに、申告した時刻までの24時間の雨と湿度を読む。雨がやんで何時間後か（hours_since_rain）と、"
            "その時間で分けた症状の重さの平均が返る。雨・雨上がり・湿気の、1日より細かい時間の関係を聞かれたときに使う。"
            "天気の取得で数秒かかることがあるので、雨や湿気に関係のない質問では使わない。"),
        "input_schema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
]

# 画面に出す途中経過（中身は出さない）
LABELS = {"summarize_trends": "目・鼻・全体の傾向をまとめています",
          "read_records": "記録を読んでいます", "compare_conditions": "条件に合う日と合わない日を比べています",
          "weather_before_records": "記録の前の雨と湿度を調べています"}


class ToolError(Exception):
    """道具の使い方の誤り。message は AI に返し、直して呼び直させる。"""


def clean_levels(levels: Mapping | None) -> dict:
    """値なし（None。分からない・参考にならない）と、長い症状名を落とす。「なし」には置き換えない。"""
    return {k: v for k, v in (levels or {}).items() if len(k) <= MAX_SYMPTOM_NAME and v is not None}


def _weather(d: Mapping) -> dict[str, Any]:
    out: dict[str, Any] = {name: float(d[key]) for key, name in FIELDS if d.get(key) is not None}
    if d.get("at7_weather_text") is not None:
        out["weather"] = d["at7_weather_text"]
    p = d.get("pollen")
    if p:
        out["pollen"] = {**p.get("types", {}), **p.get("plants", {})}
    return out


def build_input(data: Mapping) -> dict:
    """page_data の結果から、モデルに渡してよい分だけを取り出す（メモ・薬・場所・記録の id は入れない）。"""
    days = []
    for d in data.get("daily", []):
        levels = clean_levels(d.get("levels"))
        if levels:  # 記録のない日は、症状の「なし」とは限らないので渡さない
            days.append({"day": str(d["day"]), "levels": levels, **_weather(d)})
    return {"period_days": data.get("days"), "days_with_records": len(days), "days": days}


def _stats(levels: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"days": len(levels)}
    if levels:
        out["average"] = round(sum(SCORES[v] for v in levels) / len(levels), 2)
        out["levels"] = {k: levels.count(k) for k in SCORES}
    return out


def _day(value: Any, name: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ToolError(f"{name} は YYYY-MM-DD の形で渡してください") from None


def _number(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError(f"{name} は数で渡してください")
    return float(value)


def averages_by_hours_since_rain(records: list[Mapping]) -> dict[str, dict]:
    """症状ごとに、雨がやんでからの時間で記録を分けた、重さの平均と件数。records は before.weather_before の形。"""
    rows = [(clean_levels(r.get("levels")), r["hours_since_rain"])
            for r in records if "hours_since_rain" in r]  # 雨が分からない記録は、「雨なし」に入れない
    out: dict[str, dict] = {}
    for name in sorted({k for r in records for k in clean_levels(r.get("levels"))}):
        groups: dict[str, list[str]] = {label: [] for *_, label in RAIN_BINS}
        groups[NO_RAIN] = []
        for levels, hours in rows:
            if name not in levels:
                continue
            label = NO_RAIN if hours is None else next((lb for lo, hi, lb in RAIN_BINS if lo <= hours < hi), None)
            if label:
                groups[label].append(levels[name])
        out[name] = {}
        for label, v in groups.items():
            s = _stats(v)
            s["records"] = s.pop("days")  # ここは日ではなく、記録の件数
            out[name][label] = s
    return out


class Toolbox:
    """1回の質問の間だけ使う道具の箱。本人の、選んだ期間の記録だけを持つ。

    load_before は、記録の前の天気を読む関数（before.weather_before の結果を返す）。使うときに1回だけ呼ぶ。
    """

    def __init__(self, data: Mapping, load_before: Callable[[], Mapping] | None = None):
        self.payload = build_input(data)
        self._levels = {d["day"]: d["levels"] for d in self.payload["days"]}
        # 天気は、記録のない日の分も持つ（「前の日の雨」を見るため）
        self._weather = {str(d["day"]): _weather(d) for d in data.get("daily", [])}
        self._load_before = load_before
        self._before: dict | None = None
        self.tools = [t for t in TOOLS if load_before or t["name"] != "weather_before_records"]

    @property
    def days_with_records(self) -> int:
        return self.payload["days_with_records"]

    def overview(self) -> dict[str, Any]:
        """最初に渡す、記録のあらまし。中身は道具で読ませる。"""
        symptoms: dict[str, int] = {}
        for levels in self._levels.values():
            for k in levels:
                symptoms[k] = symptoms.get(k, 0) + 1
        pollen = sorted({k for w in self._weather.values() for k in w.get("pollen", {})})
        days = sorted(self._weather)
        return {"from": days[0] if days else None, "to": days[-1] if days else None,
                "days_with_records": self.days_with_records, "symptoms_and_days": symptoms, "pollen_names": pollen}

    def run(self, name: str, args: Any) -> str:
        """道具を1つ実行し、結果を JSON の文字列で返す。使い方の誤りは ToolError。"""
        found = {"summarize_trends": self._trends, "read_records": self._read, "compare_conditions": self._compare,
                 "weather_before_records": self._weather_before}.get(name)
        if found is None or name not in {t["name"] for t in self.tools}:
            raise ToolError("その名前の道具はありません")
        if not isinstance(args, Mapping):
            raise ToolError("引数の形が違います")
        return json.dumps(found(args), ensure_ascii=False, default=str)

    def _read(self, args: Mapping) -> dict:
        start, end = _day(args.get("from_day"), "from_day"), _day(args.get("to_day"), "to_day")
        days = [d for d in self.payload["days"]
                if (start is None or d["day"] >= str(start)) and (end is None or d["day"] <= str(end))]
        return {"days_with_records": len(days), "days": days}

    def _condition(self, c: Any) -> Callable[[date], bool | None]:
        """条件1つを、日付 → 合う・合わない・値がない（None）の関数にする。"""
        if not isinstance(c, Mapping) or c.get("field") not in (*FIELD_NAMES, "pollen"):
            raise ToolError("field は次のどれか：" + "、".join((*FIELD_NAMES, "pollen")))
        field = c["field"]
        low, high = _number(c.get("min"), "min"), _number(c.get("max"), "max")
        if low is None and high is None:
            raise ToolError("min か max の少なくとも片方を渡してください")
        wraps = field == "wind_from_deg" and low is not None and high is not None and low > high
        if low is not None and high is not None and low > high and not wraps:
            raise ToolError("min は max 以下にしてください")
        back = c.get("days_before") or 0
        if isinstance(back, bool) or not isinstance(back, int) or not 0 <= back <= MAX_DAYS_BEFORE:
            raise ToolError(f"days_before は 0〜{MAX_DAYS_BEFORE} の整数で渡してください")
        pollen_name = c.get("pollen_name")

        def test(day: date) -> bool | None:
            value = self._weather.get(str(day - timedelta(days=back)), {}).get(field)
            if field == "pollen" and value is not None:
                numbers = [v for v in value.values() if v is not None]
                value = value.get(pollen_name) if pollen_name else (max(numbers) if numbers else None)
            if value is None:
                return None
            if wraps:
                return value >= low or value <= high
            return (low is None or value >= low) and (high is None or value <= high)
        return test

    def _compare(self, args: Mapping) -> dict:
        symptom, conditions = args.get("symptom"), args.get("conditions")
        names = self.overview()["symptoms_and_days"]
        if symptom not in names:
            raise ToolError("その症状の記録はありません。ある症状：" + "、".join(names))
        if not isinstance(conditions, list) or not 1 <= len(conditions) <= MAX_CONDITIONS:
            raise ToolError(f"conditions は 1〜{MAX_CONDITIONS} 個で渡してください")
        tests = [self._condition(c) for c in conditions]
        matched: list[str] = []
        matched_days: list[str] = []
        others: list[str] = []
        unknown = 0
        for day, levels in self._levels.items():
            if symptom not in levels:
                continue
            results = [t(date.fromisoformat(day)) for t in tests]
            if False in results:  # 1つでも合わなければ、ほかの値がなくても「合わない」に決まる
                others.append(levels[symptom])
            elif None in results:
                unknown += 1
            else:
                matched.append(levels[symptom])
                matched_days.append(day)
        out = {"symptom": symptom, "matched": _stats(matched), "others": _stats(others),
               "days_without_weather": unknown, "matched_days": matched_days[-MAX_LISTED_DAYS:]}
        if min(len(matched), len(others)) < FEW_DAYS:
            out["caution"] = "片方の日数が少ないので、偶然の差かもしれない"
        return out

    def _splits(self) -> list[tuple[str, str, Callable[[date], bool | None]]]:
        """傾向を見るための分け方：（合う日の呼び名、合わない日の呼び名、日付 → 合う・合わない・値がない）。"""
        out = []
        for field, label, unit in MEDIAN_FIELDS:
            values = sorted(v for d in self._levels if (v := self._weather[d].get(field)) is not None)
            if values:
                mid = values[len(values) // 2]
                out.append((f"{label}が{mid:g}{unit}以上の日", f"{label}が{mid:g}{unit}未満の日",
                            self._condition({"field": field, "min": mid})))
        rain = {"field": "rain_mm", "min": RAINY_MM}
        out.append(("雨の日", "雨でない日", self._condition(rain)))
        out.append(("雨の翌日", "雨の翌日でない日", self._condition({**rain, "days_before": 1})))
        for side, low, high in WIND_SIDES:
            out.append((f"{side}の風の日", f"{side}以外の風の日",
                        self._condition({"field": "wind_from_deg", "min": low, "max": high})))
        for name in self.overview()["pollen_names"]:
            out.append((f"{name}の花粉が多い日（指数{HIGH_POLLEN}以上）", f"{name}の花粉が少ない日（指数{HIGH_POLLEN}未満）",
                        self._condition({"field": "pollen", "min": HIGH_POLLEN, "pollen_name": name})))
        return out

    def _trend(self, levels: dict[str, str], splits: list) -> dict[str, Any]:
        """日付 → 段階 の1組について、時期の変化と、重くなりやすかった条件をまとめる。"""
        days = sorted(self._weather)
        half = days[len(days) // 2]
        related, same, few = [], [], []
        for yes, no, test in splits:
            groups: dict[bool | None, list[str]] = {True: [], False: [], None: []}
            for day, level in levels.items():
                groups[test(date.fromisoformat(day))].append(level)
            if min(len(groups[True]), len(groups[False])) < MIN_GROUP_DAYS:
                few.append(yes)
                continue
            a, b = _stats(groups[True]), _stats(groups[False])
            if a["average"] < b["average"]:  # 重い方を先に出す
                yes, no, a, b = no, yes, b, a
            difference = round(a["average"] - b["average"], 2)
            if difference < CLEAR_DIFFERENCE:
                same.append(yes)
                continue
            item = {"worse_when": yes, "worse": a, "compared_with": no, "others": b, "difference": difference}
            if min(a["days"], b["days"]) < FEW_DAYS:
                item["caution"] = "片方の日数が少ないので、偶然の差かもしれない"
            related.append(item)
        related.sort(key=lambda r: -r["difference"])
        return {**_stats(list(levels.values())),
                "first_half": _stats([v for d, v in levels.items() if d < half]),
                "second_half": {"from": half, **_stats([v for d, v in levels.items() if d >= half])},
                "related": related[:MAX_RELATED], "no_clear_difference": same, "too_few_days": few}

    def _trends(self, args: Mapping) -> dict:
        if not self._levels:
            raise ToolError("この期間の記録はありません")
        splits = self._splits()
        names = self.overview()["symptoms_and_days"]
        members = {g: [n for n in names if any(w in n for w in words)] for g, words in GROUPS.items()}
        out: dict[str, Any] = {
            "note": "平均は 0＝なし・1＝少しある・2＝つらい。目・鼻・全体は、含まれる症状のうち、その日のいちばん重い段階で数えた。"
                    f"related は平均の差が {CLEAR_DIFFERENCE} 以上のもの（大きい順）。多くの条件を比べているので、偶然の差も混ざる",
            "days_with_records": self.days_with_records}
        for group, symptoms in {**members, "全体": list(names)}.items():
            worst = {day: max(found, key=SCORES.__getitem__) for day, levels in self._levels.items()
                     if (found := [levels[n] for n in symptoms if n in levels])}
            out[group] = {"symptoms": symptoms, **self._trend(worst, splits)} if worst else None  # None＝記録がない
        out["each_symptom"] = {n: _stats([lv[n] for lv in self._levels.values() if n in lv]) for n in names}
        return out

    def _weather_before(self, args: Mapping) -> dict:
        if self._before is None:
            self._before = self._summarize_before(self._load_before())
        return self._before

    def _summarize_before(self, found: Mapping) -> dict:
        first, last = (min(self._weather), max(self._weather)) if self._weather else ("", "")
        records = []
        for r in found.get("records", []):
            levels = clean_levels(r.get("levels"))
            if not levels or not first <= r["recorded_at"][:10] <= last:
                continue
            rec: dict[str, Any] = {"recorded_at": r["recorded_at"], "levels": levels}
            for key in ("rain_total_mm", "hours_since_rain"):
                if key in r:
                    rec[key] = r[key]
            humidity = [v for v in r.get("hourly", {}).get("humidity_pct", []) if v is not None]
            if humidity:
                rec["humidity_average"] = round(sum(humidity) / len(humidity))
                rec["humidity_latest"] = humidity[-1]
            records.append(rec)
        return {"note": "hours_since_rain は最後の雨（1時間0.5mm以上）から申告までの時間。null は24時間以内に雨なし、"
                        "項目がなければ分からない。averages_by_hours_since_rain は記録の件数での平均（0＝なし〜2＝つらい）",
                "averages_by_hours_since_rain": averages_by_hours_since_rain(records),
                "records_total": len(records), "records": records[-MAX_BEFORE_RECORDS:]}
