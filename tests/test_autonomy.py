import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot.providers import Client
from robopilot.session import Session
from robopilot.tools import Tool
from robopilot.transport import ChatError
from tests.test_graph import call, message


MODEL = "gpt-6.3-astra"


def final(text, *refs, kind=None):
    content = {"kind": kind or ("report" if refs else "answer"), "text": text, "refs": refs}
    return {"role": "assistant", "content": json.dumps(content, ensure_ascii=False)}


def plan(goal, *steps, cid="plan"):
    return call("propose_plan", json.dumps(dict(goal=goal, steps=",".join(steps)), ensure_ascii=False), cid)


def response(reply, model=MODEL):
    items = [{"type": "function_call", "call_id": c["id"], **c["function"]}
             for c in reply.get("tool_calls", [])]
    if not items:
        items = [{"type": "message", "role": "assistant",
                  "content": [{"type": "output_text", "text": reply["content"]}]}]
    return {"status": "completed", "model": model, "output": items,
            "usage": {"input_tokens": 10, "output_tokens": 8, "total_tokens": 18}}


class AutonomyTests(unittest.TestCase):
    def setUp(self):
        self.client = Client("openai", MODEL, "test", "unit-test-placeholder")
        self.s = Session(self.client, db=":memory:")
        self.addCleanup(self.s.close)
        self.post = self.enterContext(patch("robopilot.providers.post_json"))
        self.cpu = Mock(return_value={"逻辑核心数": 16})
        self.ram = Mock(return_value={"可用内存": "12 GiB"})
        self.os = Mock(return_value={"发行版": "ubuntu", "发行版版本": "24.04"})
        self.tools = {"get_cpu_info": Tool(self.cpu, "处理器", {}),
                      "get_memory_info": Tool(self.ram, "内存", {}),
                      "get_system_info": Tool(self.os, "系统", {})}
        self.registry = patch.object(self.s, "_tools", return_value=self.tools)
        self.registry.start()
        self.addCleanup(self.registry.stop)

    def script(self, *replies):
        self.post.side_effect = [response(r) for r in replies]

    def body(self, index):
        return self.post.call_args_list[index].args[0]

    def test_model_decides_without_intent_rules_and_can_change_plan(self):
        for target in ("planning.analyze", "planning.rl_request", "planning.restrict",
                       "planning.check_observations", "graph.analyze", "project_commands.query"):
            self.enterContext(patch("robopilot." + target, side_effect=AssertionError(target)))
        self.script(message(plan("判断能否试跑", "get_cpu_info", "get_system_info"), call("get_cpu_info")),
                    message(plan("核对余量", "get_memory_info", cid="rev"), call("get_memory_info", cid="ram")),
                    final("可以先用小规模任务验证，尚未验证依赖。", "E1", "E2"))
        answer = self.s.ask("你觉得我电脑可以进行强化学习吗")
        self.assertIn("小规模", answer)
        self.assertNotIn("--training", answer)
        self.assertEqual(self.s.last["rounds"], 3)
        self.assertEqual(len(self.s.last["evidence"]), 2)
        self.assertNotIn("get_system_info", self.s.last["checklist"])
        self.assertIn("E1", self.body(1)["input"][-1]["output"])
        self.assertEqual(self.s.last["goal"], "核对余量")
        self.assertIn("12 GiB", answer)
        self.assertIn("模型计划", str(self.s.events))
        self.assertEqual(self.body(0)["text"]["format"]["type"], "json_schema")
        self.assertTrue(all(c.args[0]["model"] == MODEL for c in self.post.call_args_list))
        self.assertFalse(self.client._replay)
        self.os.assert_not_called()

    def test_same_question_can_clarify_or_inspect_without_keyword_routing(self):
        self.script(final("你的目标是什么？", kind="clarify"),
                    message(call("get_system_info")), final("请确认软件兼容性。", "E1"),
                    message(call("get_cpu_info")), final("建议降低并发。", "E1"))
        self.assertIn("目标", self.s.ask("帮我检查一下我的ubuntu系统"))
        self.os.assert_not_called()
        self.assertIn("24.04", self.s.ask("那就继续吧"))
        self.assertIn("降低并发", self.s.ask("那就继续吧"))
        self.assertIn("目标", str(self.body(1)["input"]))
        self.assertNotIn("24.04", str(self.body(3)["input"]))
        self.cpu.assert_called_once()
        self.os.assert_called_once()

    def test_invalid_plan_and_unauthorized_calls_block_entire_batch(self):
        for item in (plan("扩大权限", "inspect_training_run"), call("shell", cid="x"),
                     call("get_memory_info", '{"path":"run.csv"}', "x"),
                     call("local_inspection", '{"task":"project"}', "x")):
            self.script(message(call("get_cpu_info"), item))
            with self.assertRaises(ChatError):
                self.s.ask("麻烦看一下")
        self.cpu.assert_not_called()
        self.ram.assert_not_called()

    def test_only_and_denied_tool_permissions(self):
        for q in ("只检查内存", "不要读CPU，帮我看看状态"):
            self.script(message(call("get_cpu_info")))
            with self.assertRaises(ChatError):
                self.s.ask(q)
            self.assertNotIn("get_cpu_info", [t["name"] for t in self.body(-1)["tools"]])
        self.cpu.assert_not_called()

    def test_invented_or_failed_evidence_never_hides_real_readings(self):
        for reply in (final("不可信", "E8"), final("不可信", "E2"),
                      final("不可信，内存 999 GiB", "E1"), final("不可信"),
                      {"role": "assistant", "content": "不可信"}):
            self.ram.return_value = {"错误": "未取得数据"}
            self.script(message(call("get_cpu_info"), call("get_memory_info", cid="ram")), reply)
            answer = self.s.ask("还行吗")
            self.assertNotIn("不可信", answer)
            self.assertIn("16", answer)
            self.assertIn("证据不足", answer)

    def test_private_tools_not_exposed_and_secret_input_blocked(self):
        self.registry.stop()
        self.s.training = self.s.metrics = self.s.sim2real = "private-data"
        self.s.mcp_tools = {"unknown_plugin": Tool(self.cpu, "sensitive activity", {})}
        with self.assertRaises(ChatError):
            self.s.ask(self.client.key)
        self.s.ask("不要联网，看看内存")
        self.post.assert_not_called()
        self.script(final("好"))
        self.s.ask("可以开始了吗")
        body = self.body(0)
        names = {t["name"] for t in body["tools"]}
        self.assertTrue({"get_cpu_info", "get_system_info", "get_gpu_info", "local_inspection"} <= names)
        self.assertFalse(names & {"inspect_training_run", "inspect_metrics", "inspect_sim2real", "unknown_plugin"})
        for word in ("private-data", "不要联网", self.client.key):
            self.assertNotIn(word, str(body))

    def test_local_handoff_does_not_export_project_or_replay_it(self):
        with TemporaryDirectory() as tmp:
            self.s.project_root = tmp
            Path(tmp, "private_experiment.py").write_text("import stable_baselines3\n", encoding="utf8")
            self.script(message(call("local_inspection", '{"task":"project"}')), final("收到"))
            answer = self.s.ask("这套实现到底怎么练的")
            self.assertIn("项目源码", answer)
            self.assertIn("inspect_project", self.s.last["checklist"])
            self.assertEqual(self.post.call_count, 1)
            self.assertTrue(self.s.last["online"])
            self.s.ask("你好")
            self.assertNotIn("这套实现", str(self.body(1)))
            for word in (tmp, "private_experiment", "stable_baselines3"):
                self.assertNotIn(word, str([self.body(0), self.body(1)]))

    def test_different_or_absent_model_is_rejected_before_reading(self):
        for model in ("unexpected", None):
            self.post.side_effect = [response(message(call("get_cpu_info")), model)]
            with self.assertRaises(ChatError):
                self.s.ask("看看情况")
            self.assertFalse(self.client._replay)
        self.cpu.assert_not_called()

    def test_duplicate_reads_and_limits(self):
        self.script(message(call("get_cpu_info")), message(call("get_cpu_info", cid="again")),
                    final("建议试运行", "E1"))
        self.s.ask("先看情况")
        self.cpu.assert_called_once()
        self.assertEqual(self.body(2)["tool_choice"], "none")
        self.s.configure(rounds=1)
        self.script(message(call("get_memory_info")))
        with self.assertRaises(ChatError):
            self.s.ask("下一步呢")
        self.ram.assert_not_called()

    def test_plan_only_then_single_read_plan_and_receipt_are_distinct(self):
        self.script(message(plan("核对主机", "get_cpu_info", "get_memory_info")),
                    message(call("get_cpu_info")), final("已取得处理器信息。", "E1"))
        answer = self.s.ask("看实际情况吧")
        self.assertIn("未执行", answer)
        self.assertIn("核对主机", self.s.ask("/plan"))
        self.assertIn("模型计划", self.s.ask("/trace"))
        self.assertNotIn("核对主机", self.s.ask("/evidence"))
        self.assertEqual(len(self.s.last["evidence"]), 1)
        self.assertNotIn("ref", self.body(1)["input"][-1]["output"])
        self.assertEqual(self.s.last["calls"], 2)
        self.ram.assert_not_called()

    def test_reject_reused_id_and_keep_first_safe_reading(self):
        self.script(message(call("get_cpu_info")), message(call("get_memory_info")))
        with self.assertRaises(ChatError):
            self.s.ask("需要逐项查吗")
        self.ram.assert_not_called()
        self.assertIn("16", self.s.ask("/evidence"))
        self.assertFalse(self.s.turns)
        self.assertFalse(self.client._replay)

    def test_cancellation_prevents_next_send(self):
        self.cpu.side_effect = lambda: self.s.cancel() or {"逻辑核心数": 12}
        self.script(message(call("get_cpu_info")))
        with self.assertRaisesRegex(ChatError, "取消"):
            self.s.ask("还有多少余量")
        self.assertEqual(self.post.call_count, 1)
        self.assertFalse(self.client._replay)
        self.assertFalse(self.s.turns)

    def test_secret_and_local_paths_in_tool_return_never_replayed(self):
        for private in (self.client.key, "/home/private-token/experiments/weights.pt"):
            self.cpu.return_value = {"nested": [{"payload": private}]}
            self.script(message(call("get_cpu_info")), final("不可信", "E1"))
            result = self.s.ask("有多少余量")
            self.assertNotIn("不可信", result)
            self.assertNotIn(private, str(self.body(-1)))
            self.assertNotIn(private, self.s.ask("/evidence"))

    def test_error_log_events_are_local_only(self):
        self.tools["get_system_logs"] = Tool(lambda: {"事件": ["event-details"], "记录数": 6}, "日志", {})
        self.script(message(call("get_system_logs")), final("需要进一步核查。", "E1"))
        self.s.ask("有无异常")
        self.assertNotIn("event-details", str(self.body(-1)))
        self.assertIn("event-details", self.s.ask("/evidence"))

    def test_no_calls_for_private_inputs_or_local_data_history(self):
        self.s.archive = True
        self.s.ask("我的训练记录")
        self.s.ask("不要上传，检查我的电脑")
        self.s.ask("/check 内存")
        self.post.assert_not_called()
        self.assertFalse(self.s.turns)
        self.assertFalse(self.s.memory.sessions())
        self.s.ask("/remember 模型文件在 /home/private-token/experiments/weights.pt")
        self.s.ask("/remember 回答请简短")
        self.script(final("明白了"))
        self.s.ask("可以开始了吗")
        self.assertNotIn("private-token", str(self.body(-1)))
        self.assertIn("回答请简短", str(self.body(-1)))
        self.s.ask("/new")
        self.script(final("新对话"))
        self.s.ask("继续吗")
        self.assertNotIn("可以开始了吗", str(self.body(-1)))

    def test_strict_call_budget_and_no_escalation(self):
        self.s.configure(calls=1)
        self.script(message(plan("先核查", "get_cpu_info"), call("get_cpu_info")))
        with self.assertRaises(ChatError):
            self.s.ask("怎么安排比较好")
        self.cpu.assert_not_called()
        self.script(message(call("get_cpu_info")))
        with self.assertRaises(ChatError):
            self.s.ask("不要调用任何工具")
        self.cpu.assert_not_called()

    def test_planner_cannot_loop_or_expand_when_personal_limits_are_unset(self):
        self.script(*(message(plan(f"目标 {i}", "get_cpu_info", cid=f"p{i}")) for i in range(7)),
                    final("请说明要检查的内容", kind="clarify"))
        answer = self.s.ask("该做什么")
        self.assertIn("未执行", answer)
        self.assertEqual(self.post.call_count, 8)
        self.assertEqual(self.body(7)["tool_choice"], "none")
        self.cpu.assert_not_called()

    def test_unsubstantiated_report_and_no_model_switch(self):
        self.script(final("没有依据的判断", "E1"))
        self.assertNotIn("没有依据", self.s.ask("什么状态"))
        self.assertEqual(self.post.call_count, 1)
        self.assertIn("自主规划", self.s.ask("/model"))
        self.assertIn("自主规划", self.s.ask("/settings"))
        self.assertIn("只读", self.s.ask("/tools"))
        self.assertIn("本地规则", self.s.ask("/plan 这台机器怎样"))
        self.assertEqual(self.post.call_count, 1)


class AgentWindowTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_window_uses_agent_with_original_prompts(self):
        from textual.widgets import Markdown
        from robopilot.ui import PilotApp
        client = Client("openai", MODEL, "test", "unit-test-placeholder")
        session = Session(client, db=":memory:")
        self.addCleanup(session.close)
        app = PilotApp(session, chat_first=True)
        outputs = [response(message(call("get_system_info"))), response(final("核对系统兼容性。", "E1")),
                   response(message(call("get_memory_info"))), response(final("建议从小任务试跑。", "E1"))]
        with patch("robopilot.providers.post_json", side_effect=outputs), \
                patch("robopilot.project_commands.query", side_effect=AssertionError("旧路由")):
            async with app.run_test(size=(85, 30)) as pilot:
                for prompt, expected in (("帮我检查一下我的ubuntu系统", "核对系统兼容性"),
                                         ("你觉得我电脑可以进行强化学习吗", "小任务试跑")):
                    app.prompt.value = prompt
                    await pilot.press("enter")
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    result = list(app.query(Markdown))[-1].source
                    self.assertIn(expected, result)
                    self.assertIn("E1", result)
                    self.assertNotIn("--training", result)
                    self.assertTrue(session.last["online"])
