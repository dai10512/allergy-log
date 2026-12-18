import unittest
from unittest import mock

from allergy_log import lambda_handler


class LambdaHandlerTest(unittest.TestCase):
    def setUp(self):
        self.cfg = mock.MagicMock(database_url="postgresql://secret-host/db", user_id=None)
        p = mock.patch("allergy_log.lambda_handler.get_config", return_value=self.cfg)
        p.start()
        self.addCleanup(p.stop)

    def test_empty_items_is_400(self):
        for event in ({}, {"items": {}}, {"items": None}):
            out = lambda_handler.handler(event, None)
            self.assertEqual(out["statusCode"], 400)
            self.assertIn("空", out["error"])

    def test_unexpected_error_hides_message(self):
        conn = mock.MagicMock()
        secret = "connection to server at secret-host failed: SELECT * FROM users"
        with mock.patch("allergy_log.lambda_handler._connection", return_value=conn), \
             mock.patch("allergy_log.repository.resolve_user_id", side_effect=RuntimeError(secret)), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR") as logs:
            out = lambda_handler.handler({"items": {"くしゃみ": 1}}, None)
        self.assertEqual(out["statusCode"], 500)
        self.assertNotIn("secret-host", str(out))
        self.assertNotIn("secret-host", "\n".join(logs.output))
        self.assertIn("RuntimeError", "\n".join(logs.output))
        conn.rollback.assert_called_once()

    def test_connect_failure_is_500(self):
        with mock.patch("allergy_log.lambda_handler._connection", side_effect=OSError("secret-host")), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR"):
            out = lambda_handler.handler({"items": {"くしゃみ": 1}}, None)
        self.assertEqual(out["statusCode"], 500)
        self.assertNotIn("secret-host", str(out))

    def test_rollback_failure_still_returns_500(self):
        conn = mock.MagicMock()
        conn.rollback.side_effect = Exception("closed")
        with mock.patch("allergy_log.lambda_handler._connection", return_value=conn), \
             mock.patch("allergy_log.repository.resolve_user_id", side_effect=RuntimeError("x")), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR"):
            out = lambda_handler.handler({"items": {"くしゃみ": 1}}, None)
        self.assertEqual(out["statusCode"], 500)


if __name__ == "__main__":
    unittest.main()
