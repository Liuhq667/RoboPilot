import json
import unittest
from unittest.mock import patch

from robopilot.transport import ChatError
from robopilot.providers import Client
from robopilot.session import Session


KEY = "unit-test-placeholder"
FLASH = "deepseek-flash"
PRO = "deepseek-v4-pro"


class ModelSwitchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"no_proxy": "*"}))
        self.https = self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection"))
        self.enterContext(patch("robopilot.transport.http.client.HTTPConnection",
                                side_effect=AssertionError("不应使用明文 HTTP")))
        self.enterContext(patch("robopilot.providers._vault", side_effect=AssertionError("不应读取凭据")))
        self.enterContext(patch("robopilot.providers.read_api_key",
                                side_effect=AssertionError("不应提示输入密钥")))
        self.response = self.https.return_value.getresponse.return_value
        self.session = self.make_session(Client("deepseek", FLASH, "test", KEY))

    def make_session(self, client=None):
        session = Session(client, db=":memory:")
        self.addCleanup(session.close)
        return session

    def reply(self, reported=None, content="模拟回答"):
        message = {"role": "assistant", "content": content}
        data = {"choices": [{"message": message, "finish_reason": "stop"}]}
        if reported is not None:
            data["model"] = reported
        self.response.status = 200
        self.response.read.return_value = json.dumps(data).encode()

    def payloads(self):
        calls = self.https.return_value.request.call_args_list
        return [json.loads(call.kwargs["body"]) for call in calls]

    def assert_unconfirmed(self, session):
        self.assertIsNone(session.client.reported_model)
        self.assertRegex(session.ask("/model"), "未[^。\\n]*(确认|报告|返回|提供|验证|上报|收到)")

    def test_status_and_candidates_are_local(self):
        s = self.session
        status = s.ask("/model")
        self.assertIn("deepseek", status.lower().replace(FLASH, ""))
        self.assertIn(FLASH, status)
        self.assert_unconfirmed(s)
        models = s.ask("/models")
        self.assertIn(FLASH, models)
        self.assertIn(PRO, models)
        self.assertNotIn(KEY, status + models)
        self.assertEqual(s.turns, [])
        self.https.assert_not_called()

    def test_switch_changes_request_preserves_conversation_and_resets_report(self):
        s = self.session
        self.reply("deepseek-flash-1234", "上一轮回答")
        s.ask("第一题")
        self.assertIn("deepseek-flash-1234", s.ask("/model"))
        s.ask("/model " + PRO)
        self.assertEqual(self.https.call_count, 1)
        self.assertEqual(s.client.provider, "deepseek")
        self.assertEqual(s.model, PRO)
        self.assertEqual(s.turns, [("第一题", "上一轮回答")])
        self.assert_unconfirmed(s)
        self.assertNotIn("deepseek-flash-1234", s.ask("/model"))
        self.reply("deepseek-v4-pro-1234")
        s.ask("第二题")
        first, second = self.payloads()
        self.assertEqual([first["model"], second["model"]], [FLASH, PRO])
        self.assertEqual([m["content"] for m in second["messages"] if m["role"] != "system"],
                         ["第一题", "上一轮回答", "第二题"])
        self.assertEqual(s.model, PRO)
        self.assertEqual(s.client.reported_model, "deepseek-v4-pro-1234")
        self.assertIn(s.client.reported_model, s.ask("/model"))
        self.assertNotIn(KEY, str(s.last))
        self.assertEqual(self.https.call_count, 2)

    def test_missing_metadata_cannot_be_inferred_from_answer(self):
        self.reply("deepseek-flash-1234")
        self.session.ask("上一轮")
        self.assertEqual(self.session.client.reported_model, "deepseek-flash-1234")
        self.reply(content="我是 deepseek-v4-pro-1234。")
        self.session.ask("谁在回答？")
        self.assert_unconfirmed(self.session)
        status = self.session.ask("/model")
        self.assertNotIn("deepseek-flash-1234", status)
        self.assertNotIn("deepseek-v4-pro-1234", status)
        self.assertEqual(self.session.model, FLASH)
        self.assertEqual(self.https.call_count, 2)

    def test_untrusted_response_metadata_cannot_become_a_displayed_model(self):
        s = self.session
        for unsafe in (KEY, "sk-" + "x" * 20, "\x1b[31mspoof", ["fake-id"]):
            with self.subTest(kind=type(unsafe).__name__):
                self.reply(unsafe)
                try:
                    answer = s.ask("测试返回的模型标识")
                except ChatError as error:
                    answer = str(error)
                self.assertIsNone(s.client.reported_model)
                self.assertEqual(s.model, FLASH)
                visible = answer + s.ask("/model") + s.ask("/history") + s.ask("/trace")
                for fragment in (KEY, "sk-" + "x" * 20, "spoof", "fake-id"):
                    self.assertNotIn(fragment, visible)

    def test_invalid_names_cannot_change_provider_model_or_history(self):
        s = self.session
        for invalid in ("https://example.com/v1", "deepseek v4", "deepseek\tv4",
                        KEY, "sk-" + "x" * 20):
            with self.subTest(name=invalid):
                with self.assertRaises(ChatError) as error:
                    s.ask("/model " + invalid)
                self.assertNotIn(invalid, str(error.exception))
                self.assertEqual((s.client.provider, s.model, s.client.model), ("deepseek", FLASH, FLASH))
        self.assertEqual(s.turns, [])
        self.https.assert_not_called()

    def test_custom_model_id_with_slash_is_data_and_keeps_endpoint(self):
        s = self.make_session(Client("custom", "org/model", "test", KEY,
                                     base_url="https://example.com/v1"))
        self.assertIn("org/model", s.ask("/model"))
        s.ask("/model other-org/another-model")
        self.assertEqual(s.model, "other-org/another-model")
        self.https.assert_not_called()
        self.reply("other-org/another-model-1234")
        s.ask("测试自定义模型")
        self.assertIn("example.com", str(self.https.call_args))
        self.assertEqual(self.https.return_value.request.call_args.args[1], "/v1/chat/completions")
        self.assertEqual(self.payloads()[0]["model"], "other-org/another-model")
        self.assertIn("other-org/another-model-1234", s.ask("/model"))

    def test_offline_commands_explain_how_to_start_online(self):
        offline = self.make_session()
        self.assertIn("选择模型", offline.ask("/model"))
        self.assertIn("添加 API", offline.ask("/model " + PRO))
        self.assertEqual(offline.mode, "offline")
        self.assertIsNone(offline.client)
        self.https.assert_not_called()
