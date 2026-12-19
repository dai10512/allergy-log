"""ログインの入口（signup.py）のテスト：同意画面・トークンの中継・新しい人の登録。DB と Cognito は偽物に替える。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest tests.test_signup
"""
from __future__ import annotations

import json
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from allergy_log import mcp_server, signup
from allergy_log.auth import CognitoTokenVerifier
from allergy_log.mcp_server import auth_settings, create_server, transport_security
from tests.test_oauth_dcr import CALLBACK, DOMAIN, PUBLIC, SCOPE, settings

ORIGIN = "https://d111111abcdef8.cloudfront.net"
VERIFIER = "v" * 43
CHALLENGE = signup.challenge_of(VERIFIER)
SUB = "11111111-2222-3333-4444-555555555555"
PARAMS = {"response_type": "code", "client_id": PUBLIC, "redirect_uri": CALLBACK, "state": "st<>\"x",
          "code_challenge": CHALLENGE, "code_challenge_method": "S256", "scope": f"openid {SCOPE}",
          "resource": ORIGIN + "/mcp"}


class FakeConn:
    def __init__(self):
        self.commits = self.rollbacks = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class PureTest(unittest.TestCase):
    def setUp(self):
        self.d = settings()[1]

    def test_challenge_rfc7636_example(self):
        self.assertEqual(signup.challenge_of("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
                         "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")

    def test_check_authorize(self):
        out = signup.check_authorize({**PARAMS, "identity_provider": "COGNITO", "agree": "yes", "login_hint": "x"}, self.d)
        self.assertNotIn("identity_provider", out)  # こちらで Google に決める
        self.assertEqual(out, PARAMS)  # 決まった名前のほかは捨てる
        self.assertEqual(out["state"], PARAMS["state"])
        url = signup.cognito_authorize_url(out, self.d)
        self.assertTrue(url.startswith(f"{DOMAIN}/oauth2/authorize?"))
        q = parse_qs(urlsplit(url).query)
        self.assertEqual(q["identity_provider"], ["Google"])
        self.assertEqual(q["redirect_uri"], [CALLBACK])

    def test_check_authorize_bad(self):
        for over in ({"response_type": "token"}, {"client_id": "other"}, {"redirect_uri": "https://evil.example/cb"},
                     {"code_challenge_method": "plain"}, {"code_challenge": "short"}, {"scope": "openid aws.cognito.signin.user.admin"}):
            with self.subTest(over=over), self.assertRaises(ValueError):
                signup.check_authorize({**PARAMS, **over}, self.d)
        p = dict(PARAMS)
        del p["code_challenge"]
        with self.assertRaises(ValueError):
            signup.check_authorize(p, self.d)

    def test_parse_form(self):
        self.assertEqual(signup.parse_form(b"a=1&b="), {"a": "1", "b": ""})
        for raw in (b"a=1&a=2", b"a=" + b"x" * 3000, b"&".join(f"k{i}=1".encode() for i in range(30))):
            with self.subTest(raw=raw[:20]), self.assertRaises(ValueError):
                signup.parse_form(raw)

    def test_consent_page_escapes(self):
        page = signup.consent_page(PARAMS)
        self.assertIn("st&lt;&gt;&quot;x", page)
        self.assertNotIn('st<>"x', page)
        self.assertIn(signup.TERMS_VERSION, page)

    def test_consent_page_two_sections_only_for_claude_entry(self):
        two = signup.consent_page(PARAMS, login_section=True)
        self.assertIn("登録済みの方", two)
        self.assertIn("はじめての方", two)
        self.assertIn('name="mode" value="login"', two)
        self.assertEqual(two.count("<form"), 2)
        self.assertIn("同意して Google でログイン", two)
        self.assertLess(two.index("登録済みの方"), two.index("はじめての方"))
        self.assertNotIn("style=", two.split("</style>", 1)[1])
        self.assertNotIn("onclick", two)
        # 記録のページ（/app/consent など）は、これまでどおり1つのフォームだけ
        one = signup.consent_page({}, action="/app/consent", button="同意して続ける")
        for text in ("登録済みの方", "はじめての方", 'name="mode"'):
            self.assertNotIn(text, one)
        self.assertEqual(one.count("<form"), 1)
        self.assertIn('action="/app/consent"', one)
        self.assertIn('name="agree"', one)

    def test_document_pages(self):
        for name in ("terms", "privacy"):
            page = signup.document_page(name)
            self.assertIn(signup.TERMS_VERSION, page)
            self.assertNotIn("{TERMS_VERSION}", page)
            self.assertIn('class="top"', page)  # 文書の画面は、上に小さくロゴ
            self.assertNotIn('class="brand"', page)

    def test_accessibility_marks(self):
        for page in (signup.consent_page(PARAMS, error="x"), signup.error_page("x"), signup.document_page("terms")):
            self.assertIn('<meta name="color-scheme" content="light dark">', page)
        self.assertIn('class="err" role="alert"', signup.consent_page(PARAMS, error="x"))
        self.assertIn('class="err" role="alert"', signup.error_page("x"))
        self.assertIn('<a class="top" href="/app/welcome">', signup.document_page("terms"))
        self.assertIn("a:focus-visible", signup._STYLE)

    def test_brand_pages(self):
        for page in (signup.consent_page(PARAMS), signup.error_page("x")):
            self.assertIn('class="brand"', page)  # 片側にロゴの面
            self.assertIn(signup.LOGO_SVG, page)
            self.assertIn(f'<link rel="icon" href="{signup.FAVICON}">', page)


class CompleteLoginTest(unittest.TestCase):
    def run_login(self, consented, pending, challenge=CHALLENGE):
        conn = FakeConn()
        with mock.patch("allergy_log.repository.consented_user_id", return_value=consented), \
             mock.patch("allergy_log.repository.take_pending_consent", return_value=pending) as take, \
             mock.patch("allergy_log.repository.ensure_user_for_sub", return_value=7) as ensure, \
             mock.patch("allergy_log.repository.add_consent") as add:
            ok = signup.complete_login(conn, SUB, challenge)
        return ok, conn, take, ensure, add

    def test_new_user_with_consent(self):
        ok, conn, take, ensure, add = self.run_login(None, signup.TERMS_VERSION)
        self.assertTrue(ok)
        take.assert_called_once_with(conn, CHALLENGE, signup.PENDING_MINUTES)
        ensure.assert_called_once_with(conn, SUB)
        add.assert_called_once_with(conn, 7, signup.TERMS_VERSION)
        self.assertEqual(conn.commits, 1)

    def test_new_user_without_consent(self):
        for pending, challenge in ((None, CHALLENGE), ("2000-01-01", CHALLENGE), (None, None)):
            with self.subTest(pending=pending, challenge=challenge):
                ok, conn, _, ensure, add = self.run_login(None, pending, challenge)
                self.assertFalse(ok)
                ensure.assert_not_called()
                add.assert_not_called()
                self.assertEqual((conn.commits, conn.rollbacks), (0, 1))

    def test_known_user(self):
        ok, conn, take, ensure, _ = self.run_login(3, None)
        self.assertTrue(ok)
        take.assert_called_once()  # 残っていた同意は片付ける
        ensure.assert_not_called()


class AccountStateTest(unittest.TestCase):
    def state(self, consented, user_id):
        with mock.patch("allergy_log.repository.consented_user_id", return_value=consented), \
             mock.patch("allergy_log.repository.user_id_for_cognito_sub", return_value=user_id):
            return signup.account_state(FakeConn(), SUB)

    def test_states(self):
        self.assertEqual(self.state(3, 3), signup.OK)
        self.assertEqual(self.state(None, 3), signup.RECONSENT)       # 前の版にしか同意していない
        self.assertEqual(self.state(None, None), signup.UNREGISTERED)  # 未登録・退会済み

    def test_finish_login(self):
        conn = FakeConn()
        with mock.patch.object(signup, "complete_login", return_value=True):
            self.assertEqual(signup.finish_login(conn, SUB, CHALLENGE), signup.OK)
        with mock.patch.object(signup, "complete_login", return_value=False), \
             mock.patch.object(signup, "account_state", return_value=signup.UNREGISTERED) as state:
            self.assertEqual(signup.finish_login(conn, SUB, None), signup.UNREGISTERED)
        state.assert_called_once_with(conn, SUB, signup.TERMS_VERSION)

    def test_delete_unregistered_login(self):
        delete = mock.Mock()
        signup.delete_unregistered_login(delete, {"username": "google_1", "sub": SUB})
        delete.assert_called_once_with("google_1")
        with self.assertLogs("allergy_log.signup", "WARNING") as logs:
            signup.delete_unregistered_login(None, {"username": "google_1"})       # 消す仕組みがない
            signup.delete_unregistered_login(delete, {"sub": SUB})                   # username がない
            signup.delete_unregistered_login(mock.Mock(side_effect=OSError("x")), {"username": "google_1"})
        self.assertEqual(len(logs.output), 3)
        self.assertFalse(any("google_1" in line for line in logs.output))  # username はログに出さない
        delete.assert_called_once()


class HttpBase(unittest.TestCase):
    def setUp(self):
        cs, self.d = settings()
        self.conn = FakeConn()
        self.post = mock.Mock(return_value=(200, json.dumps({"access_token": "AT", "refresh_token": "RT",
                                                             "id_token": "IT"}).encode(), "application/json"))
        verifier = CognitoTokenVerifier(cs, lambda _: None, signing_key=lambda _: None)
        verifier.decode = mock.Mock(return_value={"sub": SUB, "username": "google_123"})
        self.delete_login = mock.Mock()
        patches = [mock.patch("allergy_log.mcp_server._connect", return_value=self.conn),
                   mock.patch.object(signup, "post_cognito", self.post)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        server = create_server(auth=auth_settings(cs, self.d), token_verifier=verifier, dcr=self.d,
                               delete_login=self.delete_login)
        app = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                         transport_security=transport_security(8766, cs.resource_url))
        self.c = TestClient(app, base_url=ORIGIN, follow_redirects=False)

    def token(self, **form):
        return self.c.post("/token", data={"grant_type": "authorization_code", "code": "c", "client_id": PUBLIC,
                                           "redirect_uri": CALLBACK, "code_verifier": VERIFIER, **form})


class HttpTest(HttpBase):
    def test_authorize_get(self):
        r = self.c.get("/authorize", params=PARAMS)
        self.assertEqual(r.status_code, 200)
        self.assertIn("同意して Google でログイン", r.text)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertIn("img-src data:", r.headers["content-security-policy"])  # タブのアイコン
        self.assertEqual(r.headers["referrer-policy"], "same-origin")  # no-referrer だと POST の Origin が null になる
        bad = self.c.get("/authorize", params={**PARAMS, "redirect_uri": "https://evil.example/cb"})
        self.assertEqual(bad.status_code, 400)
        self.assertNotIn("location", bad.headers)

    def test_authorize_post(self):
        form = {**PARAMS, "agree": "yes", "terms_version": signup.TERMS_VERSION}
        with mock.patch("allergy_log.repository.add_pending_consent") as add:
            r = self.c.post("/authorize", data=form, headers={"origin": ORIGIN})
            self.assertEqual(r.status_code, 303)
            q = parse_qs(urlsplit(r.headers["location"]).query)
            self.assertEqual(q["identity_provider"], ["Google"])
            self.assertEqual(q["state"], [PARAMS["state"]])
            self.assertNotIn("agree", q)
            add.assert_called_once_with(self.conn, CHALLENGE, signup.TERMS_VERSION, signup.PENDING_MINUTES)

            add.reset_mock()
            for over, headers, status in (({"agree": ""}, {}, 400), ({"terms_version": "old"}, {}, 400),
                                          ({}, {"origin": "https://evil.example"}, 403), ({}, {"origin": "null"}, 403),
                                          ({}, {"sec-fetch-site": "cross-site"}, 403),
                                          ({"client_id": "x"}, {}, 400)):
                with self.subTest(over=over, headers=headers):
                    self.assertEqual(self.c.post("/authorize", data={**form, **over}, headers=headers).status_code, status)
            add.assert_not_called()

    def test_authorize_get_has_two_sections(self):
        r = self.c.get("/authorize", params=PARAMS)
        self.assertIn("登録済みの方", r.text)
        self.assertIn("はじめての方", r.text)
        self.assertIn('name="mode" value="login"', r.text)

    def test_authorize_post_login_mode(self):
        form = {**PARAMS, "mode": "login"}  # agree・terms_version なし
        with mock.patch("allergy_log.repository.add_pending_consent") as add:
            r = self.c.post("/authorize", data=form, headers={"origin": ORIGIN})
            self.assertEqual(r.status_code, 303)
            q = parse_qs(urlsplit(r.headers["location"]).query)
            self.assertEqual(q["identity_provider"], ["Google"])
            self.assertEqual(q["state"], [PARAMS["state"]])
            self.assertNotIn("mode", q)
            for headers, status in (({"origin": "https://evil.example"}, 403), ({"origin": "null"}, 403),
                                    ({"sec-fetch-site": "cross-site"}, 403)):
                with self.subTest(headers=headers):
                    self.assertEqual(self.c.post("/authorize", data=form, headers=headers).status_code, status)
            self.assertEqual(self.c.post("/authorize", data={**form, "client_id": "x"},
                                         headers={"origin": ORIGIN}).status_code, 400)  # check_authorize も効く
            add.assert_not_called()
        self.assertEqual(self.conn.commits, 0)

    def test_token_registers(self):
        with mock.patch.object(signup, "finish_login", return_value=signup.OK) as done:
            r = self.token()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["access_token"], "AT")
        self.assertEqual(r.headers["cache-control"], "no-store")
        done.assert_called_once_with(self.conn, SUB, CHALLENGE)
        self.delete_login.assert_not_called()
        url, body, _ = self.post.call_args.args
        self.assertEqual(url, f"{DOMAIN}/oauth2/token")
        self.assertIn(b"code_verifier=" + VERIFIER.encode(), body)  # 本文はそのまま渡す

    def test_token_refused_and_revoked(self):
        with mock.patch.object(signup, "finish_login", return_value=signup.RECONSENT):
            r = self.token()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"], "invalid_grant")
        self.assertNotIn("AT", r.text)
        url, body, _ = self.post.call_args.args
        self.assertEqual(url, f"{DOMAIN}/oauth2/revoke")
        self.assertEqual(parse_qs(body.decode()), {"token": ["RT"], "client_id": [PUBLIC]})
        self.delete_login.assert_not_called()  # 登録済みの人の Cognito のユーザーは消さない

    def test_token_unregistered_deletes_login(self):
        with mock.patch.object(signup, "finish_login", return_value=signup.UNREGISTERED):
            r = self.token()
        self.assertEqual(r.json()["error"], "invalid_grant")
        self.delete_login.assert_called_once_with("google_123")  # 同意していない人のメールを Cognito に残さない
        self.assertEqual(self.post.call_args.args[0], f"{DOMAIN}/oauth2/revoke")

    def test_token_db_failure_does_not_delete(self):
        with mock.patch.object(signup, "finish_login", side_effect=OSError("db down")):
            r = self.token()
        self.assertEqual((r.status_code, r.json()["error"]), (503, "temporarily_unavailable"))
        self.assertNotIn("AT", r.text)
        self.assertEqual(self.post.call_args.args[0], f"{DOMAIN}/oauth2/revoke")  # 渡さないトークンは取り消す
        self.delete_login.assert_not_called()  # DB が落ちても、消さない

    def test_refresh_unregistered_keeps_login(self):
        with mock.patch.object(signup, "account_state", return_value=signup.UNREGISTERED):
            self.assertEqual(self.token(grant_type="refresh_token", refresh_token="RT").json()["error"], "invalid_grant")
        self.delete_login.assert_not_called()  # 消すのは、ログインした直後（認可コード）だけ

    def test_token_broken_response(self):
        self.post.return_value = (200, b"not json", "application/json")
        r = self.token()
        self.assertEqual(r.json()["error"], "invalid_grant")
        self.post.return_value = (200, b'{"access_token":"AT"}', "application/json")
        with mock.patch.object(signup, "complete_login", side_effect=RuntimeError("db")):
            self.assertEqual(self.token().json()["error"], "temporarily_unavailable")  # DB の失敗は一時的なもの
        self.assertEqual(self.post.call_args.args[0], f"{DOMAIN}/oauth2/token")  # 取り消すトークンがなければ revoke しない

    def test_refresh_checks_consent(self):
        with mock.patch.object(signup, "account_state", return_value=signup.OK) as seen:
            self.assertEqual(self.token(grant_type="refresh_token", refresh_token="RT").status_code, 200)
        seen.assert_called_once_with(self.conn, SUB)
        self.post.return_value = (200, b'{"access_token":"AT","id_token":"IT"}', "application/json")
        with mock.patch.object(signup, "account_state", return_value=signup.RECONSENT):
            r = self.token(grant_type="refresh_token", refresh_token="OLD")
        self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_grant"))
        url, body, _ = self.post.call_args.args
        self.assertEqual(url, f"{DOMAIN}/oauth2/revoke")
        self.assertEqual(parse_qs(body.decode())["token"], ["OLD"])

    def test_refresh_temporary_failure_keeps_token(self):
        with mock.patch("allergy_log.repository.consented_user_id", side_effect=RuntimeError("db down")):
            r = self.token(grant_type="refresh_token", refresh_token="RT")
        self.assertEqual((r.status_code, r.json()["error"]), (503, "temporarily_unavailable"))
        self.assertEqual(self.post.call_args.args[0], f"{DOMAIN}/oauth2/token")  # 取り消していない

    def test_authorize_post_same_origin_headers(self):
        form = {**PARAMS, "agree": "yes", "terms_version": signup.TERMS_VERSION}
        with mock.patch("allergy_log.repository.add_pending_consent"):
            for headers in ({"origin": ORIGIN, "sec-fetch-site": "same-origin"}, {"sec-fetch-site": "none"}, {}):
                with self.subTest(headers=headers):
                    self.assertEqual(self.c.post("/authorize", data=form, headers=headers).status_code, 303)

    def test_token_passthrough(self):
        with mock.patch.object(signup, "complete_login") as done:
            self.assertEqual(self.token(grant_type="client_credentials").status_code, 200)
            self.post.return_value = (400, b'{"error":"invalid_grant"}', "application/json")
            r = self.token()
            self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_grant"))
            done.assert_not_called()
        self.post.side_effect = OSError("down")
        self.assertEqual(self.token().status_code, 502)
        self.assertEqual(self.c.post("/token", content=b"x" * 20000).status_code, 413)

    def test_pages(self):
        for path in ("/terms", "/privacy"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200)
            self.assertIn(signup.TERMS_VERSION, r.text)


