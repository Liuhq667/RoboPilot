import json
import unittest
from unittest.mock import patch

from robopilot.transport import ChatError
from robopilot.graph import run_turn
from robopilot.privacy import safe_text
from robopilot.providers import Client, MODEL_OPTIONS, PROVIDERS, uses_responses
from robopilot.tools import Tool
from tests.test_graph import call, message, STOP


KEY = "fake-testing-key"
PRIVATE = "private-marker"
REQUEST = {"messages": [{"role": "user", "content": "提问"}], "max_tokens": 501}
CHAT_FINAL = {"choices": [{"message": STOP}]}
OUTPUT = {"role": "assistant", "type": "message", "phase": "final_answer",
          "content": [{"type": "output_text", "text": STOP["content"]}]}
RESPONSE_FINAL = {"status": "completed", "output": [OUTPUT]}


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"no_proxy": "*"}))
        self.http = self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection"))
        self.conn = self.http.return_value
        self.reply = self.conn.getresponse.return_value
        self.reply.status = 200
        self.tools = {"one": Tool(lambda: {"读数": 7}, "第一项", {})}

    def responses(self, *payloads):
        self.reply.read.side_effect = [json.dumps(payload).encode() for payload in payloads]

    def body(self, index=-1):
        return json.loads(self.conn.request.call_args_list[index].kwargs["body"])

    def run_tool_graph(self, client, first, last):
        self.responses(first, last)
        trace, sizes, usages = [], [], []

        def decide(request):
            reply = client.send(request)
            self.assertNotIn(PRIVATE, repr((request, reply, client, client.last_usage)))
            sizes.append(client.reasoning_bytes())
            usages.append(client.last_usage)
            return reply

        result = run_turn("提问", [], [], self.tools, decide, safe_text, trace.append, rounds=2, output=4096)
        self.assertEqual(result["answer"], STOP["content"])
        self.assertNotIn(PRIVATE, repr((trace, result)))
        self.assertGreater(sizes[0], 0)
        self.assertEqual(sizes[1], 0)
        self.assertIsNone(usages[1])
        self.assertEqual(self.body()["tool_choice"], "none")
        self.assertNotIn(KEY, repr(self.body()))
        return usages[0]

    def test_key_cannot_be_reused_with_different_builtin_or_changed_url(self):
        for prefix in ("sk-proj-", "sk-svcacct-", "sk-tp-"):
            with self.assertRaises(ChatError):
                Client("deepseek", "model", "test", prefix + "x" * 20)
        client = Client("custom", "model", "test", KEY, "https://api.example.com/v1")
        client.base_url = "https://other.example.com/v1"
        self.responses(CHAT_FINAL)
        with self.assertRaises(ChatError):
            client.send(REQUEST)
        self.http.assert_not_called()

    def test_deepseek_and_qwen_replay_only_on_tool_turn(self):
        first = {"choices": [{"message": dict(message(call()), reasoning_content=PRIVATE)}],
                 "usage": {"prompt_tokens": 20, "completion_tokens": 9, "extra": KEY,
                           "completion_tokens_details": {"reasoning_tokens": 7, "secret": PRIVATE}}}
        for provider in ("deepseek", "qwen"):
            with self.subTest(provider=provider):
                client = Client(provider, PROVIDERS[provider][2], "test", KEY, thinking=True)
                usage = self.run_tool_graph(client, first, CHAT_FINAL)
                self.assertEqual(usage, {"prompt_tokens": 20, "completion_tokens": 9,
                                         "completion_tokens_details": {"reasoning_tokens": 7}})
                self.assertEqual(self.body()["messages"][-2]["reasoning_content"], PRIVATE)
                self.assertEqual(self.body()["messages"][-1]["role"], "tool")
                if provider == "deepseek":
                    self.assertEqual(self.body()["thinking"], {"type": "enabled"})
                    self.assertEqual(self.body()["reasoning_effort"], "high")
                else:
                    self.assertTrue(self.body()["enable_thinking"])
                    self.assertEqual(self.body()["max_completion_tokens"], 4096)
                self.assertEqual(self.http.call_args.kwargs["timeout"], 180)
                self.responses(CHAT_FINAL)
                client.send(REQUEST)
                self.assertNotIn(PRIVATE, repr(self.body()))

    def test_always_reasoning_models_keep_only_current_tool_receipts(self):
        first = {"choices": [{"message": dict(message(call()), reasoning_content=PRIVATE)}]}
        for provider in ("kimi", "zhipu", "minimax", "tencent_cn", "tencent_sg", "tencent_plan"):
            with self.subTest(provider=provider):
                client = Client(provider, PROVIDERS[provider][2], "test", KEY)
                self.run_tool_graph(client, first, CHAT_FINAL)
                self.assertEqual(self.body()["messages"][-2]["reasoning_content"], PRIVATE)
                if not provider.startswith("tencent_"):
                    client.thinking = True
                    self.responses(CHAT_FINAL)
                    client.send(REQUEST)
                    self.assertEqual(self.body()["reasoning_effort"], "high")
                    self.assertNotIn(PRIVATE, repr(self.body()))

    def test_gpt6_responses_preserve_phase_encrypted_item_and_call_id(self):
        client = Client("openai", "gpt-6.3-astra", "test", KEY, thinking=True)
        write = {"cached_tokens": 2, "cache_write_tokens": 3,
                 "cache_write_tokens_details": {"ttl_30m_tokens": 3}}
        usage = {"input_tokens": 11, "input_tokens_details": write, "output_tokens": 10,
                 "output_tokens_details": {"reasoning_tokens": 6}}
        first = {"status": "completed", "usage": usage, "output": [
            {"type": "reasoning", "id": "rs_1", "encrypted_content": PRIVATE, "summary": []},
            {"type": "message", "id": "msg_1", "phase": "commentary", "role": "assistant",
             "content": [{"type": "output_text", "text": "检查中"}]},
            {"type": "function_call", "id": "fc_1", "call_id": "call_1",
             "name": "one", "arguments": "{}"},
        ]}
        self.assertEqual(self.run_tool_graph(client, first, RESPONSE_FINAL), usage)
        body = self.body()
        self.assertFalse(body["store"])
        self.assertNotIn("previous_response_id", body)
        self.assertEqual(body["reasoning"], {"effort": "high"})
        self.assertEqual(body["tools"][0]["name"], "one")
        self.assertEqual(body["input"][-4]["encrypted_content"], PRIVATE)
        self.assertEqual(body["input"][-3]["phase"], "commentary")
        self.assertEqual(body["input"][-2]["type"], "function_call")
        self.assertEqual(body["input"][-1]["type"], "function_call_output")
        self.assertEqual(body["input"][-1]["call_id"], "call_1")
        self.assertEqual(json.loads(body["input"][-1]["output"]), {"读数": 7})

    def test_deepseek_history_is_quoted_without_forging_past_reasoning(self):
        client = Client("deepseek", "deepseek-flash", "test", KEY, thinking=True)
        history = [{"role": "user", "content": "过去的问题"}, STOP]
        first = {"choices": [{"message": dict(message(call()), reasoning_content=PRIVATE)}]}
        self.responses(first, CHAT_FINAL)
        result = run_turn("新问题", history, [], self.tools, client.send, safe_text, lambda _: None)
        self.assertEqual(result["messages"][1:3], history)
        self.assertNotIn(PRIVATE, repr(result))
        sent = self.body()["messages"]
        self.assertEqual([m["role"] for m in sent], ["system", "user", "assistant", "tool"])
        self.assertIn(STOP["content"], sent[1]["content"])
        self.assertTrue(sent[1]["content"].endswith("新问题"))
        self.assertEqual(sent[2]["reasoning_content"], PRIVATE)

    def test_every_candidate_has_explicit_normal_mode(self):
        for provider, models in MODEL_OPTIONS.items():
            self.assertEqual(models[0], PROVIDERS[provider][2])
            for model in models:
                with self.subTest(model=model):
                    client = Client(provider, model, "test", KEY)
                    if provider.startswith("tencent_"):
                        with self.assertRaises(ChatError):
                            client.validate_thinking(True)
                    else:
                        client.validate_thinking(True)
                    self.responses(RESPONSE_FINAL if provider == "openai" else CHAT_FINAL)
                    self.assertEqual(client.send(REQUEST), STOP)
                    if provider == "openai":
                        effort = "low" if model in ("gpt-6.2-sol", "gpt-6.3-astra") else "none"
                        self.assertEqual(self.body()["reasoning"]["effort"], effort)
                    elif provider == "qwen":
                        self.assertFalse(self.body()["enable_thinking"])
                    elif provider in ("kimi", "minimax", "zhipu"):
                        self.assertEqual(self.body()["reasoning_effort"], "low")
                    elif provider.startswith("tencent_"):
                        self.assertNotIn("reasoning_effort", self.body())
                    else:
                        self.assertEqual(self.body()["thinking"], {"type": "disabled"})

    def test_saved_legacy_ids_and_custom_keep_their_chat_endpoint(self):
        self.responses(CHAT_FINAL, CHAT_FINAL, CHAT_FINAL)
        Client("openai", "gpt-4.1-mini", "test", KEY).send(REQUEST)
        self.assertEqual(self.conn.request.call_args.args[1], "/v1/chat/completions")
        self.assertEqual(self.body()["max_completion_tokens"], 501)
        Client("qwen", "qwen-plus", "test", KEY, thinking=True).send(REQUEST)
        self.assertEqual(self.body()["thinking_budget"] + self.body()["max_tokens"], 501)
        self.assertFalse(uses_responses("custom", "gpt-6.3-astra"))
        Client("custom", "gpt-6.3-astra", "test", KEY, "https://example.org/v2").send(REQUEST)
        self.assertEqual(self.conn.request.call_args.args[1], "/v2/chat/completions")
        self.assertNotIn("reasoning", self.body())

    def test_replayed_fields_keep_their_own_position_across_several_tool_rounds(self):
        client = Client("deepseek", "deepseek-flash", "test", KEY, thinking=True)
        self.tools["two"] = Tool(lambda: {"读数": 9}, "第二项", {})
        self.responses(*[
            {"choices": [{"message": dict(message(call(name, cid=name)), reasoning_content=PRIVATE + name)}]}
            for name in self.tools
        ], CHAT_FINAL)
        result = run_turn("提问", [], [], self.tools, client.send, safe_text, lambda _: None)
        self.assertNotIn(PRIVATE, repr(result))
        self.assertNotIn(PRIVATE, repr(self.body(0)))
        self.assertNotIn(PRIVATE + "two", repr(self.body(1)))
        self.assertEqual([m["reasoning_content"] for m in self.body()["messages"] if m.get("tool_calls")],
                         [PRIVATE + "one", PRIVATE + "two"])
        self.assertEqual(client.reasoning_bytes(), 0)

    def test_unknown_thinking_format_rejected_before_network(self):
        for provider, model, base in (("custom", "gpt-6.3-astra", "https://example.org"),
                                      ("openai", "gpt-4.1-mini", None), ("qwen", "other", None)):
            client = Client(provider, model, "test", KEY, base, thinking=True)
            with self.assertRaisesRegex(ChatError, "深度思考"):
                client.send(REQUEST)
            self.assertIsNone(client.last_usage)
        self.http.assert_not_called()

    def test_incomplete_calls_record_usage_and_http_failure_does_not_reuse_it(self):
        for provider, payload in (("deepseek", {"choices": [{"finish_reason": "length"}]}),
                                  ("openai", {"status": "incomplete"})):
            client = Client(provider, PROVIDERS[provider][2], "test", KEY)
            self.responses(dict(payload, usage={"total_tokens": 98, "extra": KEY, "input_tokens": -1}))
            self.reply.status = 200
            with self.assertRaises(ChatError):
                client.send(REQUEST)
            self.assertEqual(client.last_usage, {"total_tokens": 98})
            self.reply.status = 429
            with self.assertRaises(ChatError):
                client.send(REQUEST)
            self.assertIsNone(client.last_usage)

    def test_model_switch_clears_replay_and_rejects_cross_turn_tool_output(self):
        client = Client("openai", "gpt-6.2-sol", "test", KEY, thinking=True)
        first = {"status": "completed", "output": [
            {"type": "reasoning", "encrypted_content": PRIVATE, "summary": []},
            {"type": "function_call", "name": "one", "arguments": "{}", "call_id": "call_1"},
        ]}
        self.responses(first)
        assistant = client.send(dict(REQUEST, tools=[self.tools["one"].schema("one")]))
        self.assertGreater(client.reasoning_bytes(), 0)
        client.select_model("gpt-6.3-astra")
        self.assertEqual(client.reasoning_bytes(), 0)
        tool = {"role": "tool", "tool_call_id": "call_1", "content": "{}"}
        with self.assertRaises(ChatError):
            client.send(dict(REQUEST, messages=[*REQUEST["messages"], assistant, tool]))
        self.assertEqual(self.conn.request.call_count, 1)

    def test_reject_sensitive_or_invalid_responses_output(self):
        client = Client("openai", "gpt-6.3-astra", "test", KEY)
        for item in ({"type": "shell_call"}, {"type": "reasoning"}, [],
                     dict(OUTPUT, content=[{"type": "output_text", "text": KEY}])):
            self.responses(dict(RESPONSE_FINAL, output=[item], usage={"output_tokens": 7}))
            with self.assertRaises(ChatError) as error:
                client.send(REQUEST)
            self.assertNotIn(KEY, str(error.exception))
            self.assertEqual(client.last_usage, {"output_tokens": 7})
