"""ブラウザで見る記録のページ（web.py）のテスト：設定・CSP・ログインの流れ・API・花粉の付け方。DB と Cognito は偽物に替える。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest tests.test_web
"""
from __future__ import annotations

import json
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


class FakeConn:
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
        self.consented = mock.patch.object(web.repository, "consented_user_id", return_value=7)
        self.consented_mock = self.consented.start()
        self.addCleanup(self.consented.stop)

        def decode(token):
            if token != "AT":
                raise ValueError("bad token")
            return {"sub": SUB}
        self.post = mock.Mock(return_value=(200, json.dumps({"access_token": "AT", "expires_in": 3600}).encode(),
                                            "application/json"))
        self.connect = mock.Mock(side_effect=lambda: FakeConn())
        app = Starlette(routes=[Route(p, f, methods=m)
                                for p, m, f in web.routes(S, CS, self.connect, decode=decode, post=self.post)])
        self.c = TestClient(app, base_url=ORIGIN, follow_redirects=False)

    def login_cookie(self):
        r = self.c.get("/app/login")
        self.assertEqual(r.status_code, 303)
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        self.assertIn(web.LOGIN_COOKIE, r.cookies)
        return state

    def test_page_redirects_without_session(self):
        r = self.c.get("/app")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app/login"))

    def test_page_with_session(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.c.get("/app")
        self.assertEqual(r.status_code, 200)
        self.assertIn("script-src 'sha256-", r.headers["content-security-policy"])
        self.assertEqual(r.headers["x-frame-options"], "DENY")

    def test_bad_token_redirects(self):
        self.c.cookies.set(web.SESSION_COOKIE, "forged")
        self.assertEqual(self.c.get("/app").status_code, 303)

    def test_callback_success_sets_session(self):
        state = self.login_cookie()
        r = self.c.get("/app/callback", params={"code": "CODE", "state": state})
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app"))
        cookies = r.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith(web.SESSION_COOKIE + "="))
        for attr in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=3600"):
            self.assertIn(attr, session)
        self.assertTrue(any(c.startswith(web.LOGIN_COOKIE + '=""') for c in cookies))  # 途中の Cookie は消す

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

    def test_callback_token_failure(self):
        self.post.return_value = (400, b"{}", "")
        state = self.login_cookie()
        self.assertEqual(self.c.get("/app/callback", params={"code": "CODE", "state": state}).status_code, 502)

    def test_callback_not_consented_goes_to_consent(self):
        self.consented_mock.return_value = None
        state = self.login_cookie()
        r = self.c.get("/app/callback", params={"code": "CODE", "state": state})
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app/consent"))
        self.assertTrue(any(c.startswith(web.SESSION_COOKIE + "=AT") for c in r.headers.get_list("set-cookie")))

    def test_callback_token_rejected(self):
        self.post.return_value = (200, b'{"access_token": "other"}', "application/json")
        state = self.login_cookie()
        r = self.c.get("/app/callback", params={"code": "CODE", "state": state})
        self.assertEqual(r.status_code, 502)
        self.assertFalse(any(c.startswith(web.SESSION_COOKIE + "=") and "=\"\"" not in c
                             for c in r.headers.get_list("set-cookie")))

    def test_page_not_consented_goes_to_consent(self):
        self.consented_mock.return_value = None
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        r = self.c.get("/app")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app/consent"))
        self.assertEqual(self.c.get("/app/api/summary").status_code, 401)  # 同意するまで記録は見えない

    def test_consent_get(self):
        self.assertEqual(self.c.get("/app/consent").headers["location"], "/app/login")  # ログインがまだ
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.c.get("/app/consent").headers["location"], "/app")      # 同意済み
        self.consented_mock.return_value = None
        r = self.c.get("/app/consent")
        self.assertEqual(r.status_code, 200)
        self.assertIn('action="/app/consent"', r.text)
        self.assertIn(signup.TERMS_VERSION, r.text)
        self.assertIn(f"form-action 'self' {DOMAIN}", r.headers["content-security-policy"])
        self.assertIn("<h1>利用規約への同意</h1>", r.text)
        self.assertIn('action="/app/logout"', r.text)
        self.assertNotIn("何も登録されません", r.text)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])

    def consent_post(self, data, origin=ORIGIN):
        headers = {"Origin": origin} if origin else {}
        return self.c.post("/app/consent", data=data, headers=headers)

    def test_consent_post_saves(self):
        self.consented_mock.return_value = None
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        self.connect.side_effect = lambda: conn
        with mock.patch.object(web.repository, "ensure_user_for_sub", return_value=9) as ensure, \
                mock.patch.object(web.repository, "add_consent") as add:
            r = self.consent_post({"agree": "yes", "terms_version": signup.TERMS_VERSION})
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app"))
        ensure.assert_called_once_with(conn, SUB)
        add.assert_called_once_with(conn, 9, signup.TERMS_VERSION)
        conn.commit.assert_called_once()

    def test_consent_post_refuses(self):
        self.consented_mock.return_value = None
        ok = {"agree": "yes", "terms_version": signup.TERMS_VERSION}
        with mock.patch.object(web.repository, "add_consent") as add:
            self.assertEqual(self.consent_post(ok).headers["location"], "/app/login")  # ログインがまだ
            self.c.cookies.set(web.SESSION_COOKIE, "AT")
            self.assertEqual(self.consent_post(ok, origin=None).status_code, 403)
            self.assertEqual(self.consent_post(ok, origin="https://evil.example").status_code, 403)
            self.assertEqual(self.consent_post({"terms_version": signup.TERMS_VERSION}).status_code, 400)
            self.assertEqual(self.consent_post({"agree": "yes", "terms_version": "2000-01-01"}).status_code, 409)
            self.assertEqual(self.consent_post({**ok, "x": "a" * 20000}).status_code, 400)
        add.assert_not_called()

    def test_consent_post_db_failure(self):
        self.consented_mock.return_value = None
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        self.connect.side_effect = lambda: conn
        with mock.patch.object(web.repository, "ensure_user_for_sub", side_effect=OSError("db down")), \
                mock.patch.object(web.repository, "add_consent") as add:
            r = self.consent_post({"agree": "yes", "terms_version": signup.TERMS_VERSION})
        self.assertEqual(r.status_code, 503)
        add.assert_not_called()
        conn.commit.assert_not_called()
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])

    def test_db_down_is_503(self):
        self.consented_mock.side_effect = OSError("db down")
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        self.assertEqual(self.c.get("/app").status_code, 503)
        self.assertEqual(self.c.get("/app/consent").status_code, 503)
        self.c.cookies.clear()
        state = self.login_cookie()
        r = self.c.get("/app/callback", params={"code": "CODE", "state": state})
        self.assertEqual(r.status_code, 503)

    def test_consent_get_expired_token(self):
        self.c.cookies.set(web.SESSION_COOKIE, "expired")
        self.assertEqual(self.c.get("/app/consent").headers["location"], "/app/login")

    def test_consent_post_when_already_consented(self):
        self.c.cookies.set(web.SESSION_COOKIE, "AT")
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        self.connect.side_effect = lambda: conn
        with mock.patch.object(web.repository, "ensure_user_for_sub", return_value=7), \
                mock.patch.object(web.repository, "add_consent"):
            r = self.consent_post({"agree": "yes", "terms_version": signup.TERMS_VERSION})
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/app"))  # 2回押しても同じ（ON CONFLICT DO NOTHING）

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


if __name__ == "__main__":
    unittest.main()