class ModeLoginFlowTest(HttpBase):
    """mode=login の流れ：同意を飛ばして Cognito へ（pending なし）→ そのまま /token に来たときの3通り。"""

    def run_flow(self, consented, registered_id):
        """mode=login で /authorize → /token。本物の finish_login を通し、DB の層だけ偽物にする。"""
        with mock.patch("allergy_log.repository.add_pending_consent") as add_pending, \
             mock.patch("allergy_log.repository.take_pending_consent", return_value=None) as take, \
             mock.patch("allergy_log.repository.consented_user_id", return_value=consented), \
             mock.patch("allergy_log.repository.user_id_for_cognito_sub", return_value=registered_id), \
             mock.patch("allergy_log.repository.ensure_user_for_sub") as ensure, \
             mock.patch("allergy_log.repository.add_consent") as add_consent:
            auth = self.c.post("/authorize", data={**PARAMS, "mode": "login"}, headers={"origin": ORIGIN})
            self.assertEqual(auth.status_code, 303)
            self.assertEqual(parse_qs(urlsplit(auth.headers["location"]).query)["identity_provider"], ["Google"])
            add_pending.assert_not_called()  # pending_consents を書かない
            r = self.token()
        return r, take, ensure, add_consent

    def assert_refused_without_writes(self, r, ensure, add_consent):
        self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_grant"))
        self.assertNotIn("AT", r.text)
        ensure.assert_not_called()       # users を書かない
        add_consent.assert_not_called()  # consents を書かない
        self.assertEqual(self.conn.commits, 0)
        self.assertEqual(self.post.call_args.args[0], f"{DOMAIN}/oauth2/revoke")  # 渡さないトークンは取り消す

    def test_unregistered_is_refused(self):
        r, take, ensure, add_consent = self.run_flow(None, None)
        self.assert_refused_without_writes(r, ensure, add_consent)
        self.delete_login.assert_called_once_with("google_123")  # 同意していない人の Cognito のユーザーは消す

    def test_old_version_only_is_refused(self):
        r, take, ensure, add_consent = self.run_flow(None, 3)  # 前の版にだけ同意済み
        self.assert_refused_without_writes(r, ensure, add_consent)
        self.delete_login.assert_not_called()  # 登録済みの人のユーザーは消さない

    def test_current_version_gets_token(self):
        r, take, ensure, add_consent = self.run_flow(3, 3)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["access_token"], "AT")
        ensure.assert_not_called()
        add_consent.assert_not_called()
        self.delete_login.assert_not_called()
        self.assertEqual(self.post.call_args.args[0], f"{DOMAIN}/oauth2/token")  # 取り消していない


class ConsentGateTest(unittest.TestCase):
    """MCP のトークンの確認（find_user_by_sub）：同意画面があるときは、今の版に同意した人だけ。"""

    def test_gate(self):
        conn = FakeConn()
        with mock.patch("allergy_log.mcp_server._connect", return_value=conn), \
             mock.patch("allergy_log.repository.consented_user_id", return_value=None) as consented, \
             mock.patch("allergy_log.repository.user_id_for_cognito_sub", return_value=5) as plain:
            with mock.patch("allergy_log.mcp_server._require_consent", True):
                self.assertIsNone(mcp_server.find_user_by_sub(SUB))
            consented.assert_called_once_with(conn, SUB, signup.TERMS_VERSION)
            plain.assert_not_called()
            with mock.patch("allergy_log.mcp_server._require_consent", False):
                self.assertEqual(mcp_server.find_user_by_sub(SUB), 5)
            plain.assert_called_once_with(conn, SUB)


if __name__ == "__main__":
    unittest.main()
