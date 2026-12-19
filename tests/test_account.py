"""退会（account.py と、道具 delete_my_account）のテスト。DB と Cognito は偽物に替える。

使い方:
    PYTHONPATH=src:. .venv/bin/python -m unittest tests.test_account
"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from allergy_log import account
from allergy_log.mcp_server import create_server

USERNAME = "google_123456789012345678901"
SUB = "test-sub-of-owner"
ISSUER = "https://cognito-idp.ap-northeast-1.amazonaws.com/ap-northeast-1_AbCdEf123"


class DeleteAccountTest(unittest.TestCase):
    def run_delete(self, *, confirm=account.CONFIRM_PHRASE, expected=3, count=3, deleted=3, username=USERNAME,
                   delete_login=None, user_ok=True):
        conn = mock.MagicMock()
        delete_login = delete_login or mock.Mock()
        with mock.patch("allergy_log.repository.count_user_records", return_value=count), \
             mock.patch("allergy_log.repository.delete_user_records", return_value=deleted) as records, \
             mock.patch("allergy_log.repository.delete_user", return_value=user_ok) as user:
            try:
                out = account.delete_account(conn, user_id=7, sub=SUB, username=username, confirm=confirm,
                                             expected_count=expected, delete_login=delete_login)
            except account.AccountError as e:
                out = e
        return out, conn, records, user, delete_login

    def test_deletes_records_user_and_login(self):
        out, conn, records, user, login = self.run_delete()
        self.assertEqual(out["deleted_records"], 3)
        records.assert_called_once_with(conn, 7)
        user.assert_called_once_with(conn, 7, SUB)
        login.assert_called_once_with(USERNAME)
        conn.commit.assert_called_once()
        conn.rollback.assert_not_called()

    def test_commit_before_cognito(self):
        conn = mock.MagicMock()
        login = mock.Mock(side_effect=lambda _: conn.commit.assert_called_once())
        with mock.patch("allergy_log.repository.count_user_records", return_value=1), \
             mock.patch("allergy_log.repository.delete_user_records", return_value=1), \
             mock.patch("allergy_log.repository.delete_user", return_value=True):
            out = account.delete_account(conn, user_id=7, sub=SUB, username=USERNAME, confirm=account.CONFIRM_PHRASE,
                                         expected_count=1, delete_login=login)
        login.assert_called_once()
        conn.commit.assert_called_once()
        self.assertTrue(out["login_deleted"])

    def test_commit_failure_keeps_cognito(self):
        conn = mock.MagicMock()
        conn.commit.side_effect = RuntimeError("lost")
        with mock.patch("allergy_log.repository.count_user_records", return_value=0), \
             mock.patch("allergy_log.repository.delete_user_records", return_value=0), \
             mock.patch("allergy_log.repository.delete_user", return_value=True), \
             self.assertRaises(RuntimeError):
            login = mock.Mock()
            account.delete_account(conn, user_id=7, sub=SUB, username=USERNAME, confirm=account.CONFIRM_PHRASE,
                                   expected_count=0, delete_login=login)
        login.assert_not_called()  # DB が確定できなければ、Cognito は消さない

    def test_refuses_without_phrase_count_or_username(self):
        for kw in ({"confirm": "すべての記録を消す"}, {"expected": 2}, {"username": None}, {"username": ""}):
            with self.subTest(kw=kw):
                out, conn, records, user, login = self.run_delete(**kw)
                self.assertIsInstance(out, account.AccountError)
                records.assert_not_called()
                user.assert_not_called()
                login.assert_not_called()
                conn.commit.assert_not_called()

    def test_count_changed_rolls_back(self):
        for deleted in (2, 4):
            out, conn, _, user, login = self.run_delete(deleted=deleted)
            self.assertIsInstance(out, account.AccountError)
            conn.rollback.assert_called_once()
            user.assert_not_called()
            login.assert_not_called()
            conn.commit.assert_not_called()

    def test_other_person_is_not_deleted(self):
        out, conn, _, _, login = self.run_delete(user_ok=False)  # id と sub が合わない
        self.assertIsInstance(out, account.AccountError)
        login.assert_not_called()
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_cognito_failure_after_commit(self):
        with self.assertLogs("allergy_log.account", "WARNING") as logs:
            out, conn, _, _, _ = self.run_delete(delete_login=mock.Mock(side_effect=RuntimeError("AccessDenied")))
        self.assertEqual(out["deleted_records"], 3)
        self.assertFalse(out["login_deleted"])
        self.assertIn("消せませんでした", out["result"])
        self.assertNotIn("AccessDenied", out["result"])
        self.assertTrue(any("RuntimeError" in line for line in logs.output))
        self.assertFalse(any(SUB in line or USERNAME in line or "AccessDenied" in line for line in logs.output))
        conn.commit.assert_called_once()
        conn.rollback.assert_not_called()


class CognitoDeleterTest(unittest.TestCase):
    def test_only_real_issuer(self):
        for issuer in ("http://127.0.0.1:9000/pool", "https://cognito-idp.ap-northeast-1.amazonaws.com/x",
                       "https://evil.example/ap-northeast-1_AbC",
                       "https://cognito-idp.ap-northeast-1.amazonaws.com/us-east-1_AbCdEf123",
                       "https://cognito-idp.ap-northeast-1.amazonaws.com/ap-northeast-1_"):
            with self.subTest(issuer=issuer):
                self.assertIsNone(account.cognito_deleter(issuer))

    def test_calls_admin_delete_user(self):
        client = mock.Mock()
        client.exceptions.UserNotFoundException = type("UserNotFoundException", (Exception,), {})
        with mock.patch("boto3.client", return_value=client) as make:
            delete = account.cognito_deleter(ISSUER)
        self.assertEqual(make.call_args.kwargs["region_name"], "ap-northeast-1")
        delete(USERNAME)
        client.admin_delete_user.assert_called_once_with(UserPoolId="ap-northeast-1_AbCdEf123", Username=USERNAME)
        client.admin_delete_user.side_effect = client.exceptions.UserNotFoundException()
        delete(USERNAME)  # もう消えていたら、消えたものとして扱う
        client.admin_delete_user.side_effect = RuntimeError("down")
        with self.assertRaises(RuntimeError):
            delete(USERNAME)


class ToolTest(unittest.TestCase):
    def tools(self, **kw):
        return {t.name: t for t in asyncio.run(create_server(**kw).list_tools())}

    def test_only_with_deleter(self):
        self.assertNotIn("delete_my_account", self.tools())
        self.assertNotIn("delete_my_account", create_server().instructions)
        self.assertIn("delete_my_account", create_server(delete_login=mock.Mock()).instructions)
        tool = self.tools(delete_login=mock.Mock())["delete_my_account"]
        self.assertTrue(tool.annotations.destructive_hint)
        self.assertEqual(sorted(tool.input_schema["required"]), ["confirm", "expected_count"])


class ToolCallTest(unittest.TestCase):
    """道具の本体：トークンの人を消す。失敗は ToolError にする。"""

    def call(self, token, **patches):
        from mcp.server.mcpserver.exceptions import ToolError

        from allergy_log import mcp_server
        tool = mcp_server._delete_account_tool(mock.Mock())
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        with mock.patch("allergy_log.mcp_server.get_access_token", return_value=token), \
             mock.patch("allergy_log.mcp_server._connect", return_value=conn), \
             mock.patch("allergy_log.account.delete_account", **patches) as done:
            try:
                return tool(confirm=account.CONFIRM_PHRASE, expected_count=0), done
            except ToolError as e:
                return e, done

    def token(self):
        return mock.Mock(subject=SUB, claims={"user_id": 7, "username": USERNAME})

    def test_uses_token_person(self):
        out, done = self.call(self.token(), return_value={"deleted_records": 0})
        self.assertEqual(out, {"deleted_records": 0})
        kw = done.call_args.kwargs
        self.assertEqual((kw["user_id"], kw["sub"], kw["username"]), (7, SUB, USERNAME))

    def test_errors(self):
        import psycopg

        from mcp.server.mcpserver.exceptions import ToolError
        out, done = self.call(None)
        self.assertIsInstance(out, ToolError)
        done.assert_not_called()
        out, _ = self.call(self.token(), side_effect=account.AccountError("退会していません"))
        self.assertEqual(str(out), "退会していません")
        out, _ = self.call(self.token(), side_effect=psycopg.OperationalError("secret host"))
        self.assertIsInstance(out, ToolError)
        self.assertNotIn("secret host", str(out))


if __name__ == "__main__":
    unittest.main()
