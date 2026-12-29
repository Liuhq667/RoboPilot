import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from robopilot import mcp_bridge, serial_capture
from robopilot.metrics import inspect_metrics
from robopilot.providers import Client
from robopilot.robot import Robot
from robopilot.session import Session
from robopilot.sim2real import inspect_sim2real
from robopilot.telemetry import Telemetry
from robopilot.training import inspect_training_run
from robopilot.transport import ChatError
from tests.support import FIXTURES, fixture_session
from tests.test_graph import call, message, STOP


class PrivateRuns(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.client = Client("openai", "test", "test", "unit-test-placeholder")
        self.client.send = Mock(return_value=STOP)
        self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection", side_effect=AssertionError))

    def session(self, **options):
        s = fixture_session(self.client, save_history=True, **options)
        self.addCleanup(s.close)
        return s

    def test_training_data_cannot_enter_online_context_or_archive(self):
        path = self.root / "private-curve.csv"
        path.write_text("step,mean_return\n1,438.2\n2,917.6\n")
        s = self.session(metrics=path)
        for query, name in (("检查我的训练曲线", "inspect_metrics"),
                            ("检查这个项目里的 PPO 训练曲线", "inspect_metrics"),
                            ("分析我的训练摘要", "inspect_training_run"),
                            ("Sim2Real 检查", "inspect_sim2real"),
                            ("/check 训练曲线", "inspect_metrics")):
            with self.subTest(name=name):
                s.ask(query)
                self.assertIn(name, s.ask("/evidence"))
                self.assertFalse(s.last["online"])
                self.assertIn("未调用在线模型", s.usage_line())
                self.assertFalse(s.turns)
                self.assertFalse(s.memory.sessions())
                self.client.send.assert_not_called()
        s.ask("你好")
        self.client.send.assert_called_once()
        body = str(self.client.send.call_args)
        for marker in ("438.2", "917.6", str(path), "训练与部署摘要", "检查我的训练曲线",
                       "inspect_metrics", "inspect_training_run", "inspect_sim2real"):
            self.assertNotIn(marker, body)

    def test_pasted_training_tables_and_token_formats_stay_out_of_chat(self):
        s = self.session()
        for data in ("step,mean_return\n1,438.2\n2,917.6", '{"rl":{"mean_return":[419.5]}}',
                     "ghp_" + "x" * 32, "github_pat_" + "x" * 32, "sk-proj-" + "x" * 30):
            for prefix in ("", "/remember "):
                with self.assertRaises(ChatError):
                    s.ask(prefix + data)
        self.client.send.assert_not_called()
        self.assertFalse(s.memory.notes())
        self.assertFalse(s.turns)

    def test_private_queries_reject_denied_reads_and_unrequested_uploads(self):
        s = self.session()
        with patch("robopilot.tools.inspect_training_run", side_effect=AssertionError), \
                patch("robopilot.tools.inspect_metrics", side_effect=AssertionError):
            for query in ("别读取训练摘要", "不要打开训练曲线", "别再加载训练数据"):
                s.ask(query)
                self.assertFalse(s.last["evidence"])
                self.client.send.assert_not_called()
        for query in ("看看我这次训练的结果", "SAC 训练怎么样", "分析这次训练记录"):
            self.assertIn("本地训练摘要", s.ask(query))
            self.client.send.assert_not_called()

    def test_model_cannot_force_a_private_read(self):
        s = self.session()
        self.client.send.return_value = message(call("inspect_metrics", '{"kind":"auto"}'))
        with patch("robopilot.tools.inspect_metrics", side_effect=AssertionError):
            with self.assertRaises(ChatError):
                s.ask("你好")
        self.assertFalse(s.turns)
        self.assertFalse(s.memory.sessions())

    def test_resumed_legacy_training_turns_do_not_go_back_to_the_model(self):
        s = self.session()
        ident = s.memory.save(None, "检查训练摘要", "old-private-experiment")
        s.memory.save(ident, "你好", "public-reply")
        s.ask(f"/resume {ident}")
        s.ask("继续")
        body = str(self.client.send.call_args)
        self.assertNotIn("old-private-experiment", body)
        self.assertIn("public-reply", body)

    def test_mixed_requests_and_legacy_local_context_never_go_online(self):
        s = self.session()
        mixed = "请检查训练结果，步数=3141，检查CPU温度"
        s.ask(mixed)
        self.client.send.assert_not_called()
        self.assertFalse(s.memory.sessions())
        for query in (mixed, "H10 最近实验", "检查我的项目里用的什么框架", "/project /mock",
                      "别联网，检查内存", "/check 查内存", "不要上传我的训练记录，只看 CPU"):
            with self.subTest(query=query):
                ident = s.memory.save(None, query, "old-private-answer")
                s.ask(f"/resume {ident}")
                s.ask("继续")
                self.assertNotIn("old-private-answer", str(self.client.send.call_args))

    def test_concepts_still_work_online_without_metrics_access(self):
        s = self.session()
        with patch("robopilot.tools.inspect_metrics", side_effect=AssertionError):
            s.ask("什么是 PPO 的训练曲线？")
        self.client.send.assert_called_once()
        schema = self.client.send.call_args.args[0]["tools"]
        self.assertNotIn("inspect_metrics", str(schema))

    def test_project_and_legacy_experiment_sources_stay_separate(self):
        other = self.root / "second"
        other.mkdir()
        (other / "train.py").write_text("from stable_baselines3 import SAC\nSAC()")
        s = Session(self.client, db=":memory:", h10_root=other)
        self.addCleanup(s.close)
        with patch("robopilot.h10._tables", side_effect=AssertionError("unexpected training read")):
            self.assertIn("尚未选择", s.ask("/project"))
            self.assertIn("尚未选择", s.ask("/project ai"))
            self.assertIn("SAC", s.ask("/h10 framework"))
            self.assertIn("尚未选择", s.ask("/project"))
            for generic in ("什么是 H10", "H10", "请介绍 EvoBot-H10", "H10 的电机怎么样"):
                self.assertNotIn("SAC", s.ask(generic))
            first = self.root / "first"
            first.mkdir()
            (first / "train.py").write_text("from stable_baselines3 import PPO\nPPO()")
            self.assertIn("PPO", s.ask(f"/project {first}"))
            self.assertIn("SAC", s.ask("/h10 framework"))
            self.assertIn("PPO", s.ask("/project"))
        self.client.send.assert_not_called()


class LocalInputTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()

    def test_local_readers_refuse_links_including_parent_directories(self):
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.inputs, target_is_directory=True)
        except OSError:
            self.skipTest("需要目录链接支持")
        for name, read in (
            ("training.json", inspect_training_run),
            ("sim2real.json", inspect_sim2real),
            ("ppo.csv", inspect_metrics),
            ("robot.json", lambda p: Robot("file", path=p).read()),
            ("telemetry.json", lambda p: Telemetry("file", path=p).get_motor_status()),
        ):
            path = self.inputs / name
            path.write_bytes((FIXTURES / name).read_bytes())
            self.assertNotIn("错误", read(path))
            with self.subTest(name=name, link="directory"):
                self.assertIn("错误", read(alias / name))
            with self.subTest(name=name, link="hard"):
                (self.root / name).hardlink_to(path)
                self.assertIn("错误", read(path))

    def test_mcp_rechecks_script_links_even_when_bytes_did_not_change(self):
        for name in ("mcp.json", "mcp_demo.py"):
            (self.inputs / name).write_bytes((FIXTURES / name).read_bytes())
        config = self.inputs / "mcp.json"
        tool, = mcp_bridge.load_mcp_tools(config).values()
        (self.root / "linked.py").hardlink_to(self.inputs / "mcp_demo.py")
        with patch("subprocess.Popen") as launch:
            self.assertIn("错误", tool.run())
            launch.assert_not_called()
        with self.assertRaises(ChatError):
            mcp_bridge.load_mcp_tools(config)

    def test_snapshot_replacement_before_open_is_rejected(self):
        path = self.inputs / "frame.json"
        path.write_bytes(b'{"L1":true}')
        replacement = self.inputs / "new.json"
        replacement.write_bytes(b'{"L2":true}')
        real_open = os.open

        def replace(name, flags, *args, **kwargs):
            if Path(name).name == path.name:
                replacement.replace(path)
            return real_open(name, flags, *args, **kwargs)

        with patch("os.open", side_effect=replace):
            self.assertIn("错误", Robot("file", path=path).read())
        self.assertFalse(replacement.exists())

    def test_telemetry_uses_last_jsonl_row_and_rejects_nested_duplicate_keys(self):
        path = self.inputs / "frames.JSONL"
        path.write_text('ignored\n{"driver":{"left":"timeout"}}\r\n\r\n', encoding="utf-8-sig")
        self.assertIn("左轮反馈超时", Telemetry("file", path=path).get_motor_status()["状态"])
        self.assertIn("错误", Robot("file", path=path).read())
        path.write_text('{}\n{"driver":{"left":"ok","left":"timeout"}}\n', encoding="utf-8")
        self.assertIn("错误", Telemetry("file", path=path).get_motor_status())

    def test_serial_capture_refuses_output_through_directory_link(self):
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.inputs, target_is_directory=True)
        except OSError:
            self.skipTest("需要目录链接支持")
        with patch.object(serial_capture, "_stdin_line") as read, patch("sys.stderr"):
            self.assertEqual(serial_capture.main(["--stdin", "--out", str(alias / "new.json")]), 1)
            read.assert_not_called()
