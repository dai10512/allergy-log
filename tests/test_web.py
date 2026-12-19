"""ブラウザで見る記録のページ（web.py）のテスト：設定・CSP・ログインの流れ・API・花粉の付け方。DB と Cognito は偽物に替える。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest tests.test_web
"""
from __future__ import annotations

import json
import re
import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from allergy_log import demo, signup, web
from allergy_log.auth import CognitoSettings
from allergy_log.oauth_dcr import DcrSettings

ORIGIN = "https://d111111abcdef8.cloudfront.net"
DOMAIN = "https://example.auth.ap-northeast-1.amazoncognito.com"
SUB = "11111111-2222-3333-4444-555555555555"
S = web.WebSettings(client_id="webclient123", login_domain=DOMAIN, origin=ORIGIN)
CS = CognitoSettings(issuer="https://cognito-idp.example/pool", client_ids=("claude",), scope="s",
                     resource_url=ORIGIN + "/mcp")
DCR = DcrSettings(public_client_id="pub", login_domain=DOMAIN, issuer=ORIGIN + "/", redirect_uris=(), scope="s")


class FakeConn:  # test_analysis.py でも使う
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def rollback(self):
        pass


class SettingsTest(unittest.TestCase):
    def test_none_without_client_id(self):
        self.assertIsNone(web.parse_web_settings({}, DCR))
        self.assertIsNone(web.parse_web_settings({"COGNITO_WEB_CLIENT_ID": "  "}, None))

    def test_from_dcr(self):
        s = web.parse_web_settings({"COGNITO_WEB_CLIENT_ID": "abc123"}, DCR)
        self.assertEqual(s, web.WebSettings("abc123", DOMAIN, ORIGIN))
        self.assertEqual(s.redirect_uri, ORIGIN + "/app/callback")
        self.assertEqual(s.logout_uri, ORIGIN + "/app/signed-out")

    def test_bad_values_stop(self):
        with self.assertRaises(SystemExit):
            web.parse_web_settings({"COGNITO_WEB_CLIENT_ID": "Bad-ID"}, DCR)
        with self.assertRaises(SystemExit):
            web.parse_web_settings({"COGNITO_WEB_CLIENT_ID": "abc123"}, None)


