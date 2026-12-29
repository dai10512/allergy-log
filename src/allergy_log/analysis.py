"""画面の AI（/app の「AI に聞く」）。Amazon Bedrock の Claude（bedrock-runtime）に、道具を渡して答えさせる。

- BEDROCK_MODEL_ID が空なら、この機能は出さない（画面のボタンも出ない）
- 流れ：質問と記録のあらましを渡す → AI が道具（agent.py）を選ぶ → こちらで実行して結果を返す → くり返し → 答え
  1回の質問で AI を呼ぶのは MAX_ROUNDS 回まで。最後の回は道具を使わせず、答えをまとめさせる
- 渡すのは、質問の文と、道具の結果だけ：日付・症状ごとの段階・天気・雨・花粉の指数・記録の時刻。
  メモ・薬の名前・答えた場所・記録の id は渡さない
- 質問・頼んだ中身・答えは、ログに出さない。ログに出すのは、誤りの種類と、使った道具の名前・トークンの数だけ
- 費用を抑えるため、1人あたりと全員の合計の回数を絞る（このプロセスの中だけで数える。タスクが1つの今はこれで足りる）
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from .agent import LABELS, Toolbox, ToolError

log = logging.getLogger(__name__)

DEFAULT_REGION = "ap-northeast-1"
MAX_TOKENS = 4000
TIMEOUT_SECONDS = 25            # AI の1回の呼び出し（やり直しはしない）。CloudFront と ALB が次の1行を待つ60秒より短く
MAX_ROUNDS = 5                  # 1回の質問で AI を呼ぶ回数
MAX_SECONDS = 50                # これを過ぎたら、次の回で答えをまとめさせる（長くても、あと TIMEOUT_SECONDS で終わる）
MAX_QUESTION = 200              # 質問の長さ（字）
DEFAULT_QUESTION = "この期間の傾向をまとめて"  # 質問を書かずに押したとき
MIN_INTERVAL_SECONDS = 30       # 同じ人の続けての呼び出しの間
MAX_PER_DAY = 20                # 同じ人の1日（24時間）の上限（環境変数 BEDROCK_MAX_PER_DAY で変える）
MAX_TOTAL_PER_DAY = 100         # 全員の合計の1日（24時間）の上限（環境変数 BEDROCK_MAX_TOTAL_PER_DAY で変える）
MIN_DAYS_WITH_RECORDS = 3       # これより少ないと、分析しない（偶然の差しか出ない）

SYSTEM = """あなたは、花粉症・アレルギーなどの症状の記録を、本人と一緒に見返す手伝いをします。本人の質問に、道具で記録を調べて答えます。

調べ方：
- 最初に渡すのは、記録のあらましだけです。質問に要る道具を選んで調べてから答えます。要らない道具は使いません
- 天気や花粉との関係は、compare_conditions の数字で確かめます。平均や件数を自分で暗算しません
- 傾向のまとめを頼まれたら（どういうときに症状が出やすいか、と広く聞かれたときも）、summarize_trends を使います。たいていは、これ1回で足ります
- 比べる境目が分からなければ、先に read_records で値の幅を見ます
- 一度に頼める比較は、まとめて頼みます。やりとりは数回までなので、少ない回数で済ませます

答え方：
- 日本語で、質問への答えを先に書く。全体で400字くらいまで。見出しや表、** などの記号は使わず、並べるときは行の頭に「・」を付ける
- 根拠にした日数と重さの平均を添える（例：湿度70%以上の8日は平均1.6、それ以外の12日は0.7）。平均は 0＝なし・1＝少しある・2＝つらい
- 日数が少ない・差が小さいときは、そう書く。差がなければ「差は見られない」と答える
- 相関であって原因ではない、という書き方にする。言い切らない
- 病名の診断・薬の名前や量の助言はしない。症状が重い・続くという話なら、医師に相談するよう1行で添える
- 記録にない事柄を作らない。記録から分からないことは、分からないと書く
- 記録や症状・天気と関係のない質問には答えず、記録について聞けることを1行で伝える
- 道具の名前や項目の英語名（compare_conditions、temp_c など）は書かない

