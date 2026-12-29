import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from robopilot import project_scan
from robopilot.providers import Client
from robopilot.session import Session


class ReviewTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / "train.py"
        self.file.write_text("from stable_baselines3 import PPO\nPPO()")
        self.client = Client("openai", "test", "test", "unit-test-placeholder")
        self.client.send = Mock(side_effect=AssertionError("禁止真实调用"))
        self.s = Session(self.client, db=":memory:", project_root=self.root, save_history=True)
        self.addCleanup(self.s.close)

    def test_scan_rechecks_contents_when_same_size_and_timestamp(self):
        (self.root / "helper.py").write_text("note = 'never-cache-literal'")
        with patch.object(project_scan, "_module", wraps=project_scan._module) as parse:
            answer = self.s.ask("/project")
            self.assertIn("PPO", answer)
            self.assertEqual(parse.call_count, 2)
            self.assertEqual(answer, self.s.ask("/project"))
            self.assertEqual(parse.call_count, 2)
            self.assertIn("复用 2", self.s.ask("/trace"))
            old = self.file.stat()
            self.file.write_text("from stable_baselines3 import SAC\nSAC()")
            os.utime(self.file, ns=(old.st_atime_ns, old.st_mtime_ns))
            self.assertIn("SAC", self.s.ask("/project"))
            self.assertNotIn("PPO", self.s.ask("/evidence"))
            self.assertEqual(parse.call_count, 3)
            self.file.write_text("def bad(")
            self.assertNotIn("SAC", self.s.ask("/project"))
            self.assertNotIn("never-cache-literal", repr(self.s.project_cache))
            self.s.ask("/new")
            self.assertFalse(self.s.project_cache)

    def test_reuses_resolved_graph_until_a_manifest_or_a_source_changes(self):
        manifest = self.root / "pyproject.toml"
        manifest.write_text('[project.scripts]\ntrial = "train:first"')
        self.file.write_text("from stable_baselines3 import PPO, SAC\n"
                             "def first(): PPO()\ndef other(): SAC()")
        with patch.object(project_scan, "_resolve", wraps=project_scan._resolve) as resolve:
            self.assertIn("PPO", self.s.ask("/project").splitlines()[2])
            self.s.ask("/project preview")
            self.assertEqual(resolve.call_count, 1)
            manifest.write_text('[project.scripts]\ntrial = "train:other"')
            self.assertIn("SAC", self.s.ask("/project").splitlines()[2])
            manifest.unlink()
            self.assertIn("未确认", self.s.ask("/project").splitlines()[2])
            self.assertEqual(resolve.call_count, 3)

    def test_changed_directory_listing_rebuilds_imports(self):
        self.assertIn("Stable-Baselines3", self.s.ask("/project"))
        local = self.root / "stable_baselines3.py"
        local.write_text("def PPO(): pass")
        self.assertNotIn("Stable-Baselines3", self.s.ask("/project"))
        local.unlink()
        self.assertIn("Stable-Baselines3", self.s.ask("/project"))

    def test_project_preview_is_local_and_matches_module_tool(self):
        self.file.write_text("from stable_baselines3 import PPO\nPPO().learn(48197)\nq='hidden_word'")
        preview = self.s.ask("/project preview")
        self.assertIn("M1", preview)
        self.assertIn("训练接口", preview)
        self.assertIn("PPO", preview)
        self.assertNotIn("train.py", preview)
        self.client.send.assert_not_called()
        self.client.send.side_effect = [{"role": "assistant", "tool_calls": [
            {"id": "inspect", "type": "function", "function": {
                "name": "inspect_module", "arguments": '{"module":"M1"}'}}]},
            {"role": "assistant", "content": "M1"}]
        self.s.ask("/project ai")
        detail = json.loads(self.client.send.call_args.args[0]["messages"][-1]["content"])
        for tag in detail["操作特征"] + detail["线索"]:
            self.assertIn(tag, preview)
        for marker in ("hidden_word", "48197", str(self.root), "train.py"):
            self.assertNotIn(marker, preview + str(self.client.send.call_args_list))
        self.assertFalse(self.s.turns)
        self.assertFalse(self.s.memory.sessions())

    def test_short_path_clarifications_and_no_fallback(self):
        for question in (f"请看看 {self.root}", f"看看{self.root} 里的强化学习框架",
                         f"请看看“{self.root}”"):
            self.assertIn("PPO", self.s.ask(question))
        for question in (f"这个代码库在 {self.root}/missing", f"分析{self.root}/missing 的框架",
                         f"{self.root}/missing", f"路径是{self.root}/missing"):
            self.assertNotIn("PPO", self.s.ask(question))
        self.client.send.assert_not_called()
        self.assertFalse(self.s.turns)

    def test_snapshot_is_rechecked_when_ai_requested(self):
        self.assertIn("PPO", self.s.ask("/project preview"))
        self.file.unlink()
        self.assertIn("未发送", self.s.ask("/project ai"))
        self.client.send.assert_not_called()

    def test_no_root_switch_for_denial_and_no_billing_through_check(self):
        self.assertIn("未读取", self.s.ask(f"不要读取 {self.root}/absent 项目"))
        self.assertIn("PPO", self.s.ask("/project"))
        for instruction in ("/check /project ai", "/check /project AI", "/check /PROJECT  Ai"):
            self.assertIn("未联网", self.s.ask(instruction))
        self.client.send.assert_not_called()

    def test_plain_diagnostics_are_not_misrouted(self):
        from robopilot.project_commands import query
        for text in ("检查 /imu/data 话题频率", "检查 ROS2 /joint_states", "查看 /var/log/ 文件",
                     "检查我项目运行时的 CPU 温度", "检查强化学习项目 GPU 占用"):
            self.assertIsNone(query(text))
        self.assertEqual(query("检查强化学习项目使用的训练框架").action, "scan")

    def test_anonymized_review_requires_an_explicit_command(self):
        with patch.object(project_scan, "explore", side_effect=AssertionError("不应读取")):
            self.assertIn("未读取", self.s.ask("不要扫描我的项目"))
        self.assertIn("PPO", self.s.ask("/project"))
        self.assertIn("未联网", self.s.ask("/project preview"))
        self.client.send.assert_not_called()
