"""Cognito のトークンの確かめ（auth.py）のテスト。DB にも Cognito にも繋がない。

手元で RSA の鍵を作り、Cognito と同じ形のトークンを署名して確かめる。

使い方:
    PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
"""
from __future__ import annotations

import asyncio
import time
import unittest
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from allergy_log.auth import CognitoSettings, CognitoTokenVerifier, check_claims, parse_settings
from allergy_log.mcp_server import auth_settings

REGION = "ap-northeast-1"
POOL = "ap-northeast-1_AbCdEf123"
ISSUER = f"https://cognito-idp.{REGION}.amazonaws.com/{POOL}"
CLIENT = "1example23456789abcdefghij"
SCOPE = "allergy-log/mcp"
SUB = "11111111-2222-3333-4444-555555555555"
ENV = {"COGNITO_REGION": REGION, "COGNITO_USER_POOL_ID": POOL, "COGNITO_CLIENT_IDS": CLIENT,
       "COGNITO_SCOPE": SCOPE}

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def claims(**over):
    now = int(time.time())
    c = {"sub": SUB, "iss": ISSUER, "client_id": CLIENT, "token_use": "access", "scope": f"openid {SCOPE}",
         "iat": now, "exp": now + 3600, "auth_time": now, "jti": "x", "username": "google_123"}
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


def sign(c, key=KEY, alg="RS256"):
    return jwt.encode(c, key, algorithm=alg, headers={"kid": "k1"})


class ParseSettingsTest(unittest.TestCase):
    def test_ok(self):
        s = parse_settings({**ENV, "COGNITO_CLIENT_IDS": f" {CLIENT} , {CLIENT[::-1]} "}, 8766)
        self.assertEqual(s.issuer, ISSUER)
        self.assertEqual(s.jwks_url, f"{ISSUER}/.well-known/jwks.json")
        self.assertEqual(s.client_ids, (CLIENT, CLIENT[::-1]))
        self.assertEqual(s.scope, SCOPE)
        self.assertEqual(s.resource_url, "http://127.0.0.1:8766/mcp")

    def test_public_url(self):
        s = parse_settings({**ENV, "MCP_PUBLIC_URL": "https://example.com/mcp/"}, 8766)
        self.assertEqual(s.resource_url, "https://example.com/mcp")

    def test_rejects_missing_and_bad(self):
        for bad in ({}, {**ENV, "COGNITO_REGION": ""}, {**ENV, "COGNITO_USER_POOL_ID": "us-east-1_AbC"},
                    {**ENV, "COGNITO_USER_POOL_ID": "pool"}, {**ENV, "COGNITO_REGION": "tokyo"},
                    {**ENV, "COGNITO_CLIENT_IDS": " , "}, {**ENV, "COGNITO_CLIENT_IDS": "Bad-Id"},
                    {**ENV, "COGNITO_SCOPE": ""}, {**ENV, "COGNITO_SCOPE": "a b"},
                    {**ENV, "MCP_PUBLIC_URL": "http://example.com/mcp"},
                    {**ENV, "MCP_PUBLIC_URL": "https://example.com/mcp?x=1"},
                    {**ENV, "COGNITO_ISSUER": "http://evil.example/pool"}):
            with self.assertRaises(SystemExit, msg=repr(bad)):
                parse_settings(bad, 8766)

    def test_local_issuer_only_for_tests(self):
        s = parse_settings({**ENV, "COGNITO_ISSUER": "http://127.0.0.1:9999/pool/"}, 8766)
        self.assertEqual(s.issuer, "http://127.0.0.1:9999/pool")

    def test_auth_settings_for_sdk(self):
        a = auth_settings(parse_settings(ENV, 8766))
        self.assertEqual(str(a.issuer_url), ISSUER)
        self.assertEqual(a.required_scopes, [SCOPE])
        self.assertFalse(a.validate_token_resource)


class CheckClaimsTest(unittest.TestCase):
    def setUp(self):
        self.s = CognitoSettings(ISSUER, (CLIENT,), SCOPE, "http://127.0.0.1:8766/mcp")

    def test_ok(self):
        self.assertIsNone(check_claims(claims(), self.s))

    def test_bad(self):
        for c in (claims(token_use="id"), claims(token_use=None), claims(client_id="other"),
                  claims(sub=""), claims(scope=["a"])):
            self.assertIsNotNone(check_claims(c, self.s), c)


