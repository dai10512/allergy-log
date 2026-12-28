"""傾向の分析（/app の「AI に傾向を聞く」）。Amazon Bedrock の Claude（bedrock-runtime）に頼む。

- BEDROCK_MODEL_ID が空なら、この機能は出さない（画面のボタンも出ない）
- 渡すのは、日ごとの集計だけ：日付・症状ごとの段階（なし・少しある・つらい）・朝7時の天気（気温・湿度・風・PM2.5）・雨・花粉の指数。
  メモ・薬の名前・答えた場所・記録の id は渡さない
- 頼んだ中身（プロンプト）と答えは、ログに出さない。ログに出すのは、誤りの種類と、使ったトークンの数だけ
- 費用を抑えるため、1人あたりと全員の合計の回数を絞る（このプロセスの中だけで数える。タスクが1つの今はこれで足りる）
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

log = logging.getLogger(__name__)

DEFAULT_REGION = "ap-northeast-1"
MAX_TOKENS = 4000
TIMEOUT_SECONDS = 25            # CloudFront がオリジンを待つ既定の30秒より短く（やり直しはしない）
MAX_SYMPTOM_NAME = 30           # 症状名は自由入力なので、長いもの（メモのような文）は渡さない
MIN_INTERVAL_SECONDS = 30       # 同じ人の続けての呼び出しの間
MAX_PER_DAY = 20                # 同じ人の1日（24時間）の上限（環境変数 BEDROCK_MAX_PER_DAY で変える）
MAX_TOTAL_PER_DAY = 100         # 全員の合計の1日（24時間）の上限（環境変数 BEDROCK_MAX_TOTAL_PER_DAY で変える）
MIN_DAYS_WITH_RECORDS = 3       # これより少ないと、分析しない（偶然の差しか出ない）

SYSTEM = """あなたは、花粉症・アレルギーの症状の記録を、本人と一緒に見返す手伝いをします。
渡すのは、本人の日ごとの症状の段階（なし・少しある＝気になるが普段どおり過ごせる・つらい＝日常に差し支える。値なしの症状は渡していません）と、その日の朝7時の天気（wind_from_deg は風が吹いてくる方角の角度で 0=北・90=東、pm2_5 と dust＝黄砂は μg/m³）・雨・花粉の指数（0〜5）です。風向き・PM2.5・黄砂も、症状との関係を見てください。

次の形で、日本語で短く答えてください（全体で400字くらいまで）。
- 見えた傾向：2〜4点。どの天気・花粉のときに、どの症状が重いか。件数が少ないものは「まだ少ない」と添える
- 次に気をつけて見るとよいこと：1〜2点

守ること：
- 相関であって原因ではない、という書き方にする。言い切らない
- 病名の診断・薬の名前や量の助言はしない。つらいときは医師に相談するよう1行で添える
- 記録にない事柄を作らない"""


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


def build_input(data: Mapping) -> dict:
    """page_data の結果から、モデルに渡す分だけを取り出す（メモ・薬・場所・記録の id は入れない）。"""
    days = []
    for d in data.get("daily", []):
        if not d.get("levels"):
            continue  # 記録のない日は、症状の「なし」とは限らないので渡さない
        # 値なし（None。分からない・参考にならない）は渡さない。「なし」とは別物なので、なしにも置き換えない
        levels = {k: v for k, v in d["levels"].items() if len(k) <= MAX_SYMPTOM_NAME and v is not None}
        if not levels:
            continue
        day = {"day": str(d["day"]), "levels": levels}
        for key, name in (("at7_temperature", "temp_c"), ("at7_humidity", "humidity"),
                          ("at7_wind_speed", "wind_ms"), ("at7_wind_direction", "wind_from_deg"),
                          ("at7_pm2_5", "pm2_5"), ("at7_dust", "dust"),
                          ("precipitation_sum", "rain_mm"), ("at7_weather_text", "weather")):
            if d.get(key) is not None:
                v = d[key]
                day[name] = v if isinstance(v, str) else float(v)
        p = d.get("pollen")
        if p:
            day["pollen"] = {**p.get("types", {}), **p.get("plants", {})}
        days.append(day)
    return {"period_days": data.get("days"), "days_with_records": len(days), "days": days}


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

    def analyze(self, user_id: int, data: Mapping) -> str:
        payload = build_input(data)
        if payload["days_with_records"] < MIN_DAYS_WITH_RECORDS:
            raise AnalysisError(f"記録のある日が {MIN_DAYS_WITH_RECORDS} 日以上になると、分析できます", 422)
        self._take_slot(user_id)

        import anthropic  # 誤りの型のため

        log.info("傾向の分析を頼みました")  # 回数を数えるための1行（中身・利用者は出さない）
        try:
            message = self._get_client().messages.create(
                model=self.s.model_id,
                max_tokens=MAX_TOKENS,
                system=SYSTEM,
                output_config={"effort": "low"},  # 短い集計の読み取りなので、考える量は少なくてよい
                messages=[{"role": "user", "content":
                           "この期間の記録です（JSON）。傾向を教えてください。\n"
                           + json.dumps(payload, ensure_ascii=False, default=str)}],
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
        log.info("Bedrock の分析：stop_reason=%s input_tokens=%s output_tokens=%s", message.stop_reason,
                 getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None))
        # 安全のための断り（refusal）は、content を読む前に見る
        if message.stop_reason == "refusal":
            raise AnalysisError("この記録では、分析の答えを返せませんでした", 502)
        text = _text(message)
        if not text:
            raise AnalysisError("分析できませんでした。しばらくしてから、もう一度押してください", 502)
        if message.stop_reason == "max_tokens":
            text += "\n（長くなったため、途中までです）"
        return text
