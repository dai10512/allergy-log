"""DCR の窓口（oauth_dcr.py）のテスト。DB にも Cognito にも繋がない。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
"""
from __future__ import annotations

import unittest

from starlette.testclient import TestClient

from allergy_log.auth import CognitoTokenVerifier, parse_settings
from allergy_log.mcp_server import auth_settings, create_server, transport_security
from allergy_log.oauth_dcr import DEFAULT_REDIRECT_URIS, parse_dcr_settings, register_response

REGION = "ap-northeast-1"
POOL = "ap-northeast-1_AbCdEf123"
CLIENT = "1example23456789abcdefghij"
PUBLIC = "2public3456789abcdefghijkl"
SCOPE = "allergy-log/mcp"
DOMAIN = "https://allergy-log-x.auth.ap-northeast-1.amazoncognito.com"
PUBLIC_URL = "https://d111111abcdef8.cloudfront.net/mcp"
CALLBACK = DEFAULT_REDIRECT_URIS[0]
ENV = {"COGNITO_REGION": REGION, "COGNITO_USER_POOL_ID": POOL, "COGNITO_CLIENT_IDS": f"{CLIENT},{PUBLIC}",
       "COGNITO_SCOPE": SCOPE, "MCP_PUBLIC_URL": PUBLIC_URL,
       "COGNITO_PUBLIC_CLIENT_ID": PUBLIC, "COGNITO_LOGIN_DOMAIN": DOMAIN}


def settings(env=None):
    env = env or ENV
    cs = parse_settings(env, 8766)
    return cs, parse_dcr_settings(env, cs)


