"""傾向の分析（analysis.py と /app/api/analysis）のテスト。Bedrock は偽物のクライアントに替える（費用もネットワークも使わない）。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest tests.test_analysis
"""
from __future__ import annotations

import json
import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx2 as httpx  # anthropic の SDK が使う HTTP のライブラリ（誤りの型を作るため）
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from allergy_log import agent, analysis, web
from tests.test_web import CS, ORIGIN, SUB, S, FakeConn

SETTINGS = analysis.AnalysisSettings(model_id="jp.anthropic.claude-haiku-5-5", region="ap-northeast-1")


def day(n: int, levels=None, **kw) -> dict:
    return {"day": date(2026, 12, n), "levels": levels, "at7_temperature": Decimal("8.5"), "at7_humidity": 40,
            "at7_wind_speed": Decimal("3.2"), "at7_pm2_5": None, "precipitation_sum": Decimal("0.0"),
            "at7_weather_text": "晴れ", **kw}


DATA = {
    "days": 5,
    "daily": [day(1, {"くしゃみ": "つらい"}, pollen={"types": {"樹木": 3}, "plants": {"スギ": 3}}),
              day(2, None), day(3, {"くしゃみ": "少しある", "目のかゆみ": "なし"}), day(4, {"目のかゆみ": "つらい"}), day(5, None)],
    "records": [{"id": 1, "note": "秘密のメモ", "place": "那覇市", "medicine_name": "くすりA", "levels": {"くしゃみ": "つらい"}}],
}


def message(text="傾向です", stop_reason="end_turn"):
    content = [SimpleNamespace(type="thinking", thinking="..."), SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(content=content, stop_reason=stop_reason,
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20))


def tool_use(name, args, id="t1"):
    return SimpleNamespace(type="tool_use", id=id, name=name, input=args)


def tool_message(*uses):
    return SimpleNamespace(content=list(uses), stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))


def ask(a, user_id, data, question="", load_before=None):
    """最後まで進めて、答えの文を返す。"""
    return list(a.start(user_id, agent.Toolbox(data, load_before), question))[-1]["text"]


def fake_client(result=None, error=None):
    create = mock.Mock(return_value=result or message(), side_effect=error)
    return SimpleNamespace(messages=SimpleNamespace(create=create)), create


def api_error(cls, status):
    req = httpx.Request("POST", "https://bedrock-runtime.ap-northeast-1.amazonaws.com/model/x/invoke")
    return cls("err", response=httpx.Response(status, request=req), body=None)


class SettingsTest(unittest.TestCase):
    def test_off_without_model(self):
        self.assertIsNone(analysis.parse_analysis_settings({}))
        self.assertIsNone(analysis.parse_analysis_settings({"BEDROCK_MODEL_ID": " "}))

    def test_warns_without_web_page(self):
        with self.assertLogs(analysis.log, "WARNING"):
            self.assertIsNotNone(analysis.parse_analysis_settings({"BEDROCK_MODEL_ID": "m"}))

    def test_limits_from_env(self):
        base = {"BEDROCK_MODEL_ID": "m"}
        s = analysis.parse_analysis_settings(base)
        self.assertEqual((s.max_per_day, s.max_total_per_day), (analysis.MAX_PER_DAY, analysis.MAX_TOTAL_PER_DAY))
        s = analysis.parse_analysis_settings({**base, "BEDROCK_MAX_PER_DAY": "5", "BEDROCK_MAX_TOTAL_PER_DAY": "50"})
        self.assertEqual((s.max_per_day, s.max_total_per_day), (5, 50))

    def test_bad_limits_fall_back(self):
        for bad in ("abc", "0", "-3", ""):
            with self.subTest(bad):
                with self.assertLogs(analysis.log, "WARNING") if bad else mock.MagicMock():
                    s = analysis.parse_analysis_settings({"BEDROCK_MODEL_ID": "m", "BEDROCK_MAX_TOTAL_PER_DAY": bad})
                self.assertEqual(s.max_total_per_day, analysis.MAX_TOTAL_PER_DAY)

    def test_region_fallbacks(self):
        m = "anthropic.claude-haiku-5-5"
        self.assertEqual(analysis.parse_analysis_settings({"BEDROCK_MODEL_ID": m}).region, "ap-northeast-1")
        self.assertEqual(analysis.parse_analysis_settings({"BEDROCK_MODEL_ID": m, "AWS_REGION": "us-east-1"}).region,
                         "us-east-1")
        s = analysis.parse_analysis_settings({"BEDROCK_MODEL_ID": m, "AWS_REGION": "us-east-1",
                                              "BEDROCK_REGION": "ap-northeast-3"})
        self.assertEqual(s, analysis.AnalysisSettings(m, "ap-northeast-3"))


