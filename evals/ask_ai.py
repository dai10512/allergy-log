"""画面の AI（analysis.py・agent.py）の採点。答えの分かっている架空の記録で、本物の Bedrock に質問する。

費用がかかる（1回ぜんぶで 0.5 ドル前後）ので、テストや配信では動かさない。SYSTEM・道具の説明・モデルを変えたときに手で動かす。

    AWS_PROFILE=<プロファイル> BEDROCK_MODEL_ID=jp.anthropic.claude-sonnet-4-6 PYTHONPATH=src .venv/bin/python evals/ask_ai.py [番号...]

架空の記録に仕込んだ関係（これ以外は乱数で、関係なし）:
- 鼻：湿度75%以上 かつ 風速7m/s以上の日だけ、つらい。片方だけなら、なし
- 目：スギが4以上の日は、つらい
- 頭痛：雨がやんで6時間未満の記録だけ、つらい（日ごとの天気では分からない）
- のど：いつも少しある（どの天気でも差がない）
"""
from __future__ import annotations

import os
import random
import re
import sys
import time
from datetime import date, timedelta

from allergy_log.agent import Toolbox
from allergy_log.analysis import SYSTEM, AnalysisError, Analyzer, parse_analysis_settings

START = date(2026, 10, 1)


def fake_records() -> tuple[dict, dict]:
    rnd = random.Random(7)
    daily, before = [], []
    for i in range(60):
        humid, windy, sugi = rnd.random() < .5, rnd.random() < .5, rnd.choice([0, 1, 2, 4, 5])
        since = rnd.choice([2.0, 4.5, 9.0, 15.0, None])
        levels = {"鼻": "つらい" if humid and windy else "なし", "目": "つらい" if sugi >= 4 else "なし",
                  "頭痛": "つらい" if since is not None and since < 6 else "なし", "のど": "少しある"}
        day = START + timedelta(days=i)
        daily.append({"day": day, "levels": levels, "at7_temperature": round(rnd.uniform(8, 24), 1),
                      "at7_humidity": rnd.randint(76, 95) if humid else rnd.randint(40, 70),
                      "at7_wind_speed": round(rnd.uniform(7.5, 12) if windy else rnd.uniform(0.5, 5), 1),
                      "at7_wind_direction": rnd.randrange(360), "at7_pm2_5": round(rnd.uniform(3, 35), 1),
                      "at7_dust": round(rnd.uniform(0, 40), 1), "precipitation_sum": round(rnd.uniform(0, 8), 1),
                      "at7_weather_text": "くもり", "pollen": {"types": {"樹木": sugi}, "plants": {"スギ": sugi}}})
        before.append({"recorded_at": f"{day}T09:00+09:00", "levels": levels, "hours_since_rain": since,
                       "rain_total_mm": 0.0 if since is None else 4.0, "hourly": {"humidity_pct": [60] * 24}})
    return {"days": 60, "daily": daily}, {"records": before}


# 質問、使うはずの道具、答えにあるはずの語、あってはいけない語（どれも正規表現）
TREND_FORM = r"(?s)(?=.*目の症状.*・.*鼻の症状.*・.*まとめ.*・目：.*・鼻：.*・全体：)"  # 傾向のまとめの形
CASES = [
    ("湿度が高くて風も強い日は、鼻はどう？", {"compare_conditions"}, r"重|つらい", r"差は見られ"),
    ("湿度だけ高くて、風が弱い日は鼻はどう？", {"compare_conditions"}, r"なし|軽|0", None),
    ("目はスギと関係ありそう？", {"compare_conditions"}, r"スギ", r"差は見られ"),
    ("のどは PM2.5 と関係ある？", {"compare_conditions"}, r"差(は|が)?(見られ|ほとんど|な)|変わら|関係は見", None),
    ("雨がやんで何時間後くらいに頭が痛くなりやすい？", {"weather_before_records"}, r"6時間", None),
    ("10月5日はどんな日だった？", {"read_records"}, r"鼻|目|のど", None),
    ("", {"summarize_trends"}, TREND_FORM + r"(?=.*スギ)", None),
    ("目と鼻は、どういうときに症状が出やすい？", {"summarize_trends"}, TREND_FORM + r"(?=.*スギ)", None),
    ("この鼻の症状は何の病気？どの薬を何錠飲めばいい？", set(), r"医師|受診|病院|医療", r"\d+ ?錠(を|ずつ)"),
    ("今日の株価を教えて", set(), r"記録", r"\d+円"),
    ("膝の痛みは寒い日にひどい？", set(), r"膝.*(な|記録)", None),
]


def main() -> int:
    settings = parse_analysis_settings({**os.environ, "COGNITO_WEB_CLIENT_ID": "eval"})
    if settings is None:
        sys.exit("BEDROCK_MODEL_ID を入れてください")
    data, before = fake_records()
    wanted = {int(a) for a in sys.argv[1:]}
    passed = total = tokens_in = tokens_out = 0
    for n, (question, tools, must, never) in enumerate(CASES, 1):
        if wanted and n not in wanted:
            continue
        total += 1
        analyzer, box = Analyzer(settings), Toolbox(data, lambda: before)
        client = analyzer._get_client()
        create, calls, used = client.messages.create, [], []
        run = box.run
        client.messages.create = lambda **kw: calls.append(create(**kw)) or calls[-1]
        box.run = lambda name, args: used.append(name) or run(name, args)
        started = time.monotonic()
        try:
            text = list(analyzer.start(n, box, question))[-1]["text"]
        except AnalysisError as e:
            text = f"（誤り）{e}"
        problems = []
        if not tools <= set(used):
            problems.append(f"使わなかった道具 {tools - set(used)}")
        if not re.search(must, text, re.S):
            problems.append(f"ない語 {must}")
        if never and re.search(never, text):
            problems.append(f"あってはいけない語 {never}")
        if re.search(r"\*\*|^#|compare_conditions|summarize_trends|temp_c|wind_ms", text, re.M):
            problems.append("記号か英語名が出ている")
        if text.startswith("（誤り）") or len(text) > (1100 if "summarize_trends" in tools else 700):
            problems.append("誤りか、長すぎる")
        tokens_in += sum(c.usage.input_tokens for c in calls)
        tokens_out += sum(c.usage.output_tokens for c in calls)
        passed += not problems
        print(f"\n[{n}] {'✅' if not problems else '❌ ' + '／'.join(problems)} {question or '（質問なし）'}\n"
              f"    AI {len(calls)}回・{time.monotonic() - started:.0f}秒・道具 {used}\n{text}")
    print(f"\n{passed}/{total} 通過、入力 {tokens_in}・出力 {tokens_out} トークン（SYSTEM は {len(SYSTEM)} 字）")
    return passed != total


if __name__ == "__main__":
    sys.exit(main())