class ParseTest(unittest.TestCase):
    def test_off_without_public_client(self):
        env = {k: v for k, v in ENV.items() if k != "COGNITO_PUBLIC_CLIENT_ID"}
        self.assertIsNone(settings(env)[1])
        # ECS では、使わないときも空の値で渡る
        self.assertIsNone(settings({**ENV, "COGNITO_PUBLIC_CLIENT_ID": "", "COGNITO_LOGIN_DOMAIN": ""})[1])

    def test_redirect_uris_from_env(self):
        d = settings({**ENV, "MCP_REDIRECT_URIS": f" {CALLBACK} , https://claude.com/api/mcp/auth_callback "})[1]
        self.assertEqual(d.redirect_uris, (CALLBACK, "https://claude.com/api/mcp/auth_callback"))

    def test_ok(self):
        _, d = settings()
        self.assertEqual(d.issuer, "https://d111111abcdef8.cloudfront.net/")
        self.assertEqual(d.registration_endpoint, "https://d111111abcdef8.cloudfront.net/register")
        self.assertEqual(d.redirect_uris, DEFAULT_REDIRECT_URIS)
        self.assertEqual(settings({**ENV, "COGNITO_LOGIN_DOMAIN": DOMAIN + "/"})[1].login_domain, DOMAIN)

    def test_bad(self):
        for over in ({"COGNITO_PUBLIC_CLIENT_ID": "BAD-ID"},
                     {"COGNITO_CLIENT_IDS": CLIENT},                    # 公開クライアントを受け付けていない
                     {"COGNITO_LOGIN_DOMAIN": ""},
                     {"COGNITO_LOGIN_DOMAIN": "http://example.com"},
                     {"COGNITO_LOGIN_DOMAIN": DOMAIN + "/oauth2"},
                     {"MCP_REDIRECT_URIS": "http://evil.example/cb"}):
            with self.subTest(over=over), self.assertRaises(SystemExit):
                settings({**ENV, **over})

    def test_metadata(self):
        m = settings()[1].metadata()
        self.assertEqual(m["authorization_endpoint"], "https://d111111abcdef8.cloudfront.net/authorize")
        self.assertEqual(m["token_endpoint"], "https://d111111abcdef8.cloudfront.net/token")
        self.assertEqual(m["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(m["token_endpoint_auth_methods_supported"][0], "none")
        self.assertIn(SCOPE, m["scopes_supported"])


class RegisterTest(unittest.TestCase):
    def setUp(self):
        self.d = settings()[1]

    def test_ok_same_client_for_everyone(self):
        status, out = register_response({"redirect_uris": [CALLBACK], "client_name": "Claude",
                                         "token_endpoint_auth_method": "client_secret_post",
                                         "grant_types": ["authorization_code", "refresh_token"]}, self.d, 100)
        self.assertEqual(status, 201)
        self.assertEqual(out["client_id"], PUBLIC)
        self.assertEqual(out["token_endpoint_auth_method"], "none")
        self.assertNotIn("client_secret", out)
        self.assertEqual(out["client_name"], "Claude")
        self.assertEqual(out["client_id_issued_at"], 100)

    def test_bad(self):
        for body in ([], {"redirect_uris": []}, {"redirect_uris": "x"}, {"redirect_uris": [1]},
                     {"redirect_uris": ["https://evil.example/cb"]},
                     {"redirect_uris": [CALLBACK, "https://evil.example/cb"]},
                     {"redirect_uris": [CALLBACK], "grant_types": ["client_credentials"]},
                     {"redirect_uris": [CALLBACK + "/"]},
                     {"redirect_uris": [CALLBACK], "grant_types": "authorization_code"},
                     {"redirect_uris": [CALLBACK], "response_types": ["token"]},
                     {"redirect_uris": [CALLBACK], "response_types": []}):
            with self.subTest(body=body):
                status, out = register_response(body, self.d, 0)
                self.assertEqual(status, 400)
                self.assertNotIn("client_id", out)

    def test_refresh_only_and_odd_name(self):
        status, out = register_response({"redirect_uris": [CALLBACK], "grant_types": ["refresh_token"],
                                         "client_name": 123}, self.d, 0)
        self.assertEqual(status, 201)
        self.assertNotIn("client_name", out)

    def test_long_name_is_cut(self):
        _, out = register_response({"redirect_uris": [CALLBACK], "client_name": "あ" * 500}, self.d, 0)
        self.assertEqual(len(out["client_name"]), 100)


class HttpTest(unittest.TestCase):
    """SDK の HTTP アプリに載せたときの道筋（保護されたリソースのメタデータ → 認可サーバーのメタデータ → 登録）。"""

    def client(self, with_dcr=True):
        cs, d = settings()
        d = d if with_dcr else None
        server = create_server(auth=auth_settings(cs, d), token_verifier=CognitoTokenVerifier(cs, lambda _: None,
                                                                                              signing_key=lambda _: None),
                               dcr=d)
        app = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                         transport_security=transport_security(8766, cs.resource_url))
        return TestClient(app, base_url="https://d111111abcdef8.cloudfront.net")

    def test_flow(self):
        with self.client() as c:
            prm = c.get("/.well-known/oauth-protected-resource/mcp").json()
            self.assertEqual(prm["authorization_servers"], ["https://d111111abcdef8.cloudfront.net/"])
            asm = c.get("/.well-known/oauth-authorization-server").json()
            self.assertEqual(asm["issuer"], prm["authorization_servers"][0])
            r = c.post("/register", json={"redirect_uris": [CALLBACK]})
            self.assertEqual(r.status_code, 201)
            self.assertEqual(r.json()["client_id"], PUBLIC)
            self.assertEqual(c.post("/register", content=b"{not json").status_code, 400)
            self.assertEqual(c.post("/register", content=b"x" * 20000).status_code, 413)
            chunks = iter([b"x" * 10000, b"x" * 10000])  # Content-Length なし（chunked）
            self.assertEqual(c.post("/register", content=chunks).status_code, 413)
            self.assertEqual(c.get("/register").status_code, 405)
            self.assertEqual(c.post("/register", content=b"\xff\xfe", headers={"content-type": "application/json"}).status_code, 400)
            self.assertEqual(c.post("/register", content=b"{}", headers={"content-length": "abc"}).status_code, 413)
            self.assertEqual(r.headers["cache-control"], "no-store")
            self.assertEqual(c.post("/mcp", json={}).status_code, 401)  # /mcp はこれまでどおりトークンが要る

    def test_without_dcr_points_to_cognito(self):
        with self.client(with_dcr=False) as c:
            prm = c.get("/.well-known/oauth-protected-resource/mcp").json()
            self.assertTrue(prm["authorization_servers"][0].startswith("https://cognito-idp."))
            self.assertEqual(c.get("/.well-known/oauth-authorization-server").status_code, 404)
            self.assertEqual(c.post("/register", json={"redirect_uris": [CALLBACK]}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
