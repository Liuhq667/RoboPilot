import json
import unittest
from unittest.mock import patch
import warnings

from robopilot import transport as api


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.key = "unit-test-placeholder"
        self.https = self.enterContext(patch.object(api.http.client, "HTTPSConnection"))
        self.conn = self.https.return_value
        self.reply = self.conn.getresponse.return_value
        self.reply.status = 200
        self.reply.read.return_value = self.result({"role": "assistant", "content": "收到。"})
        self.payload = {"model": "deepseek-flash", "stream": False,
                        "messages": [{"role": "user", "content": "解释 disk-configuration"}]}

    @staticmethod
    def result(message, reason="stop"):
        return json.dumps({"choices": [{"message": message, "finish_reason": reason}]}).encode()

    def send(self):
        return api.post_chat(self.payload, self.key, provider="deepseek")

    def test_auth_header_only_and_no_false_positive_for_disk(self):
        self.send()
        self.https.assert_called_once_with("api.deepseek.com", timeout=45)
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/chat/completions"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + self.key)
        self.assertEqual(json.loads(kwargs["body"]), self.payload)
        self.assertNotIn(self.key.encode(), kwargs["body"])

    def test_pasted_key_blocked_even_in_nested_tool_results(self):
        for text in (self.key, "误粘贴 " + "sk-" + "x" * 20):
            self.payload["messages"] = [{"role": "tool", "content": text}]
            with self.assertRaises(api.ChatError) as error:
                self.send()
            self.assertNotIn(text, str(error.exception))
        self.https.assert_not_called()

    def test_no_redirect_no_retry_no_server_error_echo(self):
        for status in (302, 400, 401, 402, 403, 404, 422, 429, 500, 503):
            with self.subTest(status=status):
                self.conn.reset_mock()
                self.reply.status = status
                self.reply.read.return_value = self.key.encode()
                with self.assertRaises(api.ChatError) as error:
                    self.send()
                self.assertEqual(error.exception.status, status)
                self.assertNotIn(self.key, str(error.exception))
                self.reply.read.assert_not_called()
                self.conn.request.assert_called_once()
                self.conn.close.assert_called_once()

    def test_timeout_and_network_errors(self):
        for problem in (TimeoutError(self.key), OSError(self.key)):
            self.conn.request.side_effect = problem
            with self.assertRaises(api.ChatError) as error:
                self.send()
            self.assertNotIn(self.key, str(error.exception))

    def test_invalid_or_sensitive_reply(self):
        for data in (b"not json", b"{}", b'{"choices":[]}', b'{"error":"failed"}',
                     b'{"choices":[{"finish_reason":"length"}]}', b'{"choices":[null]}',
                     self.result({"content": self.key})):
            self.reply.read.return_value = data
            with self.assertRaises(api.ChatError) as error:
                self.send()
            self.assertNotIn(self.key, str(error.exception))

    def test_invalid_or_unrequested_tool_envelopes(self):
        self.payload["tools"] = [{"type": "function"}]
        for role, content, reason, call_id, allow in [
            ("user", None, "tool_calls", "1", True), ("assistant", [], "tool_calls", "1", True),
            ("assistant", None, "stop", "1", True), ("assistant", None, "tool_calls", self.key, True),
            ("assistant", None, "tool_calls", "1", False),
        ]:
            self.payload["tool_choice"] = "auto" if allow else "none"
            self.reply.read.return_value = self.result({
                "role": role, "content": content, "tool_calls": [{"id": call_id}]}, reason)
            with self.assertRaises(api.ChatError) as error:
                self.send()
            self.assertNotIn(self.key, str(error.exception))

    def test_redirected_input_cannot_read_secret(self):
        with patch("sys.stdin.isatty", return_value=False), patch("getpass.getpass") as read:
            with self.assertRaises(api.ChatError):
                api.read_api_key()
            read.assert_not_called()

    def test_hidden_input_required(self):
        def fallback(prompt):
            warnings.warn("unsafe terminal", api.getpass.GetPassWarning)
            self.fail("should stop before reading an echoed password")

        with (patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
              patch("getpass.getpass", side_effect=fallback)):
            with self.assertRaises(api.ChatError):
                api.read_api_key()