class BuildInputTest(unittest.TestCase):
    def test_only_days_with_records_and_no_private_fields(self):
        p = agent.build_input(DATA)
        self.assertEqual(p["days_with_records"], 3)
        self.assertEqual([d["day"] for d in p["days"]], ["2026-12-01", "2026-12-03", "2026-12-04"])
        self.assertEqual(p["days"][0]["pollen"], {"樹木": 3, "スギ": 3})
        self.assertEqual(p["days"][0]["temp_c"], 8.5)
        self.assertNotIn("pm2_5", p["days"][0])  # None は渡さない
        text = json.dumps(p, ensure_ascii=False)
        for secret in ("秘密のメモ", "那覇市", "くすりA"):
            self.assertNotIn(secret, text)

    def test_long_symptom_name_is_dropped(self):
        long_name = "あ" * (agent.MAX_SYMPTOM_NAME + 1)
        p = agent.build_input({"days": 1, "daily": [day(1, {long_name: "つらい", "くしゃみ": "少しある"}), day(2, {long_name: "少しある"})]})
        self.assertEqual(p["days_with_records"], 1)
        self.assertEqual(p["days"][0]["levels"], {"くしゃみ": "少しある"})

    def test_null_levels_are_not_passed(self):
        # 値なし（None）は渡さない。全部 None の日は日ごと落とす（「なし」にも置き換えない）
        p = agent.build_input({"days": 2, "daily": [day(1, {"目": None, "鼻": "なし"}), day(2, {"目": None})]})
        self.assertEqual(p["days_with_records"], 1)
        self.assertEqual(p["days"][0]["levels"], {"鼻": "なし"})

    def test_symptom_name_at_limit_is_kept(self):
        name = "あ" * agent.MAX_SYMPTOM_NAME
        p = agent.build_input({"days": 1, "daily": [day(1, {name: "つらい"})]})
        self.assertEqual(p["days"][0]["levels"], {name: "つらい"})


