import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot import h10, pc_tools, planning, rl_environment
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


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.client = Client("openai", "test", "test", "unit-test-placeholder")
        self.client.send = Mock(side_effect=AssertionError("capacity is local"))
        self.s = Session(self.client, db=":memory:", save_history=True, training="forbidden.json",
                         metrics="forbidden.csv", project_root="forbidden")
        self.addCleanup(self.s.close)
        self.data = {
            "get_cpu_info": {"型号": "fixture CPU", "逻辑处理器数": 8},
            "get_memory_info": {"当前可用内存 (GiB)": 9.25},
            "get_disk_info": {"根文件系统": {"剩余空间 (GiB)": 41.75}},
            "get_gpu_info": {"显示适配器": [{"型号": "demo GPU", "空闲显存 (GiB)": 4.25}],
                             "PyTorch CUDA 可用": False},
            "get_python_env": {"Python 版本": "3.11.3", "当前环境包版本": {"numpy": "2.1.1"}},
        }
        self.readers = {name: Mock(return_value=data) for name, data in self.data.items()}
        self.enterContext(patch.dict(pc_tools.TOOLS, {n: (fn, n) for n, fn in self.readers.items()}))
        for target in ("tools.inspect_training_run", "tools.inspect_metrics", "project_scan.explore", "h10._tables"):
            self.enterContext(patch("robopilot." + target, side_effect=AssertionError("no files")))

    def test_hardware_question_never_opens_project_or_training_data(self):
        for q in ("你觉得我电脑可以进行强化学习吗", "我的电脑能跑 PPO 吗", "我这台电脑能否运行强化学习",
                  "这台机器适合做深度强化学习吗", "/check 这配置跑 RL 够用吗",
                  "我的电脑性能足够做强化学习吗", "我这台电脑能运行强化学习吗",
                  "我想在电脑上做强化学习", "我的电脑可以做强化学习吗，请勿读取我的训练数据",
                  "我的电脑做强化学习怎么样", "我想做强化学习，帮我看看电脑配置",
                  "想入门强化学习，这台电脑够用吗", "我电脑能做强化学习吗，不要读取训练数据",
                  "Can my laptop run reinforcement learning?", "这台主机跑得动强化学习吗"):
            with self.subTest(q=q):
                answer = self.s.ask(q)
                self.assertNotIn("--training", answer)
                self.assertIn("可以先", answer)
                for word in ("CPU", "9.25", "41.75", "4.25", "3.11.3", "CUDA 不可用", "未启动训练"):
                    self.assertIn(word, answer)
                self.assertEqual({n for n, _ in self.s.last["evidence"]}, set(self.data))
                self.assertIn("仅本地", self.s.usage_line())
        self.assertFalse(self.s.turns)
        self.assertFalse(self.s.memory.sessions())
        self.client.send.assert_not_called()

    def test_plan_denial_and_repeated_measurements(self):
        q = "我的电脑能跑强化学习吗"
        self.assertIn("get_memory_info", self.s.ask("/plan " + q))
        for reader in self.readers.values():
            reader.assert_not_called()
        answer = self.s.ask(q + "，不要检查显卡")
        self.assertIn("9.25", answer)
        self.assertNotIn("demo GPU", answer)
        self.readers["get_gpu_info"].assert_not_called()
        self.data["get_memory_info"]["cgroup"] = {"距限额余量 (GiB)": 0}
        self.data["get_gpu_info"]["PyTorch CUDA 可用"] = True
        self.data["get_gpu_info"]["CUDA 驱动可枚举设备数"] = 1
        changed = self.s.ask(q)
        self.assertIn("余量不足", changed)
        self.assertIn("CUDA 可用", changed)
        self.assertIn("驱动能枚举", changed)
        self.assertNotIn("可以先", changed)
        self.readers["get_memory_info"].return_value = {"错误": "读取失败"}
        missing = self.s.ask(q)
        self.assertNotIn("可以先", missing)
        self.assertIn("无法判断", missing)
        self.assertNotIn("9.25", missing)
        self.client.send.assert_not_called()

    def test_restricted_checks_do_not_expand_or_reuse_a_prior_local_assessment(self):
        self.s.ask("只看显卡能否做强化学习")
        self.assertEqual(set(self.s.last["evidence"]), {("get_gpu_info", "{}")})
        self.client.send.side_effect = None
        self.client.send.return_value = {"role": "assistant", "content": "你好"}
        self.s.ask("你好")
        self.assertNotIn("demo GPU", str(self.client.send.call_args))
        self.assertNotIn("inspect_training_run", str(self.client.send.call_args))
        self.s.ask("什么是强化学习？")
        self.s.ask("举个例子")
        self.assertIn("什么是强化学习", str(self.client.send.call_args))

    def test_records_advice_and_environment_are_different_requests(self):
        for q in ("我的强化学习训练情况如何", "检查PPO", "分析我的训练摘要"):
            self.assertEqual(planning.analyze(q).kind, "training")
        self.assertEqual(planning.analyze("我的 PPO 训练曲线怎么样").kind, "analysis")
        for q in ("检查我的强化学习环境", "帮我检查我电脑的强化学习环境"):
            self.assertIn("inspect_rl_environment", self.s.ask("/plan " + q))
        for q in ("强化学习怎么入门", "我做强化学习训练需要什么配置", "什么是强化学习",
                  "我想做强化学习", "你会强化学习吗", "给我讲讲强化学习", "我需要什么样的电脑才能做强化学习"):
            self.assertEqual(planning.analyze(q).kind, "concept", q)
        for reader in self.readers.values():
            reader.assert_not_called()