class PureTest(unittest.TestCase):
    def test_page_csp_hashes(self):
        text, csp = web.page(S)
        self.assertIn("<script>", text)
        self.assertRegex(csp, r"script-src 'sha256-[A-Za-z0-9+/=]+';")
        self.assertRegex(csp, r"style-src 'sha256-[A-Za-z0-9+/=]+';")
        self.assertIn(f"form-action 'self' {DOMAIN}", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn('style="', text)  # CSP でハッシュだけを許すので、属性の style は効かない
        self.assertNotIn("{FAVICON}", text)  # 置き換え忘れがない
        self.assertNotIn("{LOGO}", text)
        self.assertIn(signup.FAVICON, text)
        self.assertIn(signup.LOGO_SVG, text)  # 見出しのロゴ
        self.assertIn('class="brand"', web.message_page("t", "m"))
        self.assertIn("img-src data:", csp)  # タブのアイコン（data: の SVG）

    def test_authorize_and_logout_url(self):
        state, verifier, challenge = web.make_pkce()
        q = parse_qs(urlsplit(web.authorize_url(S, state, challenge)).query)
        self.assertEqual(q["client_id"], ["webclient123"])
        self.assertEqual(q["redirect_uri"], [ORIGIN + "/app/callback"])
        self.assertEqual(q["scope"], ["openid"])
        self.assertEqual(q["code_challenge"], [signup.challenge_of(verifier)])
        self.assertEqual(q["identity_provider"], [signup.IDENTITY_PROVIDER])
        u = urlsplit(web.logout_url(S))
        self.assertEqual(u.path, "/logout")
        self.assertEqual(parse_qs(u.query)["logout_uri"], [ORIGIN + "/app/signed-out"])

    def test_parse_login_cookie(self):
        state, verifier, _ = web.make_pkce()
        self.assertEqual(web.parse_login_cookie(f"{state}.{verifier}"), (state, verifier))
        for bad in (None, "", state, f"{state}.{verifier}.x", f"短い.{verifier}", f"{state}.short"):
            self.assertIsNone(web.parse_login_cookie(bad), bad)

    def test_exchange_code(self):
        post = mock.Mock(return_value=(200, b'{"access_token": "AT", "expires_in": 3600}', "application/json"))
        self.assertEqual(web.exchange_code(S, "C", "V" * 43, post)["access_token"], "AT")
        url, body, _ = post.call_args.args
        self.assertEqual(url, DOMAIN + "/oauth2/token")
        form = parse_qs(body.decode())
        self.assertEqual(form["code_verifier"], ["V" * 43])
        self.assertEqual(form["client_id"], ["webclient123"])
        with self.assertRaises(ValueError):
            web.exchange_code(S, "C", "V" * 43, mock.Mock(return_value=(400, b"{}", "")))
        with self.assertRaises(ValueError):
            web.exchange_code(S, "C", "V" * 43, mock.Mock(return_value=(200, b"{}", "")))

    def test_demo_is_local_only(self):
        self.assertTrue(demo.is_local("postgresql://t:t@127.0.0.1:5432/t"))
        self.assertTrue(demo.is_local("postgresql://t:t@localhost/t"))
        self.assertFalse(demo.is_local("postgresql://t:t@db.example.rds.amazonaws.com/t"))
        self.assertFalse(demo.is_local(""))


class HttpTest(unittest.TestCase):
    def setUp(self):
        repo = web.repository
        self.consented_mock = self.patch(repo, "consented_user_id", return_value=7)
        self.user_mock = self.patch(repo, "user_id_for_cognito_sub", return_value=7)
        self.take_mock = self.patch(repo, "take_pending_consent", return_value=None)
        self.ensure_mock = self.patch(repo, "ensure_user_for_sub", return_value=9)
        self.add_mock = self.patch(repo, "add_consent")
        self.pending_mock = self.patch(repo, "add_pending_consent")

        def decode(token):
            if token != "AT":
                raise ValueError("bad token")
            return {"sub": SUB, "username": "google_123"}
        self.post = mock.Mock(return_value=(200, json.dumps({"access_token": "AT", "expires_in": 3600}).encode(),
                                            "application/json"))
        self.conn = mock.MagicMock()
        self.conn.__enter__.return_value = self.conn
        self.connect = mock.Mock(side_effect=lambda: self.conn)
        self.delete_login = mock.Mock()
        app = Starlette(routes=[Route(p, f, methods=m)
                                for p, m, f in web.routes(S, CS, self.connect, decode=decode, post=self.post,
                                                          delete_login=self.delete_login)])
        self.c = TestClient(app, base_url=ORIGIN, follow_redirects=False)

    def patch(self, target, name, **kw):
        p = mock.patch.object(target, name, **kw)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def login_cookie(self):
        """ログイン（同意なし）を始め、state を返す。"""
        return self._started(self.c.get("/app/login"))[0]

    def signup_cookie(self):
        """新規登録（同意あり）を始め、(state, verifier) を返す。"""
        return self._started(self.c.post("/app/signup", data={"agree": "yes", "terms_version": signup.TERMS_VERSION},
                                         headers={"Origin": ORIGIN}))

    def _started(self, r):
        self.assertEqual(r.status_code, 303)
        self.assertIn(web.LOGIN_COOKIE, r.cookies)
        state, verifier = web.parse_login_cookie(r.cookies[web.LOGIN_COOKIE])
        self.assertEqual(parse_qs(urlsplit(r.headers["location"]).query)["state"], [state])
        return state, verifier

    def callback(self, state):
        return self.c.get("/app/callback", params={"code": "CODE", "state": state})

    def session_set(self, r):
        return any(c.startswith(web.SESSION_COOKIE + "=AT") for c in r.headers.get_list("set-cookie"))

    # ---- ログイン画面（入口） ----

    def test_page_redirects_without_session(self):
        r = self.c.get("/app")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app/welcome"))

    def test_welcome(self):
        r = self.c.get("/app/welcome")
        self.assertEqual(r.status_code, 200)
        self.assertIn('action="/app/login"', r.text)
        self.assertIn('action="/app/signup"', r.text)
        self.assertIn(f"form-action 'self' {DOMAIN}", r.headers["content-security-policy"])  # 転送先の Cognito も許す
        self.assertIn('class="brand"', r.text)  # 片側にロゴの面
        self.assertIn(signup.FAVICON, r.text)
        self.assertIn("img-src data:", r.headers["content-security-policy"])
        self.connect.assert_not_called()  # Cookie がなければ DB を見ない
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.c.get("/app/welcome").headers["location"], "/app")  # ログイン済み

    def test_unregistered_cookie_is_cleared(self):
        self.consented_mock.return_value = None
        self.user_mock.return_value = None  # 退会した直後など
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.c.get("/app")
        self.assertEqual(r.headers["location"], "/app/welcome")
        self.assertTrue(any(c.startswith(web.SESSION_COOKIE + '=""') for c in r.headers.get_list("set-cookie")))

    def test_page_with_session(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.c.get("/app")
        self.assertEqual(r.status_code, 200)
        self.assertIn("script-src 'sha256-", r.headers["content-security-policy"])
        self.assertEqual(r.headers["x-frame-options"], "DENY")

    def test_bad_token_redirects(self):
        self.c.cookies.set(web.SESSION_COOKIE, "forged")
        self.assertEqual(self.c.get("/app").headers["location"], "/app/welcome")

    # ---- 新規登録 ----

    def test_signup_get(self):
        r = self.c.get("/app/signup")
        self.assertEqual(r.status_code, 200)
        self.assertIn('action="/app/signup"', r.text)
        self.assertIn("同意して Google で登録", r.text)
        self.assertIn("何も登録されません", r.text)
        self.assertIn(f"form-action 'self' {DOMAIN}", r.headers["content-security-policy"])
        self.connect.assert_not_called()

    def test_signup_post_saves_pending_then_login(self):
        r = self.c.post("/app/signup", data={"agree": "yes", "terms_version": signup.TERMS_VERSION},
                        headers={"Origin": ORIGIN})
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith(DOMAIN + "/oauth2/authorize?"))
        q = parse_qs(urlsplit(r.headers["location"]).query)
        state, verifier = web.parse_login_cookie(r.cookies[web.LOGIN_COOKIE])
        self.assertEqual(q["state"], [state])
        self.pending_mock.assert_called_once_with(self.conn, signup.challenge_of(verifier), signup.TERMS_VERSION,
                                                  signup.PENDING_MINUTES)
        self.conn.commit.assert_called_once()
        self.ensure_mock.assert_not_called()  # アカウントはまだ作らない（ログインのあと）

    def test_signup_post_refuses(self):
        ok = {"agree": "yes", "terms_version": signup.TERMS_VERSION}
        self.assertEqual(self.c.post("/app/signup", data=ok).status_code, 403)
        self.assertEqual(self.c.post("/app/signup", data=ok, headers={"Origin": "https://evil.example"}).status_code, 403)
        h = {"Origin": ORIGIN}
        self.assertEqual(self.c.post("/app/signup", data={"terms_version": signup.TERMS_VERSION}, headers=h).status_code, 400)
        self.assertEqual(self.c.post("/app/signup", data={**ok, "terms_version": "2000-01-01"}, headers=h).status_code, 400)
        self.assertEqual(self.c.post("/app/signup", data={**ok, "x": "a" * 20000}, headers=h).status_code, 400)
        self.pending_mock.assert_not_called()

    def test_signup_post_db_failure(self):
        self.pending_mock.side_effect = OSError("db down")
        r = self.c.post("/app/signup", data={"agree": "yes", "terms_version": signup.TERMS_VERSION},
                        headers={"Origin": ORIGIN})
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(web.LOGIN_COOKIE, r.cookies)

    def test_signup_then_callback_registers(self):
        self.consented_mock.return_value = None
        state, verifier = self.signup_cookie()
        self.take_mock.return_value = signup.TERMS_VERSION  # 新規登録の同意と結び付く
        r = self.callback(state)
        self.take_mock.assert_called_once_with(self.conn, signup.challenge_of(verifier), signup.PENDING_MINUTES)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app"))
        self.assertTrue(self.session_set(r))
        self.ensure_mock.assert_called_once_with(self.conn, SUB)
        self.add_mock.assert_called_once_with(self.conn, 9, signup.TERMS_VERSION)
        self.delete_login.assert_not_called()

    # ---- ログイン ----

    def test_callback_success_sets_session(self):
        state = self.login_cookie()
        r = self.callback(state)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app"))
        cookies = r.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith(web.SESSION_COOKIE + "="))
        for attr in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=3600"):
            self.assertIn(attr, session)
        self.assertTrue(any(c.startswith(web.LOGIN_COOKIE + '=""') for c in cookies))  # 途中の Cookie は消す
        self.ensure_mock.assert_not_called()

    def test_callback_unregistered_is_refused_and_deleted(self):
        self.consented_mock.return_value = None
        self.user_mock.return_value = None
        state = self.login_cookie()  # 新規登録を通らずにログインした
        r = self.callback(state)
        self.assertEqual(r.status_code, 403)
        self.assertIn("まだ登録されていません", r.text)
        self.assertIn('href="/app/signup"', r.text)
        self.assertFalse(self.session_set(r))
        self.delete_login.assert_called_once_with("google_123")  # 同意していない人のメールを Cognito に残さない
        self.ensure_mock.assert_not_called()
        self.add_mock.assert_not_called()

    def test_callback_reconsent(self):
        self.consented_mock.return_value = None  # 登録済みだが、前の版にしか同意していない
        state = self.login_cookie()
        r = self.callback(state)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app/consent"))
        self.assertTrue(self.session_set(r))
        self.delete_login.assert_not_called()

    def test_callback_state_mismatch(self):
        self.login_cookie()
        r = self.c.get("/app/callback", params={"code": "CODE", "state": "x" * 32})
        self.assertEqual(r.status_code, 400)
        self.post.assert_not_called()

    def test_callback_without_login_cookie(self):
        r = self.c.get("/app/callback", params={"code": "CODE", "state": "x" * 32})
        self.assertEqual(r.status_code, 400)

    def test_callback_error_from_cognito(self):
        state = self.login_cookie()
        r = self.c.get("/app/callback", params={"error": "access_denied", "state": state})
        self.assertEqual(r.status_code, 400)
        self.assertIn('href="/app/welcome"', r.text)  # 新規登録の途中でも選び直せるよう、入口へ戻す

    def test_callback_token_failure(self):
        self.post.return_value = (400, b"{}", "")
        state = self.login_cookie()
        self.assertEqual(self.callback(state).status_code, 502)

    def test_callback_token_rejected(self):
        self.post.return_value = (200, b'{"access_token": "other"}', "application/json")
        state = self.login_cookie()
        r = self.callback(state)
        self.assertEqual(r.status_code, 502)
        self.assertFalse(any(c.startswith(web.SESSION_COOKIE + "=") and "=\"\"" not in c
                             for c in r.headers.get_list("set-cookie")))
        self.delete_login.assert_not_called()

    # ---- 規約への同意（改めたあとの、同意のし直し） ----

    def test_page_reconsent_goes_to_consent(self):
        self.consented_mock.return_value = None
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.c.get("/app")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app/consent"))
        self.assertEqual(self.c.get("/app/api/summary").status_code, 401)  # 同意し直すまで記録は見えない

    def test_consent_get(self):
        self.assertEqual(self.c.get("/app/consent").headers["location"], "/app/welcome")  # ログインがまだ
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.c.get("/app/consent").headers["location"], "/app")      # 同意済み
        self.consented_mock.return_value = None
        r = self.c.get("/app/consent")
        self.assertEqual(r.status_code, 200)
        self.assertIn('action="/app/consent"', r.text)
        self.assertIn(signup.TERMS_VERSION, r.text)
        self.assertIn(f"form-action 'self' {DOMAIN}", r.headers["content-security-policy"])
        self.assertIn("<h1>利用規約が新しくなりました</h1>", r.text)
        self.assertIn('action="/app/logout"', r.text)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.user_mock.return_value = None  # 未登録の人には出さない
        self.assertEqual(self.c.get("/app/consent").headers["location"], "/app/welcome")

    def consent_post(self, data, origin=ORIGIN):
        headers = {"Origin": origin} if origin else {}
        return self.c.post("/app/consent", data=data, headers=headers)

    def test_consent_post_saves(self):
        self.consented_mock.return_value = None
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.consent_post({"agree": "yes", "terms_version": signup.TERMS_VERSION})
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app"))
        self.add_mock.assert_called_once_with(self.conn, 7, signup.TERMS_VERSION)
        self.ensure_mock.assert_not_called()  # ここではアカウントを作らない
        self.conn.commit.assert_called_once()

    def test_consent_post_unregistered_does_not_create(self):
        self.consented_mock.return_value = None
        self.user_mock.return_value = None
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.consent_post({"agree": "yes", "terms_version": signup.TERMS_VERSION})
        self.assertEqual(r.headers["location"], "/app/welcome")
        self.ensure_mock.assert_not_called()
        self.add_mock.assert_not_called()

    def test_consent_post_refuses(self):
        self.consented_mock.return_value = None
        ok = {"agree": "yes", "terms_version": signup.TERMS_VERSION}
        self.assertEqual(self.consent_post(ok).headers["location"], "/app/welcome")  # ログインがまだ
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.consent_post(ok, origin=None).status_code, 403)
        self.assertEqual(self.consent_post(ok, origin="https://evil.example").status_code, 403)
        self.assertEqual(self.consent_post({"terms_version": signup.TERMS_VERSION}).status_code, 400)
        self.assertEqual(self.consent_post({"agree": "yes", "terms_version": "2000-01-01"}).status_code, 400)
        self.assertEqual(self.consent_post({**ok, "x": "a" * 20000}).status_code, 400)
        self.add_mock.assert_not_called()

    def test_consent_post_db_failure(self):
        self.consented_mock.return_value = None
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.user_mock.side_effect = OSError("db down")
        r = self.consent_post({"agree": "yes", "terms_version": signup.TERMS_VERSION})
        self.assertEqual(r.status_code, 503)
        self.add_mock.assert_not_called()
        self.conn.commit.assert_not_called()
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])

    def test_db_down_is_503(self):
        self.consented_mock.side_effect = OSError("db down")
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.c.get("/app").status_code, 503)
        self.assertEqual(self.c.get("/app/consent").status_code, 503)
        self.c.cookies.clear()
        state = self.login_cookie()
        self.assertEqual(self.callback(state).status_code, 503)
        self.delete_login.assert_not_called()  # DB が落ちていても、消さない

    def test_callback_db_failure_does_not_delete(self):
        state = self.login_cookie()
        self.take_mock.side_effect = OSError("db down")
        r = self.callback(state)
        self.assertEqual(r.status_code, 503)
        self.assertFalse(self.session_set(r))
        self.delete_login.assert_not_called()

    def test_consent_get_expired_token(self):
        self.c.cookies.set(web.SESSION_COOKIE, "expired")
        self.assertEqual(self.c.get("/app/consent").headers["location"], "/app/welcome")

    def test_logout_checks_origin(self):
        self.assertEqual(self.c.post("/app/logout").status_code, 403)
        self.assertEqual(self.c.post("/app/logout", headers={"Origin": "https://evil.example"}).status_code, 403)
        r = self.c.post("/app/logout", headers={"Origin": ORIGIN})
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith(DOMAIN + "/logout?"))
        self.assertTrue(any(c.startswith(web.SESSION_COOKIE + '=""') for c in r.headers.get_list("set-cookie")))

    def test_signed_out(self):
        self.assertEqual(self.c.get("/app/signed-out").status_code, 200)

    def test_api_requires_session(self):
        self.assertEqual(self.c.get("/app/api/summary").status_code, 401)

    def test_api_bad_period(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.c.get("/app/api/summary", params={"period": "999"}).status_code, 400)

    def test_api_returns_data(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        with mock.patch.object(web, "page_data", return_value={"daily": [], "records": [],
                                                               "at": datetime(2026, 12, 19, 9)}) as pd:
            r = self.c.get("/app/api/summary", params={"period": "30"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(r.json()["records"], [])
        self.assertEqual(pd.call_args.args[1:], (7, "30"))

    def test_api_db_failure(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        with mock.patch.object(web, "page_data", side_effect=RuntimeError("db down")):
            r = self.c.get("/app/api/summary")
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("db down", r.text)


class HtmlMarkupTest(unittest.TestCase):
    def test_period_buttons_start_with_aria_pressed(self):
        text = web.HTML.read_text(encoding="utf-8")
        self.assertIn('<button data-period="month" aria-pressed="true">', text)
        for p in ("14", "30", "90"):
            self.assertIn(f'<button data-period="{p}" aria-pressed="false">', text)
        self.assertNotIn("e.message", text)

    def test_onboarding_elements_and_single_script_style(self):
        text = web.HTML.read_text(encoding="utf-8")
        self.assertIn("はじめの一歩", text)
        self.assertIn('id="start-card"', text)
        self.assertIn('id="home-note"', text)
        self.assertIn("住まいが未登録のため、天気が付きません", text)
        self.assertEqual(text.count("<script>"), 1)
        self.assertEqual(text.count("<style>"), 1)
        self.assertNotIn("onclick", text)
        self.assertNotIn("javascript:", text)


class PageDataTest(unittest.TestCase):
    D1, D2 = date(2026, 12, 18), date(2026, 12, 19)

    def conn_with(self, records):
        conn = mock.MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.execute.return_value.fetchall.return_value = records
        return conn

    def run_page_data(self, records, by_day=None, pollen_error=False):
        conn = self.conn_with(records)
        home = SimpleNamespace(id=1, name="沖縄県浦添市")
        summ = {"daily": [{"day": self.D1}, {"day": self.D2}], "recent": [1]}
        with mock.patch.object(web, "summary", return_value=summ), \
                mock.patch.object(web.repository, "user_area", return_value=home), \
                mock.patch.object(web.repository, "pollen_by_day",
                                  side_effect=RuntimeError("no table") if pollen_error else None,
                                  return_value=by_day or {}):
            return web.page_data(conn, 7, "30"), conn

    def test_has_any_record(self):
        data, _ = self.run_page_data([{"area_id": None, "day": self.D1}])
        self.assertTrue(data["has_any_record"])
        for found in (False, True):  # 期間の中は0件。全期間では？
            conn = self.conn_with([])
            conn.cursor.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = {"found": found}
            summ = {"daily": [{"day": self.D1}], "recent": []}
            with mock.patch.object(web, "summary", return_value=summ), \
                    mock.patch.object(web.repository, "user_area", return_value=None), \
                    mock.patch.object(web.repository, "pollen_by_day", return_value={}):
                data = web.page_data(conn, 7, "30")
            self.assertEqual(data["has_any_record"], found)
            self.assertIsNone(data["home_area"])

    def test_records_and_pollen(self):
        rows = [{"area_id": 2, "day": self.D2}, {"area_id": None, "day": self.D1}]
        grass = [{"kind": "type", "code": "GRASS", "display_name": "イネ科", "upi": 3}]
        data, _ = self.run_page_data(rows, {(1, self.D1): grass, (2, self.D2): grass})
        self.assertNotIn("recent", data)
        self.assertEqual(data["home_area"], "沖縄県浦添市")
        self.assertFalse(data["records_truncated"])
        self.assertEqual(data["daily"][0]["pollen"], {"types": {"イネ科": 3}})
        self.assertNotIn("pollen", data["daily"][1])
        self.assertEqual(data["records"][0]["pollen"], {"types": {"イネ科": 3}})
        self.assertNotIn("pollen", data["records"][1])
        self.assertIn("pollen_source", data)

    def test_no_pollen_no_source(self):
        data, _ = self.run_page_data([{"area_id": 2, "day": self.D2}])
        self.assertNotIn("pollen_source", data)

    def test_pollen_failure_is_quiet(self):
        with self.assertLogs("allergy_log.web", "WARNING"):
            data, conn = self.run_page_data([{"area_id": 2, "day": self.D2}], pollen_error=True)
        conn.rollback.assert_called_once()
        self.assertEqual(len(data["records"]), 1)
        self.assertNotIn("pollen_source", data)

    def test_truncated(self):
        rows = [{"area_id": None, "day": self.D2}] * (web.RECORDS_LIMIT + 1)
        data, conn = self.run_page_data(rows)
        self.assertTrue(data["records_truncated"])
        self.assertEqual(len(data["records"]), web.RECORDS_LIMIT)
        params = conn.cursor.return_value.__enter__.return_value.execute.call_args.args[1]
        self.assertEqual(params, {"user_id": 7, "start": self.D1, "limit": web.RECORDS_LIMIT + 1})


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(web.demo_app(), follow_redirects=False)

    def test_demo_page_without_login(self):
        r = self.c.get("/demo")
        self.assertEqual(r.status_code, 200)
        self.assertIn("デモ（作り物のデータ）", r.text)
        self.assertIn("/demo/api/summary", r.text)
        self.assertNotIn("/app/api/summary", r.text)
        self.assertNotIn("/app/logout", r.text)
        self.assertIn(web.SIGNUP_PATH, r.text)
        self.assertIn("form-action 'none'", r.headers["content-security-policy"])

    def test_demo_csp_hashes_match(self):
        text, csp = web.page(None, demo=True)
        for tag in ("script", "style"):
            body = re.findall(rf"<{tag}>(.*?)</{tag}>", text, re.S)
            self.assertEqual(len(body), 1)
            self.assertIn(web._sha256(body[0]), csp)

    def test_real_page_has_no_demo_band(self):
        text, _ = web.page(S)
        self.assertNotIn("デモ（作り物のデータ）", text)
        self.assertIn("/app/api/summary", text)

    def test_demo_api_shape(self):
        for period in web.PERIODS:
            r = self.c.get("/demo/api/summary", params={"period": period})
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertFalse(data["analysis_enabled"])
            self.assertTrue(data["has_any_record"])
            self.assertTrue(data["home_area"])
            self.assertEqual(len(data["daily"]), data["days"])
            self.assertTrue(data["records"])
            self.assertEqual({"day", "levels", "at7_temperature", "at7_beaufort", "pollen"} - set(data["daily"][0]), set())
            self.assertEqual({"id", "recorded_at", "levels", "max_level", "weather_text", "wind_dir_16", "pollen"}
                             - set(data["records"][0]), set())
            self.assertTrue(set(data["records"][0]["levels"].values()) <= {"なし", "少しある", "つらい"})

    def test_demo_api_is_fixed_and_period_checked(self):
        a = self.c.get("/demo/api/summary?period=30").json()
        self.assertEqual(a, self.c.get("/demo/api/summary?period=30").json())
        self.assertLess(len(self.c.get("/demo/api/summary?period=14").json()["daily"]), len(a["daily"]))
        self.assertEqual(self.c.get("/demo/api/summary?period=1").status_code, 400)

    def test_real_api_still_requires_login(self):
        app = Starlette(routes=[Route(p, f, methods=m)
                                for p, m, f in web.routes(S, CS, mock.Mock(), decode=mock.Mock(side_effect=ValueError))])
        r = TestClient(app, base_url=ORIGIN, follow_redirects=False).get("/app/api/summary")
        self.assertEqual(r.status_code, 401)

    def test_demo_and_real_routes_coexist(self):
        # 本番と同じく、本物のページのルートと /demo を1つのアプリに載せる
        app = Starlette(routes=[Route(p, f, methods=m) for p, m, f in
                                web.routes(S, CS, mock.Mock(), decode=mock.Mock(side_effect=ValueError)) + web.demo_routes()])
        c = TestClient(app, base_url=ORIGIN, follow_redirects=False)
        self.assertEqual(c.get("/demo").status_code, 200)
        self.assertEqual(c.get("/app/api/summary").status_code, 401)

    def test_demo_summary_follows_now(self):
        from datetime import datetime, timedelta
        morning = datetime(2026, 12, 19, 6, 30, tzinfo=demo.TZ)
        night = datetime(2026, 12, 19, 23, 30, tzinfo=demo.TZ)
        a = json.loads(demo.demo_summary("14", morning))
        b = json.loads(demo.demo_summary("14", night))
        c = json.loads(demo.demo_summary("14", night + timedelta(days=1)))
        self.assertEqual(a["daily"][-1]["day"], "2026-12-19")
        self.assertEqual(c["daily"][-1]["day"], "2026-12-20")
        # 今日の記録は、その時刻より前の分だけ。夜のほうが朝より少なくはならない
        today_a = [r for r in a["records"] if r["day"] == "2026-12-19"]
        today_b = [r for r in b["records"] if r["day"] == "2026-12-19"]
        self.assertEqual(today_a, [])  # 記録は7時から
        self.assertGreaterEqual(len(today_b), len(today_a))

    def test_demo_summary_rejects_bad_period(self):
        for bad in ("abc", "0", "-1", "7"):
            with self.assertRaises(ValueError):
                demo.demo_summary(bad)

    def test_real_page_has_no_placeholders(self):
        text, _ = web.page(S)
        for ph in ("{LOGOUT}", "{DEMO_BAND}", "{FAVICON}", "{LOGO}"):
            self.assertNotIn(ph, text)
        self.assertIn(web.LOGOUT_PATH, text)

    def test_page_requires_settings_unless_demo(self):
        with self.assertRaises(ValueError):
            web.page(None)


if __name__ == "__main__":
    unittest.main()