class AnalyzerTest(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.client, self.create = fake_client()
        self.a = analysis.Analyzer(SETTINGS, client=self.client, clock=lambda: self.now[0])

    def test_success_request_shape(self):
        self.assertEqual(ask(self.a, 7, DATA), "傾向です")
        kw = self.create.call_args.kwargs
        self.assertEqual(kw["model"], "jp.anthropic.claude-haiku-5-5")
        self.assertEqual(kw["output_config"], {"effort": "low"})
        for banned in ("temperature", "top_p", "top_k", "thinking"):  # Haiku 5.5 では 400 になるものを送らない
            self.assertNotIn(banned, kw)
        self.assertEqual(kw["messages"][-1]["role"], "user")  # 先読み（prefill）なし
        self.assertEqual(kw["tool_choice"], {"type": "auto"})
        self.assertIn(analysis.DEFAULT_QUESTION, kw["messages"][0]["content"])  # 質問がなければ、傾向を聞く
        self.assertNotIn("秘密のメモ", kw["messages"][0]["content"])

    def test_tool_loop(self):
        both = tool_message(tool_use("read_records", {}, "a"),
                            tool_use("compare_conditions", {"symptom": "ない症状", "conditions": []}, "b"))
        self.create.side_effect = [both, message("答え")]
        events = list(self.a.start(7, agent.Toolbox(DATA), "鼻は？"))
        self.assertEqual(events[-1], {"type": "answer", "text": "答え"})
        self.assertIn({"type": "step", "text": agent.LABELS["read_records"]}, events)
        sent = self.create.call_args.kwargs["messages"]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "user"])
        self.assertIs(sent[1]["content"], both.content)  # 受け取ったまま返す
        results = sent[2]["content"]  # 2つの結果が1つの user メッセージに入る
        self.assertEqual([r["tool_use_id"] for r in results], ["a", "b"])
        self.assertNotIn("is_error", results[0])
        self.assertTrue(results[1]["is_error"])
        self.assertIn("くしゃみ", results[1]["content"])  # ある症状の名前を教えて、直させる
        for secret in ("秘密のメモ", "那覇市", "くすりA"):
            self.assertNotIn(secret, json.dumps(results, ensure_ascii=False))

    def test_rounds_are_limited(self):
        def reply(**kw):
            return message("まとめ") if kw["tool_choice"]["type"] == "none" else tool_message(tool_use("read_records", {}))
        self.create.side_effect = reply
        self.assertEqual(ask(self.a, 7, DATA), "まとめ")
        self.assertEqual(self.create.call_count, analysis.MAX_ROUNDS)

    def test_time_is_limited(self):
        def reply(**kw):
            self.now[0] += 20
            return message("まとめ") if kw["tool_choice"]["type"] == "none" else tool_message(tool_use("read_records", {}))
        self.create.side_effect = reply
        self.assertEqual(ask(self.a, 7, DATA), "まとめ")
        self.assertEqual(self.create.call_count, 4)  # 60秒たったあとの4回目で、まとめさせる
        self.assertEqual(self.create.call_args.kwargs["messages"][-1]["content"][-1]["text"], analysis.LAST_ROUND)

    def test_tools_not_run_when_cut_off(self):
        cut = tool_message(tool_use("read_records", {}))
        cut.stop_reason = "max_tokens"
        self.create.return_value = cut
        with mock.patch.object(agent.Toolbox, "run") as run, self.assertRaises(analysis.AnalysisError):
            ask(self.a, 7, DATA)
        run.assert_not_called()

    def test_tool_failure_is_hidden(self):
        self.create.side_effect = [tool_message(tool_use("weather_before_records", {})), message("答え")]
        with self.assertLogs(analysis.log, "WARNING") as logs:
            ask(self.a, 7, DATA, load_before=mock.Mock(side_effect=RuntimeError("db secret")))
        sent = self.create.call_args.kwargs["messages"][-1]["content"][0]
        self.assertTrue(sent["is_error"])
        self.assertNotIn("db secret", sent["content"] + "".join(logs.output))

    def test_long_question(self):
        with self.assertRaises(analysis.AnalysisError) as e:
            ask(self.a, 7, DATA, "あ" * (analysis.MAX_QUESTION + 1))
        self.assertEqual(e.exception.status, 400)
        self.create.assert_not_called()

    def test_too_few_days(self):
        data = {**DATA, "daily": DATA["daily"][:2]}
        with self.assertRaises(analysis.AnalysisError) as e:
            ask(self.a, 7, data)
        self.assertEqual(e.exception.status, 422)
        self.create.assert_not_called()

    def test_rate_limit_interval_and_daily(self):
        ask(self.a, 7, DATA)
        with self.assertRaises(analysis.AnalysisError) as e:
            ask(self.a, 7, DATA)
        self.assertEqual(e.exception.status, 429)
        ask(self.a, 8, DATA)  # ほかの人は別に数える
        for _ in range(analysis.MAX_PER_DAY - 1):
            self.now[0] += analysis.MIN_INTERVAL_SECONDS
            ask(self.a, 7, DATA)
        self.now[0] += analysis.MIN_INTERVAL_SECONDS
        with self.assertRaises(analysis.AnalysisError):
            ask(self.a, 7, DATA)
        self.now[0] += 24 * 3600
        self.assertEqual(ask(self.a, 7, DATA), "傾向です")

    def test_total_daily_limit_across_users(self):
        a = analysis.Analyzer(analysis.AnalysisSettings(model_id="m", region="r", max_per_day=5, max_total_per_day=3),
                              client=self.client, clock=lambda: self.now[0])
        for user_id in (1, 2, 3):
            ask(a, user_id, DATA)
        with self.assertLogs(analysis.log, "WARNING"), self.assertRaises(analysis.AnalysisError) as e:
            ask(a, 4, DATA)
        self.assertEqual(e.exception.status, 429)
        self.assertIn("これ以上使えません", str(e.exception))
        self.assertEqual(self.create.call_count, 3)
        self.now[0] += 24 * 3600
        self.assertEqual(ask(a, 4, DATA), "傾向です")

    def test_custom_per_user_limit(self):
        a = analysis.Analyzer(analysis.AnalysisSettings(model_id="m", region="r", max_per_day=2),
                              client=self.client, clock=lambda: self.now[0])
        ask(a, 7, DATA)
        self.now[0] += analysis.MIN_INTERVAL_SECONDS
        ask(a, 7, DATA)
        self.now[0] += analysis.MIN_INTERVAL_SECONDS
        with self.assertRaises(analysis.AnalysisError) as e:
            ask(a, 7, DATA)
        self.assertEqual(e.exception.status, 429)

    def test_rejected_calls_do_not_use_total(self):
        a = analysis.Analyzer(analysis.AnalysisSettings(model_id="m", region="r", max_total_per_day=2),
                              client=self.client, clock=lambda: self.now[0])
        ask(a, 7, DATA)
        with self.assertRaises(analysis.AnalysisError):
            ask(a, 7, DATA)  # 間隔で断られた分は、合計に数えない
        ask(a, 8, DATA)

    def test_request_log_line(self):
        with self.assertLogs(analysis.log, "INFO") as logs:
            ask(self.a, 7, DATA)
        self.assertIn("傾向の分析を頼みました", "\n".join(logs.output))

    def test_refusal_checked_before_content(self):
        self.create.return_value = message("ここは読まない", stop_reason="refusal")
        with self.assertRaises(analysis.AnalysisError) as e:
            ask(self.a, 7, DATA)
        self.assertEqual(e.exception.status, 502)
        self.assertNotIn("ここは読まない", str(e.exception))

    def test_max_tokens_is_marked(self):
        self.create.return_value = message("途中", stop_reason="max_tokens")
        self.assertIn("途中までです", ask(self.a, 7, DATA))

    def test_empty_text(self):
        self.create.return_value = message("  ")
        with self.assertRaises(analysis.AnalysisError):
            ask(self.a, 7, DATA)

    def test_errors_are_typed(self):
        cases = [(api_error(anthropic.RateLimitError, 429), 503),
                 (api_error(anthropic.PermissionDeniedError, 403), 502),
                 (anthropic.APIConnectionError(request=httpx.Request("POST", "https://x")), 502)]
        for err, status in cases:
            with self.subTest(type(err).__name__):
                self.now[0] += analysis.MIN_INTERVAL_SECONDS
                self.create.side_effect = err
                with self.assertLogs(analysis.log, "WARNING"), self.assertRaises(analysis.AnalysisError) as e:
                    ask(self.a, 7, DATA)
                self.assertEqual(e.exception.status, status)

    def test_logs_have_no_content(self):
        self.create.side_effect = [tool_message(tool_use("read_records", {"from_day": "2026-12-01"})), message("答えの本文")]
        with self.assertLogs(analysis.log, "INFO") as logs:
            ask(self.a, 7, DATA, "質問の本文")
        text = "\n".join(logs.output)
        for secret in ("答えの本文", "質問の本文", "くしゃみ", "2026-12-01"):
            self.assertNotIn(secret, text)
        self.assertIn("input_tokens=100", text)


