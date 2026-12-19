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
            self.assertIn("どちらかが要ります", out["error"])

    def test_bad_shapes_are_400(self):
        for event in ({"items": "abc"}, {"items": ["くしゃみ"]}, "abc", {"symptoms": "abc"}, {"symptoms": [1]},
                      {"items": {"くしゃみ": "少しある"}, "note": 123}, {"items": {"くしゃみ": "少しある"}, "severity": "1e999"},
                      {"items": {"くしゃみ": "少しある"}, "severity": 1e999}):
            out = lambda_handler.handler(event, None)
            self.assertEqual(out["statusCode"], 400)

    def test_symptoms_only_passes_input_check(self):
        conn = mock.MagicMock()
        with mock.patch("allergy_log.lambda_handler._connection", return_value=conn), \
             mock.patch("allergy_log.repository.resolve_user_id", side_effect=RuntimeError("x")), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR"):
            out = lambda_handler.handler({"items": {}, "symptoms": ["くしゃみ"]}, None)
        self.assertEqual(out["statusCode"], 500)  # 入力の確かめは通り、その先で止まった

    def test_config_error_is_500(self):
        for err in (SystemExit("POSTGRES_PASSWORD がダミー"), KeyError("POSTGRES_PASSWORD")):
            with mock.patch("allergy_log.lambda_handler.get_config", side_effect=err), \
                 self.assertLogs("allergy_log.lambda_handler", level="ERROR") as logs:
                out = lambda_handler.handler({"items": {"くしゃみ": "少しある"}}, None)
            self.assertEqual(out["statusCode"], 500)
            self.assertNotIn("POSTGRES", str(out) + "\n".join(logs.output))
            self.assertIn("何も記録していません", out["error"])

    def test_unexpected_error_hides_message(self):
        conn = mock.MagicMock()
        secret = "connection to server at secret-host failed: SELECT * FROM users"
        with mock.patch("allergy_log.lambda_handler._connection", return_value=conn), \
             mock.patch("allergy_log.repository.resolve_user_id", side_effect=RuntimeError(secret)), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR") as logs:
            out = lambda_handler.handler({"items": {"くしゃみ": "少しある"}}, None)
        self.assertEqual(out["statusCode"], 500)
        self.assertNotIn("secret-host", str(out))
        self.assertNotIn("secret-host", "\n".join(logs.output))
        self.assertIn("RuntimeError", "\n".join(logs.output))
        self.assertRegex(logs.output[0], r"\(\w+\.py:\d+\)")
        for r in logs.records:
            self.assertNotIn("secret-host", r.getMessage())
            self.assertIsNone(r.exc_info)
        conn.rollback.assert_called_once()

    def test_connect_failure_is_500(self):
        with mock.patch("allergy_log.lambda_handler._connection", side_effect=OSError("secret-host")), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR"):
            out = lambda_handler.handler({"items": {"くしゃみ": "少しある"}}, None)
        self.assertEqual(out["statusCode"], 500)
        self.assertNotIn("secret-host", str(out))

    def test_rollback_failure_still_returns_500(self):
        conn = mock.MagicMock()
        conn.rollback.side_effect = Exception("closed")
        with mock.patch("allergy_log.lambda_handler._connection", return_value=conn), \
             mock.patch("allergy_log.repository.resolve_user_id", side_effect=RuntimeError("x")), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR"):
            out = lambda_handler.handler({"items": {"くしゃみ": "少しある"}}, None)
        self.assertEqual(out["statusCode"], 500)
        conn.rollback.assert_called_once()

    def test_place_lookup_failure_is_502_and_logged(self):
        conn = mock.MagicMock()
        with mock.patch("allergy_log.lambda_handler._connection", return_value=conn), \
             mock.patch("allergy_log.repository.resolve_user_id", return_value=1), \
             mock.patch("allergy_log.lambda_handler.record_place", side_effect=OSError("secret-host")), \
             self.assertLogs("allergy_log.lambda_handler", level="ERROR") as logs:
            out = lambda_handler.handler({"items": {"くしゃみ": "少しある"}, "place": "那覇市"}, None)
        self.assertEqual(out["statusCode"], 502)
        self.assertNotIn("secret-host", str(out) + "\n".join(logs.output))

    def test_success_is_200(self):
        conn = mock.MagicMock()
        with mock.patch("allergy_log.lambda_handler._connection", return_value=conn), \
             mock.patch("allergy_log.repository.resolve_user_id", return_value=1), \
             mock.patch("allergy_log.lambda_handler.record_place", return_value=(None, None)), \
             mock.patch("allergy_log.lambda_handler.record_symptom", return_value={"id": 9}) as rec:
            out = lambda_handler.handler({"items": {"くしゃみ": "少しある"}}, None)
        self.assertEqual(out, {"statusCode": 200, "id": 9, "place": None})
        self.assertEqual(rec.call_args.kwargs["items"], {"くしゃみ": "mild"})


if __name__ == "__main__":
    unittest.main()
