"""MCP サーバーを --http（Streamable HTTP）で起動し、MCP のクライアントから道具を呼ぶ通しの試験。

本物の DB（allergy_log）には書かない。test_mcp_stdio と同じ使い捨ての allergy_log_test を使う
（作り方・消し方は test_mcp_stdio の説明のとおり。006_users_cognito.sql まで流しておく）。
ALLERGY_LOG_MCP_IT=1 のときだけ動く。天気の取得で Open-Meteo に繋がる。Cognito には繋がない。
自分で入れた記録は最後に消す（test_mcp_stdio が「空の DB から始める」ことを確かめているため、順番に左右されないように）。

認証（段階4）は、手元に作り物の Cognito を立てて確かめる：試験のたびに RSA の鍵を作り、JWKS を返す小さな HTTP サーバーを
127.0.0.1 に立て、COGNITO_ISSUER でそこを発行者にする。トークンは Cognito と同じ形で、その鍵で署名する。
試験用 DB の users の1人（owner）に、使い捨ての cognito_sub を付け、最後に外す。

    ALLERGY_LOG_MCP_IT=1 PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_mcp_http -v
"""
from __future__ import annotations

import asyncio
import http.client
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from allergy_log.config import PROJECT_ROOT
from tests.integration.test_mcp_stdio import test_database_url

INIT = ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18",'
        '"capabilities":{},"clientInfo":{"name":"it","version":"0"}}}')


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CLIENT_ID = "itclient1234567890abcdef"
SCOPE = "allergy-log/mcp"
KID = "it-key"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # 試験のたびに作る作り物の Cognito の鍵
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SUB = str(uuid.uuid4())  # 試験用 DB の owner に付ける使い捨ての sub


