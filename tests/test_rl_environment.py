import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot import h10, rl_environment
from robopilot.providers import Client
from robopilot.session import Session


QUESTION = "帮我检查一下我的强化学习环境"
VERSIONS = {"python": "3.12.1", "numpy": "2.1.0", "mujoco": "3.3.1",
            "scipy": "1.14.2", "glfw": "2.7.0", "viewer": True}


class EnvironmentChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "train.py").write_text("import numpy, mujoco\nraise RuntimeError('do not import project code')")
        self.client = Client("openai", "test", "test", "unit-test-placeholder")
        self.client.send = Mock(side_effect=AssertionError("不能发出在线请求"))
        self.s = Session(self.client, db=":memory:", h10_root=self.root, save_history=True)
        self.addCleanup(self.s.close)
        self.enterContext(patch("sys.platform", "linux"))
        self.run = self.enterContext(patch("subprocess.run"))
        self.return_versions()
        self.enterContext(patch("robopilot.h10._tables", side_effect=AssertionError("环境检查不应打开训练表")))

    def return_versions(self, **changed):
        self.run.return_value = CompletedProcess([], 0, json.dumps(dict(VERSIONS, **changed)).encode(), b"")

    def test_user_question_checks_runtime_not_training_data_in_online_window(self):
        for text in (QUESTION, "/check " + QUESTION, "检查 H10 训练环境", "检测我的 RL 环境",
                     "检查一下 MuJoCo 环境", "/h10 env", "帮我看看我的强化学习训练环境是否配置好"):
            with self.subTest(text=text):
                answer = self.s.ask(text)
                for term in ("MuJoCo", "3.3.1", "NumPy", "系统 Python"):
                    self.assertIn(term, answer)
                for term in ("--training", "--metrics", str(self.root), "unit-test-placeholder", "ARS", "无需 PyTorch"):
                    self.assertNotIn(term, answer + self.s.ask("/evidence"))
                self.assertIn("环境", self.s.ask("/plan"))
                self.assertIn("inspect_rl_environment", self.s.ask("/trace"))
                self.assertFalse(self.s.last["online"])
        self.assertEqual(self.s.turns, [])
        self.assertFalse(self.s.memory.sessions())
        self.assertEqual(self.s.meter.monthly().count, 0)
        self.client.send.assert_not_called()

    def test_previews_denials_and_other_tasks_do_not_probe(self):
        self.assertIn("环境", self.s.ask("/plan " + QUESTION))
        self.assertIn("未读取", self.s.ask("不要检查强化学习环境"))
        for q in ("检查我的PPO训练摘要", "看看PPO训练曲线", "帮我检查 YOLO 训练环境",
                  "什么是强化学习环境", "检查 Python 环境", "分析我的训练摘要"):
            self.assertIsNone(h10.query(q))
        self.run.assert_not_called()

    def test_probe_does_not_inherit_keys_pythonpath_or_open_untrusted_programs(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "not-for-child", "PYTHONPATH": "/not-for-child"}):
            self.s.ask(QUESTION)
        self.run.assert_called_once()
        args, options = self.run.call_args
        self.assertEqual(args[0][0], "/usr/bin/python3")
        self.assertIn("-I", args[0])
        self.assertIn("-S", args[0])
        self.assertNotIn(str(self.root), repr(args))
        self.assertNotIn("not-for-child", repr(options))
        self.assertFalse(options.get("shell"))
        self.assertLessEqual(options["timeout"], 15)

    def test_missing_core_imports_do_not_assume_a_specific_project_or_algorithm(self):
        self.return_versions(scipy=None, glfw=None, viewer=False)
        text = str(rl_environment.inspect())
        for term in ("ARS", "LQR", "H10", "CUDA", "CPU", "PyTorch"):
            self.assertNotIn(term, text)
        self.assertIn("SciPy 未通过", text)
        self.assertIn("GLFW 未通过", text)
        self.return_versions(mujoco=None)
        result = rl_environment.inspect({"MuJoCo"})
        text = str(result)
        self.assertIn("MuJoCo 未通过", text)
        self.assertIn("错误", result)

    def test_only_known_project_distributions_are_queried_without_importing_them(self):
        self.return_versions(torch="2.6.0+cu124", gymnasium=None, **{"stable-baselines3": "2.4.1"})
        result = rl_environment.inspect({"PyTorch", "Stable-Baselines3", "Gymnasium", "/private/path", "NumPy"})
        self.run.assert_called_once()
        args, options = self.run.call_args
        self.assertEqual(set(args[0][6:]), {"torch", "stable-baselines3", "gymnasium"})
        self.assertEqual(options["cwd"], "/")
        self.assertNotIn("/private/path", repr(args) + str(result))
        text = str(result)
        self.assertIn("PyTorch 2.6.0", text)
        self.assertIn("Stable-Baselines3 2.4.1", text)
        self.assertIn("Gymnasium 未发现", text)
        self.assertIn("未验证导入", text)
        self.assertNotIn("RLlib", text)

    def test_probe_rejects_unauthorized_distribution_or_private_metadata(self):
        for changed in ({"torch": "private-marker"}, {"torch": "2.6.0", "private-marker": "1.0"}):
            self.return_versions(**changed)
            result = rl_environment.inspect({"PyTorch"})
            self.assertIn("错误", result)
            self.assertNotIn("private-marker", str(result))

    def test_unsupported_platform_does_not_execute_shell_or_guess_results(self):
        with patch("sys.platform", "win32"):
            result = rl_environment.inspect({"PyTorch"})
        self.run.assert_not_called()
        self.assertIn("错误", result)
        self.assertNotIn("3.3.1", str(result))

    def test_missing_config_and_probe_errors_no_private_text_or_stale_success(self):
        self.s.h10_root = None
        answer = self.s.ask(QUESTION)
        self.assertIn("3.3.1", answer)
        self.assertNotIn("--training", answer)
        self.s.h10_root = self.root
        for value in (TimeoutExpired("private-marker", 15), OSError("private-marker"),
                      CompletedProcess([], 0, b"private-marker"), CompletedProcess([], 1, b"private-marker")):
            self.run.side_effect = [value]
            text = self.s.ask(QUESTION)
            self.assertIn("未能", text)
            self.assertNotIn("private-marker", text + self.s.ask("/evidence"))
            self.assertNotIn("3.3.1", text)

    def test_probe_rejects_untrusted_version_text(self):
        self.return_versions(mujoco="private-marker")
        text = self.s.ask(QUESTION)
        self.assertNotIn("private-marker", text + self.s.ask("/evidence"))
        self.assertNotIn("ARS 核心依赖可导入", text)