class AccessLogTest(unittest.TestCase):
    def test_query_is_hidden(self):
        import logging
        rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                                ("1.2.3.4:5", "GET", "/app/callback?code=SECRET&state=S", "1.1", 303), None)
        web._HideQuery().filter(rec)
        self.assertNotIn("SECRET", rec.getMessage())
        self.assertIn("/app/callback?", rec.getMessage())

    def test_filter_survives_uvicorn_logging_config(self):
        import io
        import logging
        import logging.config
        from uvicorn.config import LOGGING_CONFIG
        web.hide_query_in_access_log()
        web.hide_query_in_access_log()  # 2回呼んでも重ならない
        logging.config.dictConfig(LOGGING_CONFIG)
        lg = logging.getLogger("uvicorn.access")
        self.assertEqual(sum(isinstance(f, web._HideQuery) for f in lg.filters), 1)
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        lg.addHandler(h)
        try:
            lg.info('%s - "%s %s HTTP/%s" %d', "1.2.3.4:5", "GET", "/app/callback?code=SECRET", "1.1", 303)
        finally:
            lg.removeHandler(h)
        self.assertNotIn("SECRET", buf.getvalue())
        self.assertIn("/app/callback?", buf.getvalue())

    def test_short_args_pass_through(self):
        import logging
        rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s", ("x?y",), None)
        self.assertTrue(web._HideQuery().filter(rec))
        self.assertEqual(rec.getMessage(), "x?y")


class HttpTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(web.repository, "consented_user_id", return_value=7)
        p.start()
        self.addCleanup(p.stop)
        self.client, self.create = fake_client()
        self.analyzer = analysis.Analyzer(SETTINGS, client=self.client)

        def decode(token):
            if token != "AT":
                raise ValueError("bad token")
            return {"sub": SUB}
        self.decode = decode
        self.c = self.app(self.analyzer)

    def app(self, analyzer):
        routes = web.routes(S, CS, lambda: FakeConn(), decode=self.decode, analyzer=analyzer)
        return TestClient(Starlette(routes=[Route(p, f, methods=m) for p, m, f in routes]),
                          base_url=ORIGIN, follow_redirects=False)

    def post(self, **kw):
        return self.c.post("/app/api/analysis", params={"period": "30"}, headers={"Origin": ORIGIN}, **kw)

    def test_no_route_without_analyzer(self):
        c = self.app(None)
        c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(c.post("/app/api/analysis", headers={"Origin": ORIGIN}).status_code, 404)
        with mock.patch.object(web, "page_data", return_value={"daily": [], "records": []}):
            self.assertFalse(c.get("/app/api/summary").json()["analysis_enabled"])

    def test_summary_says_enabled(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        with mock.patch.object(web, "page_data", return_value={"daily": [], "records": []}):
            self.assertTrue(self.c.get("/app/api/summary").json()["analysis_enabled"])

    def test_requires_origin_and_session(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.c.post("/app/api/analysis").status_code, 403)
        self.assertEqual(self.c.post("/app/api/analysis", headers={"Origin": "https://evil.example"}).status_code, 403)
        self.c.cookies.clear()
        self.assertEqual(self.post().status_code, 401)
        self.create.assert_not_called()

    def test_bad_period(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.c.post("/app/api/analysis", params={"period": "999"}, headers={"Origin": ORIGIN})
        self.assertEqual(r.status_code, 400)

    def test_success(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        with mock.patch.object(web, "page_data", return_value=DATA) as pd:
            r = self.post()
        self.assertEqual(r.status_code, 200)
        self.assertEqual([json.loads(x) for x in r.text.splitlines()],
                         [{"type": "step", "text": "質問を読んでいます"}, {"type": "answer", "text": "傾向です"}])
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(pd.call_args.args[1:], (7, "30"))

    def test_question_reaches_model(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        with mock.patch.object(web, "page_data", return_value=DATA):
            self.post(json={"question": "雨の翌日は？"})
        self.assertIn("雨の翌日は？", self.create.call_args.kwargs["messages"][0]["content"])

    def test_bad_question(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        for kw in ({"content": b"{"}, {"json": []}, {"json": {"question": 1}}, {"json": {"question": "あ" * 201}},
                   {"content": b"x" * (web.MAX_QUESTION_BODY + 1)}):
            with self.subTest(str(kw)[:30]):
                self.assertEqual(self.post(**kw).status_code, 400)
        self.create.assert_not_called()

    def test_before_uses_signed_in_user(self):
        # AI が引数で別の人を指しても、読むのはログインした人の記録だけ
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.create.side_effect = [tool_message(tool_use("weather_before_records", {"user_id": 99})), message()]
        with mock.patch.object(web, "page_data", return_value=DATA), \
                mock.patch.object(web.before, "weather_before", return_value={"records": []}) as wb:
            self.assertEqual(self.post().status_code, 200)
        self.assertEqual(wb.call_args.kwargs, {"user_id": 7, "days": 5})

    def test_error_after_start_is_a_line(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.create.side_effect = RuntimeError("secret")
        with mock.patch.object(web, "page_data", return_value=DATA):
            r = self.post()
        last = json.loads(r.text.splitlines()[-1])
        self.assertEqual(last["type"], "error")
        self.assertNotIn("secret", r.text)

    def test_analysis_error_status(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        with mock.patch.object(web, "page_data", return_value={**DATA, "daily": []}):
            r = self.post()
        self.assertEqual(r.status_code, 422)

    def test_unexpected_error_hidden(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        with mock.patch.object(web, "page_data", side_effect=RuntimeError("db secret")):
            r = self.post()
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("db secret", r.text)


if __name__ == "__main__":
    unittest.main()