class JwksHandler(http.server.BaseHTTPRequestHandler):
    """作り物の Cognito：/pool/.well-known/jwks.json で公開鍵を返すだけ。"""
    def do_GET(self):  # noqa: N802
        if self.path != "/pool/.well-known/jwks.json":
            self.send_error(404)
            return
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
        body = json.dumps({"keys": [{**jwk, "kid": KID, "alg": "RS256", "use": "sig"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def token(issuer: str, key=KEY, **over) -> str:
    now = int(time.time())
    c = {"sub": SUB, "iss": issuer, "client_id": CLIENT_ID, "token_use": "access", "scope": f"openid {SCOPE}",
         "iat": now, "exp": now + 600, "auth_time": now, "jti": str(uuid.uuid4()), "username": "google_it"}
    c.update(over)
    return jwt.encode(c, key, algorithm="RS256", headers={"kid": KID})


def post_raw(port: int, headers: dict[str, str]) -> int:
    """/mcp に initialize を POST し、状態コードだけを返す（Host・Origin を好きに変えて送るため、http.client で直接）。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest("POST", "/mcp", skip_host=True)
        for k, v in {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                     "Content-Length": str(len(INIT)), **headers}.items():
            conn.putheader(k, v)
        conn.endheaders(INIT.encode())
        return conn.getresponse().status
    finally:
        conn.close()


@unittest.skipUnless(os.environ.get("ALLERGY_LOG_MCP_IT") == "1", "ALLERGY_LOG_MCP_IT=1 のときだけ動かす")
class McpHttpTest(unittest.TestCase):
    def setUp(self):
        self.db_url = test_database_url()
        self._link_owner()
        jwks = http.server.ThreadingHTTPServer(("127.0.0.1", 0), JwksHandler)
        threading.Thread(target=jwks.serve_forever, daemon=True).start()
        self.addCleanup(jwks.server_close)
        self.addCleanup(jwks.shutdown)
        self.issuer = f"http://127.0.0.1:{jwks.server_address[1]}/pool"
        self.auth = {"Authorization": f"Bearer {token(self.issuer)}"}
        self.port = free_port()
        self.log = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "allergy_log.mcp_server", "--http"],
            env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT / "src"), "DATABASE_URL": self.db_url,
                 "MCP_PORT": str(self.port), "COGNITO_ISSUER": self.issuer, "COGNITO_CLIENT_IDS": CLIENT_ID,
                 "COGNITO_SCOPE": SCOPE, "MCP_PUBLIC_URL": ""},
            cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT,
        )
        self.addCleanup(self._stop)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:  # 待ち受けが始まるまで待つ
            if self.proc.poll() is not None:
                self.fail(f"サーバーが止まりました:\n{self._output()}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.2)
        self.fail(f"サーバーが待ち受けを始めません:\n{self._output()}")

    def _link_owner(self):
        """試験用 DB の owner に使い捨ての cognito_sub を付ける（最後に外す）。"""
        import psycopg
        with psycopg.connect(self.db_url) as conn:  # allergy_log_test だけ（test_database_url で念押し済み）
            has_col = conn.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'users' "
                                   "AND column_name = 'cognito_sub'").fetchone()
            if not has_col:
                self.fail("allergy_log_test に db/init/0*.sql をすべて流してください")
            n = conn.execute("UPDATE users SET cognito_sub = %s WHERE name = 'owner'", (SUB,)).rowcount
            self.assertEqual(n, 1, "allergy_log_test に owner がいません")
        self.addCleanup(self._unlink_owner)

    def _unlink_owner(self):
        import psycopg
        with psycopg.connect(self.db_url) as conn:
            conn.execute("UPDATE users SET cognito_sub = NULL WHERE cognito_sub = %s", (SUB,))

    def _output(self) -> str:
        self.log.seek(0)
        return self.log.read().decode(errors="replace")

    def _stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.log.close()

    def test_rejects_bad_tokens(self):
        # 段階4：トークンがない・偽物・期限切れ・ID トークン・他のクライアント・登録していない人は 401、スコープ不足は 403
        host = {"Host": f"127.0.0.1:{self.port}"}
        bearer = lambda t: {**host, "Authorization": f"Bearer {t}"}  # noqa: E731
        now = int(time.time())
        self.assertEqual(post_raw(self.port, host), 401)
        self.assertEqual(post_raw(self.port, bearer("wrong")), 401)
        self.assertEqual(post_raw(self.port, bearer(token(self.issuer, key=OTHER_KEY))), 401)
        self.assertEqual(post_raw(self.port, bearer(token(self.issuer, exp=now - 120, iat=now - 720))), 401)
        self.assertEqual(post_raw(self.port, bearer(token(self.issuer, token_use="id"))), 401)
        self.assertEqual(post_raw(self.port, bearer(token(self.issuer, client_id="otherclient1234567890"))), 401)
        self.assertEqual(post_raw(self.port, bearer(token(self.issuer, sub=str(uuid.uuid4())))), 401)
        self.assertEqual(post_raw(self.port, bearer(token("http://127.0.0.1:1/pool"))), 401)
        self.assertEqual(post_raw(self.port, bearer(token(self.issuer, scope="openid"))), 403)
        self.assertEqual(post_raw(self.port, {**host, **self.auth}), 200)

    def test_protected_resource_metadata(self):
        # MCP クライアントは 401 の WWW-Authenticate から、ここを読んで Cognito の場所を知る
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/mcp", body=INIT, headers={"Content-Type": "application/json",
                                                             "Accept": "application/json, text/event-stream"})
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 401)
            self.assertIn("/.well-known/oauth-protected-resource/mcp", r.getheader("WWW-Authenticate") or "")
            conn.request("GET", "/.well-known/oauth-protected-resource/mcp")
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            meta = json.loads(r.read())
        finally:
            conn.close()
        self.assertEqual(meta["resource"].rstrip("/"), f"http://127.0.0.1:{self.port}/mcp")
        self.assertEqual([u.rstrip("/") for u in meta["authorization_servers"]], [self.issuer])
        self.assertEqual(meta.get("scopes_supported"), [SCOPE])

    def test_rejects_bad_host_and_origin(self):
        # DNS リバインディング対策（トークンが正しくても）：許していない Host は 421、Origin は 403。許した組み合わせは通る
        auth = self.auth
        self.assertEqual(post_raw(self.port, {**auth, "Host": "evil.example"}), 421)
        self.assertEqual(post_raw(self.port, {**auth, "Host": f"evil.example:{self.port}"}), 421)
        self.assertEqual(post_raw(self.port, {**auth, "Host": "127.0.0.1:1"}), 421)  # 別のポートも通さない
        self.assertEqual(post_raw(self.port, {**auth, "Host": f"127.0.0.1:{self.port}",
                                              "Origin": "http://evil.example"}), 403)
        self.assertEqual(post_raw(self.port, {**auth, "Host": f"localhost:{self.port}",
                                              "Origin": f"http://localhost:{self.port}"}), 200)

    def test_tools_over_http(self):
        asyncio.run(self._run())

    def _delete(self, log_id: int):
        import psycopg
        with psycopg.connect(self.db_url) as conn:  # allergy_log_test だけ（test_database_url で念押し済み）
            conn.execute("DELETE FROM symptom_logs WHERE id = %s", (log_id,))  # 段階・天気も CASCADE で消える

    async def _run(self) -> None:
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        try:
            async with create_mcp_http_client(headers=self.auth) as http, \
                    Client(streamable_http_client(f"http://127.0.0.1:{self.port}/mcp", http_client=http)) as c:
                names = {t.name for t in (await c.list_tools()).tools}
                self.assertEqual(names, {"record_symptom", "list_symptoms", "set_home_area", "get_records", "get_weather_before",
                                         "summarize_trends", "compare_conditions",
                                         "export_my_records", "delete_my_records", "update_record", "delete_record"})

                r = await c.call_tool("list_symptoms", {})
                self.assertFalse(r.is_error, r.content)
                self.assertIsInstance(r.structured_content["symptoms"], list)

                r = await c.call_tool("record_symptom", {
                    "items": {"くしゃみ": "少しある"}, "note": "HTTP の試験"})
                self.assertFalse(r.is_error, r.content)
                saved = r.structured_content
                saved_id = saved["id"]
                self.addCleanup(self._delete, saved_id)  # 失敗しても、入れた記録は残さない
                self.assertEqual(saved["levels"], {"くしゃみ": "少しある"})
                self.assertTrue("weather" in saved or "weather_error" in saved)

                r = await c.call_tool("record_symptom", {"items": {"くしゃみ": 1}})
                self.assertTrue(r.is_error)

                r = await c.call_tool("list_symptoms", {})
                self.assertIn("くしゃみ", r.structured_content["symptoms"])

                r = await c.call_tool("get_records", {"days": 7})
                self.assertFalse(r.is_error, r.content)
                data = r.structured_content
                self.assertEqual(len(data["daily"]), 7)
                self.assertEqual(data["daily"][-1]["levels"].get("くしゃみ"), "少しある")
                self.assertIn(saved_id, [x["id"] for x in data["recent"]])
                print("\n", saved, file=sys.stderr)
        except BaseException:
            print(self._output(), file=sys.stderr)  # サーバー側のログを添える
            raise


if __name__ == "__main__":
    unittest.main()