傾向をまとめるときの書き方（summarize_trends を使ったとき。「400字くらい」「答えを先に」より、こちらを優先する）：
- 次の順に、3つに分けて書く。それぞれの題は、記号を付けずに1行で書き、間を1行あける。全体で700字くらいまで
- 「目の症状」：はじめに、専門の言葉や細かい数字を使わず、ふつうの人が読んで分かる1〜2文で傾向を書く。続けて「・」の箇条書きで、根拠の細かいデータ（条件、日数、重さの平均、期間の前半と後半の変化）を2〜4個並べる
- 「鼻の症状」：同じ形で書く
- 「まとめ」：「・目：」「・鼻：」「・全体：」の3行で、どういうときに、どんな症状が出やすいかを、ふだんの言葉で1文ずつ書く。数字は書かない
- 最初の箇条書きで、平均の読み方（0＝なし・1＝少しある・2＝つらい）を1回だけ添える
- 目か鼻の記録がなければ、「記録がありません」とだけ書く。差のある条件がなければ、はっきりした傾向は見られない、と書く"""

LAST_ROUND = "調べるのはここまでです。ここまでに分かったことだけで、質問に答えてください。"


class AnalysisError(Exception):
    """分析できなかった。message はそのまま画面に出す（中身や内部の情報は含めない）。"""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class AnalysisSettings:
    model_id: str
    region: str
    max_per_day: int = MAX_PER_DAY
    max_total_per_day: int = MAX_TOTAL_PER_DAY


def _positive_int(env: Mapping[str, str], key: str, default: int) -> int:
    """環境変数の正の整数。空・不正・0以下なら既定値（読めない値で、制限がなくなるのを避ける）。"""
    raw = (env.get(key) or "").strip()
    if not raw:
        return default
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n <= 0:
        log.warning("%s の値が正の整数ではないので、既定の %d を使います", key, default)
        return default
    return n


def parse_analysis_settings(env: Mapping[str, str]) -> AnalysisSettings | None:
    """BEDROCK_MODEL_ID が空なら None（分析を出さない）。/app のページがないと、分析も出ない。"""
    model_id = (env.get("BEDROCK_MODEL_ID") or "").strip()
    if not model_id:
        return None
    if not (env.get("COGNITO_WEB_CLIENT_ID") or "").strip():
        log.warning("BEDROCK_MODEL_ID がありますが、COGNITO_WEB_CLIENT_ID がないので、分析は出しません")
    region = (env.get("BEDROCK_REGION") or env.get("AWS_REGION") or DEFAULT_REGION).strip()
    return AnalysisSettings(model_id=model_id, region=region,
                            max_per_day=_positive_int(env, "BEDROCK_MAX_PER_DAY", MAX_PER_DAY),
                            max_total_per_day=_positive_int(env, "BEDROCK_MAX_TOTAL_PER_DAY", MAX_TOTAL_PER_DAY))


def _text(message) -> str:
    return "".join(b.text for b in message.content if getattr(b, "type", None) == "text").strip()


class Analyzer:
    """Bedrock の Claude に傾向を聞く。client はテストで差し替える（messages.create を持つもの）。"""

    def __init__(self, s: AnalysisSettings, client=None, clock: Callable[[], float] = time.monotonic):
        self.s = s
        self._client = client
        self._clock = clock
        self._lock = threading.Lock()
        self._calls: dict[int, list[float]] = {}
        self._total_calls: list[float] = []  # 全員の合計

    def _get_client(self):
        if self._client is None:
            from anthropic import AnthropicBedrock  # 使うときだけ読む（BEDROCK_MODEL_ID がなければ要らない）
            # 認証は ECS のタスクロール（SDK が AWS の資格情報の連鎖から取る）
            # bedrock-mantle は使わない：東京では Claude Haiku 5.5 を出していない（2026-12-28 に AWS の文書で確認）
            self._client = AnthropicBedrock(aws_region=self.s.region, timeout=TIMEOUT_SECONDS, max_retries=0)
        return self._client

    def _take_slot(self, user_id: int) -> None:
        now = self._clock()
        with self._lock:
            calls = [t for t in self._calls.get(user_id, []) if now - t < 24 * 3600]
            if calls and now - calls[-1] < MIN_INTERVAL_SECONDS:
                raise AnalysisError("少し時間をあけてから、もう一度押してください", 429)
            if len(calls) >= self.s.max_per_day:
                raise AnalysisError("今日はここまでです。明日また試してください", 429)
            total = [t for t in self._total_calls if now - t < 24 * 3600]
            if len(total) >= self.s.max_total_per_day:
                log.warning("Bedrock の分析：全員の1日の上限に達しました")
                raise AnalysisError("今日はこれ以上使えません。明日また試してください", 429)
            calls.append(now)
            total.append(now)
            self._calls[user_id] = calls
            self._total_calls = total

    def start(self, user_id: int, box: Toolbox, question: str = "") -> Iterator[dict]:
        """受け付けられるかを確かめ、途中経過と答えを順に出すイテレーターを返す。

        受け付けられないとき（記録が少ない・回数の上限など）は、ここで AnalysisError を出す。
        出すもの：{"type": "step", "text": 途中経過} をいくつか、最後に {"type": "answer", "text": 答え}。
        """
        question = question.strip()
        if len(question) > MAX_QUESTION:
            raise AnalysisError(f"質問は {MAX_QUESTION} 字までにしてください", 400)
        if box.days_with_records < MIN_DAYS_WITH_RECORDS:
            raise AnalysisError(f"記録のある日が {MIN_DAYS_WITH_RECORDS} 日以上になると、分析できます", 422)
        self._take_slot(user_id)
        log.info("傾向の分析を頼みました")  # 回数を数えるための1行（中身・利用者は出さない）
        return self._run(box, question or DEFAULT_QUESTION)

    def _run(self, box: Toolbox, question: str) -> Iterator[dict]:
        started = self._clock()
        messages: list[dict[str, Any]] = [{"role": "user", "content": (
            "記録のあらまし（JSON）：\n" + json.dumps(box.overview(), ensure_ascii=False, default=str)
            + "\n\n質問：" + question)}]
        yield {"type": "step", "text": "質問を読んでいます"}
        for n in range(1, MAX_ROUNDS + 1):
            last = n == MAX_ROUNDS or self._clock() - started > MAX_SECONDS
            if last and n > 1:
                messages[-1]["content"].append({"type": "text", "text": LAST_ROUND})
            message = self._call(messages, box.tools, last)
            # 安全のための断り（refusal）は、content を読む前に見る
            if message.stop_reason == "refusal":
                raise AnalysisError("この質問には、答えを返せませんでした", 502)
            if message.stop_reason != "tool_use" or last:
                break
            uses = [b for b in message.content if getattr(b, "type", None) == "tool_use"]
            for label in dict.fromkeys(LABELS.get(b.name, "調べています") for b in uses):
                yield {"type": "step", "text": label}
            messages.append({"role": "assistant", "content": message.content})
            # 一度に頼まれた分の結果は、1つの user メッセージにまとめて返す
            messages.append({"role": "user", "content": [self._run_tool(box, b) for b in uses]})
            yield {"type": "step", "text": "結果を読んでいます"}
        text = _text(message)
        if not text:
            raise AnalysisError("分析できませんでした。しばらくしてから、もう一度押してください", 502)
        if message.stop_reason == "max_tokens":
            text += "\n（長くなったため、途中までです）"
        yield {"type": "answer", "text": text}

    @staticmethod
    def _run_tool(box: Toolbox, block) -> dict[str, Any]:
        result: dict[str, Any] = {"type": "tool_result", "tool_use_id": block.id}
        try:
            return {**result, "content": box.run(block.name, block.input)}
        except ToolError as e:  # 使い方の誤りは AI に返して、直させる
            return {**result, "content": str(e), "is_error": True}
        except Exception as e:  # noqa: BLE001  DB の誤りなど。中身は AI にもログにも出さない
            log.warning("AI の道具を実行できませんでした（%s）", type(e).__name__)
            return {**result, "content": "今は調べられませんでした。ほかの方法で分かることだけで答えてください", "is_error": True}

    def _call(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], last: bool):
        import anthropic  # 誤りの型のため

        try:
            message = self._get_client().messages.create(
                model=self.s.model_id,
                max_tokens=MAX_TOKENS,
                system=SYSTEM,
                output_config={"effort": "low"},  # 計算は道具がするので、考える量は少なくてよい
                tools=tools,
                tool_choice={"type": "none" if last else "auto"},
                messages=messages,
            )
        except anthropic.RateLimitError:
            log.warning("Bedrock の分析：混み合っています（429）")
            raise AnalysisError("混み合っています。しばらくしてから、もう一度押してください", 503) from None
        except anthropic.APIStatusError as e:
            log.warning("Bedrock の分析に失敗しました（%s %s）", type(e).__name__, e.status_code)
            raise AnalysisError("分析できませんでした。しばらくしてから、もう一度押してください", 502) from None
        except anthropic.APIConnectionError as e:
            log.warning("Bedrock につながりませんでした（%s）", type(e).__name__)
            raise AnalysisError("分析できませんでした。しばらくしてから、もう一度押してください", 502) from None

        usage = getattr(message, "usage", None)
        log.info("Bedrock の分析：stop_reason=%s input_tokens=%s output_tokens=%s tools=%s", message.stop_reason,
                 getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None),
                 ",".join(b.name for b in message.content if getattr(b, "type", None) == "tool_use" and b.name in LABELS))
        return message
