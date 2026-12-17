"""MCP サーバーを --http（Streamable HTTP）で起動し、MCP のクライアントから道具を呼ぶ通しの試験。

本物の DB（allergy_log）には書かない。test_mcp_stdio と同じ使い捨ての allergy_log_test を使う
（作り方・消し方は test_mcp_stdio の説明のとおり）。ALLERGY_LOG_MCP_IT=1 のときだけ動く。天気の取得で Open-Meteo に繋がる。
自分で入れた記録は最後に消す（test_mcp_stdio が「空の DB から始める」ことを確かめているため、順番に左右されないように）。

    ALLERGY_LOG_MCP_IT=1 PYTHONPATH=src .venv/bin/python -m unittest tests.integration.test_mcp_http -v
"""
from __future__ import annotations

import asyncio
import http.client
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from allergy_log.config import PROJECT_ROOT
from tests.integration.test_mcp_stdio import test_database_url

INIT = ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18",'
        '"capabilities":{},"clientInfo":{"name":"it","version":"0"}}}')


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


API_KEY = secrets.token_urlsafe(32)  # 試験のたびに作る使い捨ての鍵（.env の鍵は使わない）
AUTH = {"Authorization": f"Bearer {API_KEY}"}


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
        self.port = free_port()
        self.log = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "allergy_log.mcp_server", "--http"],
            env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT / "src"), "DATABASE_URL": self.db_url,
                 "MCP_PORT": str(self.port), "MCP_API_KEY": API_KEY},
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

    def test_rejects_without_key(self):
        # 段階4：鍵がない・違う・方式が違う要求は 401。Host が正しくても通さない
        host = {"Host": f"127.0.0.1:{self.port}"}
        self.assertEqual(post_raw(self.port, host), 401)
        self.assertEqual(post_raw(self.port, {**host, "Authorization": "Bearer wrong"}), 401)
        self.assertEqual(post_raw(self.port, {**host, "Authorization": f"Basic {API_KEY}"}), 401)
        self.assertEqual(post_raw(self.port, {**host, **AUTH}), 200)

    def test_rejects_bad_host_and_origin(self):
        # DNS リバインディング対策（鍵が正しくても）：許していない Host は 421、Origin は 403。許した組み合わせは通る
        self.assertEqual(post_raw(self.port, {**AUTH, "Host": "evil.example"}), 421)
        self.assertEqual(post_raw(self.port, {**AUTH, "Host": f"evil.example:{self.port}"}), 421)
        self.assertEqual(post_raw(self.port, {**AUTH, "Host": "127.0.0.1:1"}), 421)  # 別のポートも通さない
        self.assertEqual(post_raw(self.port, {**AUTH, "Host": f"127.0.0.1:{self.port}",
                                              "Origin": "http://evil.example"}), 403)
        self.assertEqual(post_raw(self.port, {**AUTH, "Host": f"localhost:{self.port}",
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
            async with create_mcp_http_client(headers=AUTH) as http, \
                    Client(streamable_http_client(f"http://127.0.0.1:{self.port}/mcp", http_client=http)) as c:
                names = {t.name for t in (await c.list_tools()).tools}
                self.assertEqual(names, {"record_symptom", "list_symptoms", "get_records"})

                r = await c.call_tool("list_symptoms", {})
                self.assertFalse(r.is_error, r.content)
                self.assertIsInstance(r.structured_content["symptoms"], list)

                r = await c.call_tool("record_symptom", {
                    "items": {"くしゃみ": 1}, "medication_status": "none", "note": "HTTP の試験"})
                self.assertFalse(r.is_error, r.content)
                saved = r.structured_content
                saved_id = saved["id"]
                self.addCleanup(self._delete, saved_id)  # 失敗しても、入れた記録は残さない
                self.assertEqual(saved["levels"], {"くしゃみ": "1（ちょっと）"})
                self.assertTrue("weather" in saved or "weather_error" in saved)

                r = await c.call_tool("record_symptom", {"items": {"くしゃみ": 3}})
                self.assertTrue(r.is_error)

                r = await c.call_tool("list_symptoms", {})
                self.assertIn("くしゃみ", r.structured_content["symptoms"])

                r = await c.call_tool("get_records", {"days": 7})
                self.assertFalse(r.is_error, r.content)
                data = r.structured_content
                self.assertEqual(len(data["daily"]), 7)
                self.assertEqual(data["daily"][-1]["levels"].get("くしゃみ"), 1)
                self.assertIn(saved_id, [x["id"] for x in data["recent"]])
                print("\n", saved, file=sys.stderr)
        except BaseException:
            print(self._output(), file=sys.stderr)  # サーバー側のログを添える
            raise


if __name__ == "__main__":
    unittest.main()