class VerifierTest(unittest.TestCase):
    def setUp(self):
        self.s = CognitoSettings(ISSUER, (CLIENT,), SCOPE, "http://127.0.0.1:8766/mcp")
        self.users = {SUB: 7}
        self.v = CognitoTokenVerifier(self.s, self.users.get, signing_key=lambda token: KEY.public_key())

    def verify(self, token):
        return asyncio.run(self.v.verify_token(token))

    def test_valid(self):
        at = self.verify(sign(claims()))
        self.assertIsNotNone(at)
        self.assertEqual(at.client_id, CLIENT)
        self.assertEqual(at.subject, SUB)
        self.assertEqual(at.scopes, ["openid", SCOPE])
        self.assertEqual(at.claims["user_id"], 7)
        self.assertEqual(at.claims["username"], "google_123")  # 退会で Cognito のユーザーを消すときに使う

    def test_rejects(self):
        now = int(time.time())
        bad = {
            "他の鍵で署名": sign(claims(), key=OTHER_KEY),
            "期限切れ": sign(claims(exp=now - 120, iat=now - 3720)),
            "他の発行者": sign(claims(iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_X")),
            "ID トークン": sign(claims(token_use="id")),
            "他のクライアント": sign(claims(client_id="someoneelse123456789012")),
            "登録していない人": sign(claims(sub="99999999-2222-3333-4444-555555555555")),
            "exp なし": sign(claims(exp=None)),
            "HS256": jwt.encode(claims(), "secret-secret-secret-secret-secret!", algorithm="HS256"),
            "alg none": jwt.encode(claims(), None, algorithm="none"),
            "壊れた文字列": "not-a-jwt",
            "空": "",
        }
        with self.assertLogs("allergy_log.auth", level="WARNING") as logs:
            for name, token in bad.items():
                self.assertIsNone(self.verify(token), name)
        self.assertFalse(any(SUB in line or "eyJ" in line for line in logs.output))  # トークンや sub をログに出さない

    def test_db_error_is_not_401(self):
        def broken(sub):
            raise OSError("db down")
        v = CognitoTokenVerifier(self.s, broken, signing_key=lambda token: KEY.public_key())
        with self.assertLogs("allergy_log.auth", level="ERROR") as logs, self.assertRaises(OSError):
            asyncio.run(v.verify_token(sign(claims())))
        self.assertTrue(any("OSError" in line for line in logs.output))
        self.assertFalse(any(SUB in line or "db down" in line or "eyJ" in line for line in logs.output))

    def test_jwks_fetch_error_is_not_401(self):
        def broken(token):
            raise jwt.PyJWKClientConnectionError("offline")
        v = CognitoTokenVerifier(self.s, self.users.get, signing_key=broken)
        with self.assertLogs("allergy_log.auth", level="ERROR"), self.assertRaises(jwt.PyJWKClientConnectionError):
            asyncio.run(v.verify_token(sign(claims())))

    def test_invalid_token_with_broken_db_is_still_none(self):
        find = mock.Mock(side_effect=OSError("db down"))  # 不正なトークンは DB まで行かない
        v = CognitoTokenVerifier(self.s, find, signing_key=lambda token: KEY.public_key())
        with self.assertLogs("allergy_log.auth", level="WARNING"):
            self.assertIsNone(asyncio.run(v.verify_token(sign(claims(token_use="id")))))
        find.assert_not_called()


class HttpStackTest(unittest.TestCase):
    """verify_token の例外・None が、SDK の認証の層を通って HTTP でどう見えるか（docstring の前提の確かめ）。"""

    def client(self, find_user):
        from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware
        from starlette.applications import Starlette
        from starlette.middleware import Middleware
        from starlette.middleware.authentication import AuthenticationMiddleware
        from starlette.responses import PlainTextResponse
        from starlette.routing import Route
        from starlette.testclient import TestClient

        s = CognitoSettings(ISSUER, (CLIENT,), SCOPE, "http://127.0.0.1:8766/mcp")
        v = CognitoTokenVerifier(s, find_user, signing_key=lambda token: KEY.public_key())

        async def ok(scope, receive, send):  # RequireAuthMiddleware は ASGI アプリを包む
            await PlainTextResponse("ok")(scope, receive, send)

        app = Starlette(
            routes=[Route("/mcp", RequireAuthMiddleware(ok, [SCOPE]), methods=["GET"])],
            middleware=[Middleware(AuthenticationMiddleware, backend=BearerAuthBackend(v))],
        )
        return TestClient(app, raise_server_exceptions=False)

    def get(self, client, token):
        return client.get("/mcp", headers={"Authorization": f"Bearer {token}"})

    def test_db_error_becomes_500_not_401(self):
        c = self.client(mock.Mock(side_effect=OSError("db down")))
        with self.assertLogs("allergy_log.auth", level="ERROR"):
            self.assertEqual(self.get(c, sign(claims())).status_code, 500)

    def test_invalid_token_is_401_and_valid_is_200(self):
        c = self.client({SUB: 7}.get)
        with self.assertLogs("allergy_log.auth", level="WARNING"):
            self.assertEqual(self.get(c, sign(claims(), key=OTHER_KEY)).status_code, 401)
        self.assertEqual(self.get(c, sign(claims())).status_code, 200)


if __name__ == "__main__":
    unittest.main()
