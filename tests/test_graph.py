import json
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from robopilot.transport import ChatError
from robopilot.graph import run_turn
from robopilot.privacy import safe_text
from robopilot.session import Session
from robopilot.tools import Tool


def call(name="one", arg="{}", cid="id"):
    return {"type": "function", "id": cid, "function": {"name": name, "arguments": arg}}


def message(*requests):
    return {"role": "assistant", "content": None, "tool_calls": list(requests)}


STOP = {"role": "assistant", "content": "综合判断。"}


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.one = Mock(return_value={"读数": 10})
        self.two = Mock(return_value={"结果": True})
        self.tools = {"one": Tool(self.one, "第一项", {}),
                      "two": Tool(self.two, "第二项", {"query": {"type": "string", "maxLength": 12}})}
        self.trace = []

    def run_graph(self, *replies, **options):
        self.model = Mock(side_effect=replies)
        return run_turn("提问", [], [], self.tools, self.model, safe_text, self.trace.append, **options)

    def test_local_runtime_starts_without_online_dependencies(self):
        import subprocess
        import sys
        code = """import sys
sys.modules['langgraph'] = sys.modules['langsmith'] = None
from robopilot.session import Session
s = Session(db=':memory:')
try:
    s.ask('/check 只检查内存')
    assert s.last['calls'] == 1 and not s.last['online']
finally:
    s.close()
"""
        run = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, timeout=12)
        self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace"))

    def test_invalid_empty_tool_batch_is_not_accepted_as_a_final_answer(self):
        for batch in (False, {}, ""):
            with self.subTest(batch=batch), self.assertRaises(ChatError):
                self.run_graph(dict(STOP, tool_calls=batch))

    def test_parallel_turns_do_not_share_tools_or_readings(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(2)
        def turn(value):
            def read():
                barrier.wait(timeout=5)
                return {"读数": value}
            def decide(req):
                if req["messages"][-1]["role"] == "tool":
                    return STOP
                return message(call())
            result = run_turn("问题", [], [], {"one": Tool(read, "读数", {})}, decide, safe_text, lambda _: None)
            return result["evidence"]["one", "{}"]["读数"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(turn, [17, 23])), [17, 23])

    def test_model_can_stop_without_tools(self):
        result = self.run_graph(STOP)
        self.assertEqual((result["rounds"], result["answer"], result["calls"]), (1, "综合判断。", 0))
        self.one.assert_not_called()

    def test_pairing_and_dynamic_followup(self):
        result = self.run_graph(message(call()), message(call("two", '{"query":"温度"}', "b")), STOP)
        self.assertEqual(result["rounds"], 3)
        self.one.assert_called_once_with()
        self.two.assert_called_once_with(query="温度")
        reqs = self.model.call_args_list
        self.assertEqual(len(reqs[0].args[0]["messages"]), 2)
        self.assertEqual([m["tool_call_id"] for m in reqs[2].args[0]["messages"] if m["role"] == "tool"],
                         ["id", "b"])
        self.assertEqual(json.loads(reqs[1].args[0]["messages"][-1]["content"]), {"读数": 10})

    def test_repeated_arguments_share_readings_and_force_finish(self):
        result = self.run_graph(message(call(), call(cid="b")), message(call()), STOP)
        self.one.assert_called_once()
        self.assertEqual(len(result["evidence"]), 1)
        self.assertEqual(self.model.call_args.args[0]["tool_choice"], "none")
        with self.assertRaises(ChatError):
            self.run_graph(message(call()), message(call()), message(call()))

    def test_budget_distinct_arguments(self):
        replies = [message(call("two", json.dumps({"query": str(i)}))) for i in range(5)]
        result = self.run_graph(*replies, STOP, rounds=6)
        self.assertEqual(result["rounds"], 6)
        self.assertEqual(self.model.call_args.args[0]["tool_choice"], "none")
        self.assertEqual(self.two.call_count, 5)

    def test_uncapped_can_exceed_old_round_tool_and_recursion_limits(self):
        replies = [message(call("two", json.dumps({"query": str(i)}))) for i in range(32)]
        result = self.run_graph(*replies, STOP)
        self.assertEqual((result["rounds"], self.two.call_count), (33, 32))
        self.assertEqual(self.model.call_args.args[0]["tool_choice"], "auto")

    def test_limits_and_custom_output(self):
        self.run_graph(STOP, rounds=1, output=2300)
        request = self.model.call_args.args[0]
        self.assertEqual((request["tool_choice"], request["max_tokens"]), ("none", 2300))
        self.run_graph(message(call()), STOP, calls=1)
        self.assertEqual(self.model.call_args.args[0]["tool_choice"], "none")
        with self.assertRaises(ChatError):
            self.run_graph(message(call()), rounds=1)

    def test_reject_whole_batch_before_any_execution(self):
        for bad in (call("shell"), call(), call(arg='{"path":"secret"}', cid="b"),
                    call("two", '{"query":"a","query":"b"}', "b"),
                    call("two", '{"query":false}', "b"), call("two", '{"query":""}', "b"),
                    call("two", '{"query":"1234567890123"}', "b"), call(cid=" \n")):
            with self.subTest(bad=bad), self.assertRaises(ChatError):
                self.run_graph(message(call(), bad))
        with self.assertRaises(ChatError):
            self.run_graph(message(*[call(cid=str(i)) for i in range(13)]), calls=12)
        self.one.assert_not_called()
        self.two.assert_not_called()

    def test_failure_still_gives_other_tools_a_turn(self):
        self.one.side_effect = ValueError("private path")
        result = self.run_graph(message(call(), call("two", '{"query":"OK"}', "2")), STOP)
        self.assertIn("数据未知", str(result))
        self.assertNotIn("private path", str(result))
        self.two.assert_called_once()

    def test_cancel_when_response_in_flight(self):
        started, unblock = Event(), Event()

        def pause(request):
            started.set()
            unblock.wait(5)
            return message(call("get_gpu_info"))

        client = SimpleNamespace(send=Mock(side_effect=pause), model="fake", provider="fake", key="test-123456")
        s = Session(client, db=":memory:", save_history=True)
        self.addCleanup(s.close)
        errors = []

        def ask():
            try:
                s.ask("取消测试")
            except ChatError as e:
                errors.append(str(e))

        worker = Thread(target=ask)
        with patch.object(s, "_tools", return_value={"get_gpu_info": self.tools["one"]}):
            worker.start()
            self.assertTrue(started.wait(5))
            s.cancel()
            unblock.set()
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.one.assert_not_called()
            self.assertEqual(client.send.call_count, 1)
            self.assertIn("取消", str(errors))
            self.assertEqual(s.memory.sessions(), [])
            self.assertEqual(s.turns, [])

    def test_tool_output_and_model_secret_filtered(self):
        secret = "sk-" + "q" * 30
        self.one.return_value = {"结果": secret}
        result = self.run_graph(message(call()), STOP)
        self.assertNotIn(secret, str(result))
        self.assertNotIn(secret, str(self.model.call_args_list))
        with self.assertRaises(ChatError):
            self.run_graph({"role": "assistant", "content": secret})
