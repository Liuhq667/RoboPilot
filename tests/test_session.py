from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from robopilot.transport import ChatError, ENDPOINTS
from robopilot.__main__ import main, parse
from tests.evaluation import evaluate
from tests.support import FIXTURES, fixture_session
from robopilot.providers import Client, PROVIDERS, manage_key, resolve, _vault
from robopilot.session import Session
from tests.test_graph import call, message, STOP


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.dir = self.enterContext(TemporaryDirectory())
        self.db = Path(self.dir) / "test.sqlite3"
        self.client = SimpleNamespace(model="x", key="only-testing123", provider="deepseek",
                                      send=Mock(return_value=STOP))
        self.http = self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection"))

    def session(self, client=None, **options):
        s = fixture_session(client, db=self.db, **options)
        self.addCleanup(s.close)
        return s

    def test_long_term_memory_explicit_isolated_selective_deletion(self):
        s = self.session(self.client)
        s.ask("/remember 我在开发轮腿")
        s.ask("/remember 我在开发轮腿")
        other = self.session()
        self.assertNotIn("轮腿", other.ask("/memory"))
        other.ask("/remember 离线测试")
        self.assertIn("未找到", s.ask("/forget 2"))
        resumed = self.session(self.client)
        self.assertEqual(len(resumed.memory.notes()), 1)
        resumed.ask("检查消息")
        request = str(self.client.send.call_args)
        self.assertIn("我在开发轮腿", request)
        self.assertNotIn("离线测试", request)
        resumed.ask("/forget 1")
        self.assertEqual(s.memory.notes(), [])
        self.assertEqual(s.memory.sessions(), [])

    def test_history_disabled_and_archive_opt_in(self):
        s = self.session()
        s.ask("你好")
        self.assertFalse(s.memory.sessions())
        a = self.session(save_history=True)
        a.ask("机器人诊断")
        self.assertTrue(a.chat_id)
        a.ask("/new")
        self.assertFalse(a.turns)
        b = self.session(save_history=True)
        b.ask("/resume 1")
        self.assertIn("8/10", b.ask("/history"))
        c = self.session(self.client, save_history=True)
        for op in ("/resume 1", "/delete 1"):
            with self.assertRaises(ChatError):
                c.ask(op)
        b.ask("/clear")
        self.assertFalse(b.turns)
        self.assertEqual(a.memory.sessions(), [])

    def test_real_client_simulated_https_roundtrip(self):
        client = Client("deepseek", "deepseek-flash", "test", self.client.key)
        s = self.session(client)
        reply = self.http.return_value.getresponse.return_value
        reply.status = 200
        reply.read.side_effect = [
            json.dumps({"choices": [{"message": msg, "finish_reason": reason}]}).encode()
            for msg, reason in [(message(call("diagnose_robot")), "tool_calls"), (STOP, "stop")]
        ]
        answer = s.ask("机器人诊断")
        self.assertIn("本地快照", answer)
        reqs = self.http.return_value.request.call_args_list
        self.assertEqual(len(reqs), 2)
        first, second = [json.loads(req.kwargs["body"]) for req in reqs]
        self.assertNotIn("8/10", str(first))
        self.assertIn("8/10", str(second))
        self.assertNotIn(client.key, str(s.last))
        self.assertIn("diagnose_robot", s.ask("/trace"))
        self.assertIn("左臂", s.ask("/evidence"))

    def test_failure_cannot_leave_half_a_turn(self):
        s = self.session(self.client, save_history=True)
        s.ask("先问")
        self.client.send.side_effect = [message(call("read_robot_status")), ChatError("断网")]
        with self.assertRaises(ChatError):
            s.ask("后问，请检查机器人状态")
        self.assertEqual(s.turns, [("先问", "综合判断。")])
        self.assertEqual(s.memory.resume(1), s.turns)
        self.assertIsNone(s.last)

    def test_no_secret_reaches_storage_or_network(self):
        s = self.session(self.client, save_history=True)
        for item in (self.client.key, "sk-" + "a" * 16, "Bearer xyz123456", "password=foo12345", "\x1b[31ms"):
            for prefix in ("", "/remember ", "/search "):
                with self.assertRaises(ChatError):
                    s.ask(prefix + item)
        self.client.send.assert_not_called()
        self.assertEqual(s.memory.notes(), [])
        self.assertNotIn(self.client.key.encode(), self.db.read_bytes())

    def test_local_commands_never_call_model(self):
        s = self.session(self.client)
        for op in ("/help", "/sources", "/tools", "/skills", "/skill robot", "/search ROS2 关节",
                   "/history", "/memory", "/trace", "/evidence", "/new", "/clear", "/bad"):
            self.assertTrue(s.ask(op))
        self.client.send.assert_not_called()
        self.http.assert_not_called()

    def test_help_offers_a_local_example_without_shortcuts(self):
        s = self.session(self.client)
        help_text = s.ask("/help")
        self.assertNotRegex(help_text, r"(?<!/forget )\bF[1-9]\b|Esc|Ctrl\+")
        self.assertIn("/check", help_text)
        self.assertIn("8/10", s.ask("/check 机器人诊断"))
        self.assertIn("diagnose_robot", s.ask("/trace"))
        self.assertEqual(s.turns, [])
        self.client.send.assert_not_called()

    def test_offline_evaluation_and_actual_yolo_flow(self):
        lines = []
        with patch("robopilot.system_tools._windows_events", side_effect=AssertionError) as windows, \
                patch("robopilot.linux_journal._run", side_effect=AssertionError) as journal, \
                patch("robopilot.ros_read.sample", side_effect=AssertionError) as ros, \
                patch("robopilot.telemetry._host_serial", side_effect=AssertionError) as serial:
            self.assertTrue(evaluate(lines.append), lines)
            for reader in (windows, journal, ros, serial):
                reader.assert_not_called()
        self.assertIn("测试文件", lines[0])
        self.assertIn("验收 23/23", lines[-2])
        s = self.session()
        with patch.dict("robopilot.pc_tools.TOOLS", {
                "get_gpu_info": (lambda: {"显存": "测试读数"}, "评估"),
                "get_cpu_info": (lambda: {"处理器": "测试"}, "处理器"),
                "get_python_env": (lambda: {"当前环境包版本": {"torch": "测试"}}, "环境"),
                "get_disk_info": (lambda: {"磁盘": "测试"}, "磁盘"),
                "get_memory_info": (lambda: {"内存": "测试"}, "内存")}):
            self.assertIn("测试读数", s.ask("全面检查我的电脑，想训练 YOLO"))
            self.assertEqual(s.last["rounds"], 3)
        self.http.assert_not_called()

    def test_evaluation_json_is_offline_and_machine_readable(self):
        with patch("sys.stdout", new_callable=StringIO) as stream:
            code = main(["--eval", "--json", "--stateless"])
        self.assertEqual(code, 0)
        data = stream.getvalue()
        self.assertEqual(len(data.splitlines()), 1)
        report = json.loads(data)
        self.assertEqual((report["schema_version"], report["mode"]), (1, "offline"))
        self.assertEqual(report["data_source"], "test_fixtures")
        self.assertEqual(report["passed"], report["total"])
        self.assertEqual(len(report["cases"]), report["total"])
        elapsed = sorted(c["elapsed_ms"] for c in report["cases"])
        self.assertEqual(report["p95_ms"], elapsed[21])
        for case in report["cases"]:
            self.assertTrue(case["passed"])
            self.assertEqual(case["failures"], [])
            self.assertEqual(case["calls"], len(case["tools"]))
        control = next(c for c in report["cases"] if c["name"] == "训练对照")
        self.assertEqual(control["tools"], ["get_skill", "inspect_training_run"])
        self.assertNotIn("training_comparison.json", data)
        self.http.assert_not_called()

    def test_evaluation_rejects_repeats_wrong_status_and_private_errors(self):
        original = Session.ask

        def altered(session, question):
            if question == "你好":
                raise ChatError("private-details")
            answer = original(session, question)
            if question == "机器人诊断":
                if session.path == FIXTURES / "robot.json":
                    session.last["calls"] += 1
                elif session.path == FIXTURES / "robot-healthy.json":
                    session.last["evidence"][("diagnose_robot", "{}")]["状态"] = "发现异常"
            return answer

        with patch.object(Session, "ask", altered), patch("sys.stdout", new_callable=StringIO) as stream:
            code = main(["--eval", "--json"])
        self.assertEqual(code, 1)
        data = stream.getvalue()
        self.assertNotIn("private-details", data)
        report = json.loads(data)
        failures = {c["name"] for c in report["cases"] if c["failures"]}
        self.assertEqual(failures, {"模拟异常", "模拟正常", "闲聊"})
        self.assertEqual(report["passed"], report["total"] - len(failures))
        self.http.assert_not_called()

    def test_evaluation_cannot_ignore_scenario_arguments(self):
        for args in (["--json"], ["--eval", "--ask", "private-details"],
                     ["--eval", "--training", "private-details"],
                     ["--eval", "--robot", "file", "--snapshot", "private-details"],
                     ["--eval", "--logs", "host"], ["--eval", "--telemetry", "ros2"],
                     ["--eval", "--can"], ["--eval", "--topic", "/imu/data"],
                     ["--eval", "--save-history"], ["--eval", "--provider", "deepseek"]):
            with self.subTest(args=args):
                with self.assertRaises(ChatError) as raised:
                    parse(args)
                self.assertNotIn("private-details", str(raised.exception))
        self.http.assert_not_called()


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"no_proxy": "*"}))
        self.enterContext(patch.dict(os.environ, {env: "" for _, env, _ in PROVIDERS.values()}))
        self.vault = self.enterContext(patch("robopilot.providers._vault", return_value=None))
        self.read = self.enterContext(patch("robopilot.providers.read_api_key", return_value="unit-test-key"))
        self.http = self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection"))

    def test_auto_has_no_fallback_across_providers(self):
        os.environ["DASHSCOPE_API_KEY"] = "test-qwen-key"
        client = resolve("auto")
        self.assertEqual(client.provider, "qwen")
        self.assertNotIn(client.key, repr(client))
        os.environ["OPENAI_API_KEY"] = "test-openai-key"
        with self.assertRaises(ChatError):
            resolve("auto")
        self.assertEqual(resolve("qwen").key, "test-qwen-key")
        self.http.assert_not_called()
        self.read.assert_not_called()

    def test_specific_env_vault_and_hidden_prompt(self):
        self.assertEqual(resolve().provider, "deepseek")
        self.read.assert_called_once_with("DeepSeek")
        self.vault.return_value = "fake-credential"
        self.assertEqual(resolve().key, "fake-credential")
        os.environ["DEEPSEEK_API_KEY"] = "fake-override"
        self.assertEqual(resolve().key, "fake-override")
        os.environ["DEEPSEEK_API_KEY"] = "bad\nheader"
        with self.assertRaises(ChatError):
            resolve()
        self.http.assert_not_called()

    def test_native_credential_api_with_fake_backend(self):
        class Error(Exception):
            winerror = 1168
        mock = Mock(CRED_TYPE_GENERIC=1, CRED_PERSIST_LOCAL_MACHINE=2)
        modules = {"win32cred": mock, "pywintypes": SimpleNamespace(error=Error)}
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, modules):
            _vault("deepseek", "set", "sample-credential")
            data = mock.CredWrite.call_args.args[0]
            self.assertEqual(data["TargetName"], "RoboPilot/deepseek")
            self.assertEqual(data["Persist"], mock.CRED_PERSIST_LOCAL_MACHINE)
            self.assertIsInstance(data["CredentialBlob"], str)
            mock.CredRead.return_value = {"CredentialBlob": data["CredentialBlob"].encode("utf-16-le")}
            self.assertEqual(_vault("deepseek"), "sample-credential")
            mock.CredRead.side_effect = Error()
            self.assertIsNone(_vault("deepseek"))
            _vault("deepseek", "delete")
            mock.CredDelete.assert_called_once_with("RoboPilot/deepseek", 1, 0)
        self.assertNotIn("unit-test-key", manage_key("deepseek", "set"))
        self.http.assert_not_called()

    def test_vault_write_failure_is_distinct_from_corrupt_data(self):
        class Missing(Exception):
            winerror = 1168
        mock = Mock(CRED_TYPE_GENERIC=1, CRED_PERSIST_LOCAL_MACHINE=2)
        modules = {"win32cred": mock, "pywintypes": SimpleNamespace(error=Missing)}
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, modules):
            for error in (TypeError("sample-credential"), Missing()):
                mock.CredWrite.side_effect = error
                with self.assertRaisesRegex(ChatError, "写入") as raised:
                    _vault("deepseek", "set", "sample-credential")
                self.assertNotIn("sample-credential", str(raised.exception))
            mock.CredRead.return_value = {"CredentialBlob": b"\xff"}
            with self.assertRaisesRegex(ChatError, "读取"):
                _vault("deepseek")
            mock.CredDelete.assert_not_called()
        self.http.assert_not_called()

    def test_known_hosts_and_provider_specific_request(self):
        reply = self.http.return_value.getresponse.return_value
        reply.status = 200
        responses = {"status": "completed", "output": [{"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": STOP["content"]}]}]}
        for name in PROVIDERS:
            reply.read.return_value = json.dumps(
                responses if name == "openai" else {"choices": [{"message": STOP}]}
            ).encode()
            client = resolve(name)
            result = client.send({"messages": [], "max_tokens": 123})
            self.assertEqual(result, STOP)
            host, path = ENDPOINTS[name]
            self.http.assert_called_with(host, timeout=45)
            args, kw = self.http.return_value.request.call_args
            self.assertEqual(args[1], "/v1/responses" if name == "openai" else path)
            data = json.loads(kw["body"])
            self.assertEqual("thinking" in data, name == "deepseek")
            self.assertEqual("enable_thinking" in data, name == "qwen")
            self.assertEqual("max_completion_tokens" in data, name == "qwen")
            self.assertEqual("max_output_tokens" in data, name == "openai")
            self.assertNotIn(client.key, str(data))

    def test_cli_does_not_accept_abbreviations_or_key_as_argument(self):
        for args in [["--l"], ["--k", "delete"], ["--sa"], ["--key", "fake-credential"],
                     ["--robot", "file"], ["--live", "--eval"], ["--robot", "ros2", "--snapshot", "a.json"]]:
            with self.subTest(args=args), self.assertRaises(ChatError) as error:
                parse(args)
            self.assertNotIn("fake-credential", str(error.exception))
        self.assertFalse(parse([]).live)
        self.assertFalse(parse([]).save_history)
        opts = parse(["--snapshot", "a.json"])
        self.assertEqual((opts.robot, opts.sources.logs, opts.sources.telemetry), ("file", "off", "off"))
