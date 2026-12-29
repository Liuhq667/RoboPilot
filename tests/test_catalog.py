import http.client
import json
import unittest
from unittest.mock import Mock, patch

from robopilot.transport import ChatError, ENDPOINTS
from robopilot import catalog
from robopilot.providers import Client, PROVIDERS


KEY = "unit-test-placeholder"


def client(provider="deepseek", base_url=None):
    return Client(provider, "test-model", "test", KEY, base_url=base_url)


def response(data=None, status=200):
    reply = Mock(status=status)
    reply.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
    return reply


def page(*ids, **extra):
    return response({"data": [{"id": name} for name in ids], **extra})


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"no_proxy": "*"}))
        self.https = self.enterContext(patch("robopilot.catalog.http.client.HTTPSConnection"))
        self.enterContext(patch("robopilot.catalog.http.client.HTTPConnection",
                                side_effect=AssertionError("禁止连接明文接口")))
        self.conn = self.https.return_value

    def test_known_services_query_only_their_models_endpoint(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                self.https.reset_mock()
                self.conn.getresponse.return_value = page("one", "two", "one")
                self.assertEqual(catalog.discover(client(provider)), ["one", "two"])
                host, chat = ENDPOINTS[provider]
                self.https.assert_called_once_with(host, timeout=catalog.TIMEOUT)
                args, kwargs = self.conn.request.call_args
                self.assertEqual(args, ("GET", chat.removesuffix("/chat/completions") + "/models"))
                self.assertIsNone(kwargs.get("body"))
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + KEY)
                self.assertNotIn(KEY, str(args))
                self.conn.close.assert_called_once()

    def test_cannot_move_bound_key_to_another_catalog(self):
        for model in (client(), client("custom", "https://example.com/v1")):
            model.provider = "custom"
            model.base_url = "https://other.example/v1"
            self.conn.getresponse.return_value = page("one")
            with self.assertRaises(ChatError):
                catalog.discover(model)
            self.https.assert_not_called()

    def test_metadata_filters_only_incompatible_entries(self):
        rows = [
            {"id": "deepseek-flash", "input_modalities": ["text", "image"],
             "output_modalities": ["text"], "api_capabilities": {"anthropic_messages": {}}},
            {"id": "deepseek-v4-pro"},
            {"id": "input", "input_modalities": ["audio"]},
            {"id": "output", "architecture": {"output_modalities": ["image"]}},
            {"id": "nontool", "supports_tools": False},
            {"id": "chat", "capabilities": {"function_calling": False}},
            {"id": "no-chat", "api_capabilities": {"chat_completions": {"tool_calls": False}}},
            {"id": "plain", "supported_parameters": ["max_tokens", "temperature"]},
            {"id": "multimodal", "supported_parameters": ["tools"]},
            {"id": "text-embedding-3-large"}, {"id": "gpt-image-1"}, {"id": "whisper-1"},
        ]
        self.conn.getresponse.return_value = response({"data": rows})
        self.assertEqual(catalog.discover(client()), ["deepseek-flash", "deepseek-v4-pro", "multimodal"])

    def test_official_responses_models_and_chat_only_services(self):
        self.conn.getresponse.return_value = response({"data": [
            {"id": "gpt-6.3-astra", "api_capabilities": {"chat_completions": False, "responses": True}},
            {"id": "gpt-6.2-sol", "api_capabilities": {"responses": {"tools": True}}},
            {"id": "gpt-6.1-terra", "api_capabilities": {"responses": False}},
            {"id": "gpt-6-luna", "api_capabilities": {"responses": {"tools": False}}},
            {"id": "gpt-4.1", "api_capabilities": {"chat_completions": True}},
        ]})
        self.assertEqual(catalog.discover(client("openai")), ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-4.1"])
        self.assertNotIn("gpt-6.3-astra", catalog.discover(client("custom", "https://example.com/v1")))

    def test_custom_endpoint_does_not_follow_foreign_links_or_expose_keys(self):
        model = client("custom", "https://example.com:8443/compatible/v1/chat/completions")
        self.conn.getresponse.return_value = page(
            KEY, "sk-" + "x" * 20, "bad model", "evil\x1b", "a/../b", "x" * 161, None, ["oops"],
            "https://other.example", "org/version:2", next="https://other.example/models",
        )
        self.assertEqual(catalog.discover(model), ["org/version:2"])
        self.https.assert_called_once_with("example.com:8443", timeout=catalog.TIMEOUT)
        self.assertEqual(self.conn.request.call_args.args, ("GET", "/compatible/v1/models"))
        self.https.reset_mock()
        model.base_url = "https://example.com/" + KEY
        with self.assertRaises(ChatError):
            catalog.discover(model)
        self.https.assert_not_called()

    def test_redirects_auth_and_http_errors_are_not_retried(self):
        for code in (302, 401, 403, 429, 503):
            with self.subTest(status=code):
                self.https.reset_mock()
                reply = response({"message": KEY}, status=code)
                self.conn.getresponse.return_value = reply
                with self.assertRaises(ChatError) as failure:
                    catalog.discover(client("qwen"))
                self.assertEqual(failure.exception.status, code)
                self.assertNotIn(KEY, str(failure.exception))
                self.assertEqual(self.https.call_count, 1)
                reply.read.assert_not_called()

    def test_no_raw_service_content_or_transport_error_in_local_error(self):
        oversized = response(b" " * (catalog.MAX_BYTES + 1))
        for bad in (TimeoutError(KEY), OSError(KEY), http.client.BadStatusLine(KEY),
                    response(KEY.encode()), response({"error": KEY}), response({"data": {}}),
                    page(), page(KEY), oversized):
            self.conn.getresponse.side_effect = [bad]
            with self.assertRaises(ChatError) as failure:
                catalog.discover(client())
            self.assertNotIn(KEY, str(failure.exception))
        oversized.read.assert_called_once_with(catalog.MAX_BYTES + 1)

    def test_openai_after_uses_encoded_last_id_and_keeps_order(self):
        self.conn.getresponse.side_effect = [
            page("first", "org/name:1", has_more=True, last_id="org/name:1", next="https://other.example"),
            page("first", "last", has_more=False),
        ]
        self.assertEqual(catalog.discover(client("openai")), ["first", "org/name:1", "last"])
        self.assertEqual([c.args[1] for c in self.conn.request.call_args_list],
                         ["/v1/models", "/v1/models?after=org%2Fname%3A1"])
        self.assertEqual([c.args[0] for c in self.https.call_args_list], ["api.openai.com"] * 2)

    def test_bad_cursor_or_failed_later_page_preserves_only_known_ids(self):
        first = page("first", has_more=True, last_id="first")
        for replies in ([page("first", has_more=True, last_id=KEY)],
                        [first, TimeoutError(KEY)], [first, first]):
            self.conn.getresponse.side_effect = replies
            result = catalog.discover(client("openai"))
            self.assertEqual(result, ["first"])
        self.conn.getresponse.side_effect = [first, response(status=403)]
        with self.assertRaises(ChatError) as failure:
            catalog.discover(client("openai"))
        self.assertEqual(failure.exception.status, 403)

    def test_pagination_limit_prevents_unbounded_requests(self):
        expected = [f"model-{i}" for i in range(catalog.MAX_PAGES)]
        self.conn.getresponse.side_effect = [page(i, has_more=True, last_id=i) for i in expected]
        result = catalog.discover(client("openai"))
        self.assertEqual(result, expected)
        self.assertEqual(self.https.call_count, catalog.MAX_PAGES)

    def test_qwen_fallback_stays_on_same_host_and_parses_native_metadata(self):
        self.conn.getresponse.side_effect = [
            response(status=404),
            response({"success": True, "output": {"total": 3, "page_no": 1, "page_size": 2, "models": [
                {"model": "qwen-plus", "features": ["function-calling"],
                 "inference_metadata": {"response_modality": ["Text"]}},
                {"model": "image-only", "inference_metadata": {"response_modality": ["Image"]}},
            ]}}),
            response({"success": True, "output": {"total": 3, "page_no": 2, "page_size": 2,
                                                  "models": [{"model": "plain", "features": ["cache"]}]}}),
        ]
        self.assertEqual(catalog.discover(client("qwen")), ["qwen-plus"])
        self.assertEqual([c.args[0] for c in self.https.call_args_list], ["dashscope.aliyuncs.com"] * 3)
        paths = [c.args[1] for c in self.conn.request.call_args_list]
        self.assertEqual(paths[0], "/compatible-mode/v1/models")
        self.assertIn("/api/v1/models?features=function-calling", paths[1])
        self.assertIn("page_no=2&page_size=2", paths[2])
