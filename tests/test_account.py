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
ISSUER = "https://cognito-idp.ap-northeast-1.amazonaws.com/ap-northeast-1_AbCdEf123"


class DeleteAccountTest(unittest.TestCase):
    def run_delete(self, *, confirm=account.CONFIRM_PHRASE, expected=3, count=3, deleted=3, username=USERNAME,
                   delete_login=None):
        conn = mock.MagicMock()
        delete_login = delete_login or mock.Mock()
        with mock.patch("allergy_log.repository.count_user_records", return_value=count), \
             mock.patch("allergy_log.repository.delete_user_records", return_value=deleted) as records, \
             mock.patch("allergy_log.repository.delete_user") as user:
            try:
                out = account.delete_account(conn, user_id=7, username=username, confirm=confirm,
                                             expected_count=expected, delete_login=delete_login)
            except account.AccountError as e:
                out = e
        return out, conn, records, user, delete_login

    def test_deletes_records_user_and_login(self):
        out, conn, records, user, login = self.run_delete()
        self.assertEqual(out["deleted_records"], 3)
        records.assert_called_once_with(conn, 7)
        user.assert_called_once_with(conn, 7)
        login.assert_called_once_with(USERNAME)
        conn.commit.assert_called_once()
        conn.rollback.assert_not_called()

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
        out, conn, _, user, login = self.run_delete(deleted=4)
        self.assertIsInstance(out, account.AccountError)
        conn.rollback.assert_called_once()
        user.assert_not_called()
        login.assert_not_called()
        conn.commit.assert_not_called()

    def test_cognito_failure_keeps_everything(self):
        out, conn, _, _, _ = self.run_delete(delete_login=mock.Mock(side_effect=RuntimeError("AccessDenied")))
        self.assertIsInstance(out, account.AccountError)
        self.assertNotIn("AccessDenied", str(out))
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()


class CognitoDeleterTest(unittest.TestCase):
    def test_only_real_issuer(self):
        for issuer in ("http://127.0.0.1:9000/pool", "https://cognito-idp.ap-northeast-1.amazonaws.com/x",
                       "https://evil.example/ap-northeast-1_AbC"):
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
        tool = self.tools(delete_login=mock.Mock())["delete_my_account"]
        self.assertTrue(tool.annotations.destructive_hint)
        self.assertEqual(sorted(tool.input_schema["required"]), ["confirm", "expected_count"])


if __name__ == "__main__":
    unittest.main()
