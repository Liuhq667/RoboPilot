import json
import ssl
import unittest
from unittest.mock import patch
import warnings

from robopilot import catalog, transport as api
from robopilot.providers import Client
from robopilot.session import Session


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.key = "unit-test-placeholder"
        self.enterContext(patch.dict("os.environ", {"HTTPS_PROXY": "http://proxy.example:3128"}, clear=True))
        self.https = self.enterContext(patch.object(api.http.client, "HTTPSConnection"))
        self.conn = self.https.return_value
        self.conn.getresponse.return_value.status = 200
        self.conn.getresponse.return_value.read.return_value = b'{"data":[{"id":"one"}]}'

    def post(self):
        return api.post_json({"input": "hello"}, self.key, "api.openai.com", "/v1/responses")

    def test_responses_and_catalog_tunnel_without_bearer_in_connect(self):
        self.post()
        self.https.assert_called_once_with("proxy.example", 3128, timeout=45)
        self.conn.set_tunnel.assert_called_once_with("api.openai.com", 443)
        self.assertEqual(self.conn.request.call_args.args, ("POST", "/v1/responses"))
        self.assertEqual(self.conn.request.call_args.kwargs["headers"]["Authorization"], "Bearer " + self.key)
        self.https.reset_mock()
        self.assertEqual(catalog.discover(Client("openai", "one", "test", self.key)), ["one"])
        self.https.assert_called_once_with("proxy.example", 3128, timeout=catalog.TIMEOUT)
        self.conn.set_tunnel.assert_called_once_with("api.openai.com", 443)
        self.assertEqual(self.conn.request.call_args.args, ("GET", "/v1/models"))

    def test_custom_port_lowercase_and_no_proxy(self):
        with patch.dict("os.environ", {"https_proxy": "http://localhost:8080/", "NO_PROXY": ".openai.com"}):
            self.post()
            self.https.assert_called_once_with("api.openai.com", timeout=45)
            self.conn.set_tunnel.assert_not_called()
            self.https.reset_mock()
            api.post_json({}, self.key, "notopenai.com:8443", "/api")
            self.https.assert_called_once_with("localhost", 8080, timeout=45)
            self.conn.set_tunnel.assert_called_once_with("notopenai.com", 8443)

    def test_bad_proxy_is_not_echoed_or_bypassed(self):
        for url in ("socks5://hidden:1080", "http://hidden@localhost", "http://localhost:hidden",
                    "http://[hidden", "http://localhost:8080/hidden"):
            with self.subTest(url=url), patch.dict("os.environ", {"HTTPS_PROXY": url}):
                with self.assertRaisesRegex(api.ChatError, "代理") as error:
                    self.post()
                self.assertNotIn("hidden", str(error.exception))
                self.https.assert_not_called()

    def test_failed_tunnel_never_sends_or_holds_budget_but_read_timeout_does(self):
        session = Session(Client("openai", "gpt-6.3-astra", "test", self.key), db=":memory:")
        self.addCleanup(session.close)
        self.conn.connect.side_effect = OSError(self.key)
        self.conn.getresponse.side_effect = TimeoutError(self.key)
        with self.assertRaisesRegex(api.ChatError, "代理") as error:
            session.ask("你好")
        self.assertNotIn(self.key, str(error.exception))
        self.https.assert_called_once()
        self.conn.request.assert_not_called()
        self.conn.close.assert_called_once()
        self.assertEqual(session.meter.monthly().held, 0)
        self.assertEqual(session.meter.monthly().count, 0)
        self.assertEqual(session.meter.turn.count, 0)
        self.conn.connect.side_effect = None
        with self.assertRaisesRegex(api.ChatError, "超时"):
            session.ask("你好")
        self.conn.request.assert_called_once()
        self.assertGreater(session.meter.monthly().held, 0)

    def test_failed_tls_does_not_send_or_retry_direct(self):
        with patch.dict("os.environ", {"ALL_PROXY": "http://localhost:3128"}, clear=True):
            self.conn.connect.side_effect = ssl.SSLCertVerificationError(self.key)
            with self.assertRaisesRegex(api.ChatError, "证书") as error:
                self.post()
        self.assertNotIn(self.key, str(error.exception))
        self.https.assert_called_once_with("localhost", 3128, timeout=45)
        self.conn.request.assert_not_called()
        self.conn.close.assert_called_once()

    def test_local_block_and_tls_setup_failure_leave_no_reservation(self):
        session = Session(Client("openai", "gpt-6.3-astra", "test", self.key), db=":memory:")
        self.addCleanup(session.close)
        self.https.side_effect = ssl.SSLError(self.key)
        for message in (self.key, "hello"):
            with self.subTest(message=message):
                request = {"messages": [{"role": "user", "content": message}], "max_tokens": 501}
                with self.assertRaises(api.ChatError) as error:
                    session.meter.send(request)
                self.assertNotIn(self.key, str(error.exception))
                self.assertEqual(session.meter.monthly().count, 0)
        self.https.assert_called_once()


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"no_proxy": "*"}))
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

    def test_escaped_and_foreign_credentials_are_blocked_before_connect(self):
        self.key = 'synthetic-"quoted"-key'
        for text in (self.key, "ghp_" + "Z" * 24, "Bearer " + "t" * 24):
            self.payload["messages"][0]["content"] = text
            with self.assertRaises(api.RequestNotSent):
                self.send()
        self.https.assert_not_called()

    def test_training_rows_blocked_before_network_even_after_json_escaping(self):
        for rows in ('{"mean_return":[7.3]}', "step,ep_rew_mean\n1,7.3"):
            for request in ({"messages": [{"role": "tool", "content": rows}]},
                            {"input": [{"type": "function_call_output", "output": rows}]}):
                with self.assertRaises(api.RequestNotSent):
                    api.post_json(request, self.key, "example.com", "/")
        self.https.assert_not_called()

    def test_invalid_local_input_is_not_a_billable_call(self):
        session = Session(Client("deepseek", "deepseek-flash", "test", self.key), db=":memory:")
        self.addCleanup(session.close)
        for malformed in (float("nan"), object(), "\ud800"):
            with self.assertRaises(api.RequestNotSent):
                session.meter.send(dict(self.payload, extra=malformed, max_tokens=300))
        self.assertEqual(session.meter.monthly().count, 0)
        self.https.assert_not_called()

    def test_oversized_json_with_valid_prefix_is_rejected(self):
        body = self.reply.read.return_value.ljust(2_000_000) + b"x"
        self.reply.read.side_effect = lambda size: body[:size]
        with self.assertRaises(api.ChatError):
            self.send()

    def test_missing_tool_replay_does_not_reserve_budget(self):
        session = Session(Client("openai", "gpt-6.3-astra", "test", self.key), db=":memory:")
        self.addCleanup(session.close)
        messages = [{"role": "assistant", "tool_calls": [{"id": "missing"}]},
                    {"role": "tool", "tool_call_id": "missing", "content": "{}"}]
        with self.assertRaises(api.RequestNotSent):
            session.meter.send({"messages": messages, "max_tokens": 500})
        self.assertEqual(session.meter.monthly().count, 0)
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
                     self.result({"role": "user", "content": "wrong role"}), self.result({"content": self.key})):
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
