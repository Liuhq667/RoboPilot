from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot.__main__ import parse
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.transport import ChatError


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.client = Client("openai", "test", "test", "unit-test-placeholder")
        self.client.send = Mock(side_effect=AssertionError("不应有在线调用"))
        self.s = Session(self.client, db=":memory:", project_root=self.root, save_history=True)
        self.addCleanup(self.s.close)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf8")
        return path

    def test_entrypoint_graph(self):
        self.write("main.py", "from agents import worker\nworker.go()")
        self.write("agents/worker.py", "from .policy import build\ndef go(): build()")
        self.write("agents/policy.py", "import stable_baselines3 as sb\nbuild = sb.PPO('MlpPolicy', env)")
        self.write("old/play.py", "from ray.rllib.algorithms.sac import SAC\nSAC()")
        ans = self.s.ask("帮我探索项目源码，分析用的是什么强化学习框架")
        for term in ("Stable-Baselines3", "PPO", "agents/policy.py:2", "main.py", "调用"):
            self.assertIn(term, ans)
        self.assertNotIn("SAC", ans.split("其他")[0])
        self.assertIn("inspect_project", self.s.ask("/trace"))
        self.assertIn("agents/policy.py", self.s.ask("/evidence"))
        self.assertIn("已取证", self.s.ask("/plan"))
        self.assertIn("未调用在线模型", self.s.usage_line())
        self.client.send.assert_not_called()

    def test_declared_scripts_and_import_chain_with_alternate_experiments(self):
        self.write("pyproject.toml", '[project.scripts]\nrun = "robot.driver:start"\n')
        self.write("src/robot/driver.py", "from .trainer import train")
        self.write("src/robot/trainer.py", "from stable_baselines3 import SAC\nSAC()")
        self.write("archive/train.py", "from stable_baselines3 import PPO\nPPO()")
        summary = self.s.ask("/project")
        self.assertIn("src/robot/driver.py", summary)
        self.assertIn("SAC", summary.split("其他")[0])
        self.assertNotIn("PPO", summary.split("其他")[0])

    def test_invalid_root_and_type_only_imports_do_not_imply_installed_framework(self):
        self.write("main.py", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n from stable_baselines3 import SAC\n"
                   "if False:\n import torch\nif __name__ == '__main__':\n pass")
        summary = self.s.ask("/project")
        self.assertNotIn("SAC", summary)
        self.assertNotIn("PyTorch", summary)

    def test_no_assumed_algorithm_or_execution(self):
        marker = self.root / "executed"
        self.write("train.py", f"open({str(marker)!r},'w')\nimport numpy\nimport mujoco\n"
                   "text='from stable_baselines3 import PPO'\n# SAC and RLlib")
        for q in ("/project", "/check 这个项目用了什么算法", "看一下我的强化学习项目"):
            answer = self.s.ask(q)
            self.assertIn("MuJoCo", answer)
            self.assertIn("未确认", answer)
            for bad in ("PPO", "SAC", "ARS", "H10", "CUDA", "RLlib"):
                self.assertNotIn(bad, answer)
        self.assertFalse(marker.exists())
        self.assertIn("证据不足", self.s.ask("/plan"))

    def test_declarations_import_and_call(self):
        self.write("pyproject.toml", '[project]\ndependencies = ["stable-baselines3>=2", "torch"]')
        self.write("requirements.txt", "ray[rllib]>=2\n# gymnasium\n")
        self.write("bad.py", "import private_value(")
        text = self.s.ask("/project")
        for term in ("声明", "Stable-Baselines3", "RLlib", "未确认"):
            self.assertIn(term, text)
        self.assertNotIn("Gymnasium", text)
        self.assertNotIn("private_value", text)
        self.write("train.py", "from stable_baselines3 import SAC")
        ans = self.s.ask("我的项目用的什么强化学习框架")
        self.assertIn("导入", ans)
        self.assertIn("SAC", ans)
        self.write("train.py", "from stable_baselines3 import PPO as Run\nRun()")
        ans = self.s.ask("/project")
        self.assertIn("PPO", ans)
        self.assertNotIn("SAC", ans)

    def test_path_switch_failure_clears_previous(self):
        self.write("main.py", "import torch")
        self.write("new space/learn.py", "import jax")
        self.assertIn("JAX", self.s.ask(f'/project "{self.root / "new space"}"'))
        self.assertNotIn("PyTorch", self.s.ask("项目用了什么框架"))
        self.assertIn("无法", self.s.ask("/project " + str(self.root / "missing")))
        self.assertNotIn("JAX", self.s.ask("/project"))
        self.assertNotIn(str(self.root), self.s.ask("/trace") + self.s.ask("/evidence"))
        self.client.send.assert_not_called()

    def test_private_local_and_explicit_model_review(self):
        self.write("private_engine.py", "from stable_baselines3 import PPO\nPPO()\nvalue='private_marker'")
        self.write("training/rounds.csv", "raw_training_value")
        self.write(".env", "SECRET_VALUE")
        self.s.ask("/project")
        self.client.send.assert_not_called()
        self.assertFalse(self.s.turns)
        self.assertFalse(self.s.memory.sessions())
        self.client.send.side_effect = None
        self.client.send.return_value = {"role": "assistant", "content": "PPO"}
        result = self.s.ask("/project ai")
        self.assertIn("PPO", result)
        self.assertTrue(self.s.last["online"])
        self.assertFalse(self.s.turns)
        self.assertFalse(self.s.memory.sessions())
        payload = str(self.client.send.call_args)
        self.assertIn("PPO", payload)
        for name in ("private_engine", str(self.root), "private_marker", "raw_training_value",
                     "SECRET_VALUE", "unit-test-placeholder", "get_system_logs", "stable_baselines3"):
            self.assertNotIn(name, payload)
        self.s.ask("你好")
        self.assertNotIn("private_engine", str(self.client.send.call_args))

    def test_plan_denial_and_no_config(self):
        self.s.project_root = None
        self.assertIn("/project", self.s.ask("帮我分析项目使用的强化学习框架"))
        with patch("robopilot.project_files.inventory", side_effect=AssertionError()):
            self.assertIn("尚未执行", self.s.ask("/plan 分析项目使用的强化学习框架"))
            self.assertIn("未读取", self.s.ask("不要读取项目源码"))
        self.client.send.assert_not_called()
        self.assertEqual(parse(["--project", str(self.root)]).project, str(self.root))
        for path in ("", "//server/data", "tests/fixtures"):
            with self.assertRaises(ChatError):
                parse(["--project", path])
        with self.assertRaises(ChatError):
            parse(["--project", str(self.root), "--eval"])

    def test_ai_tracks_anonymous_references_without_history_and_cannot_request_files(self):
        self.write("main.py", "import learner_private as learner\nlearner.train()")
        self.write("learner_private.py", "import stable_baselines3 as s\n"
                   "model = s.PPO('Do not send this literal', 'private_env')\nmodel.learn(27182818)")
        self.s.turns = [("my_private_question", "private_history")]
        self.s.memory.remember("private_preference")
        self.s.ask("/project")

        def call(tool, value):
            return {"role": "assistant", "tool_calls": [
                {"id": "review", "type": "function", "function": {"name": tool, "arguments": value}}]}

        self.client.send.side_effect = [call("inspect_module", '{"module":"M1"}'),
                                        {"role": "assistant", "content": "M1 发现 PPO"}]
        result = self.s.ask("/project ai")
        self.assertIn("learner_private.py", result)
        self.assertIn("inspect_module", self.s.ask("/trace"))
        self.assertIn("训练接口", str(self.client.send.call_args_list[-1]))
        for sent in self.client.send.call_args_list:
            request = sent.args[0]
            self.assertEqual([f["function"]["name"] for f in request["tools"]], ["inspect_module"])
            for term in ("learner_private", "Do not send", "27182818", "private_env", "private_history",
                         "private_question", "private_preference", str(self.root), "main.py"):
                self.assertNotIn(term, str(request))
        self.assertEqual(self.s.turns, [("my_private_question", "private_history")])
        for tool, arg in (("inspect_module", '{"module":"../data.csv"}'), ("get_system_logs", '{}')):
            self.client.send.side_effect = [call(tool, arg)]
            with self.assertRaises(ChatError):
                self.s.ask("/project ai")

    def test_renamed_project_environment_and_model_files(self):
        self.write("src/train.py", "import mujoco as m\nm.MjModel.from_xml_path('scene.xml')")
        self.write("src/scene.xml", '<mujoco><asset><mesh file="../assets/body.msh"/></asset></mujoco>')
        model = self.write("assets/body.msh", "fixture")
        with patch("robopilot.rl_environment._probe", return_value=None):
            self.assertIn("1/1", self.s.ask("/project env"))
            model.unlink()
            self.assertIn("0/1", self.s.ask("/project env"))

    def test_custom_framework_named_as_known_package_is_not_external_evidence(self):
        self.write("stable_baselines3.py", "def PPO(): pass")
        self.write("main.py", "import stable_baselines3 as sb\nsb.PPO()")
        self.assertNotIn("Stable-Baselines3", self.s.ask("/project"))

    def test_inline_path_and_privacy_constraint(self):
        self.write("sub/train.py", "from stable_baselines3 import PPO\nPPO()")
        self.write("train.py", "import torch")
        answer = self.s.ask(f"帮我读取 {self.root / 'sub'} 这个项目源码，分析强化学习框架，不要读取训练数据")
        self.assertIn("PPO", answer)
        self.assertNotIn("PyTorch", answer)
        self.assertNotIn(str(self.root), self.s.ask("/evidence"))
        self.client.send.assert_not_called()

    def test_unlisted_model_fields_blocked_before_transmission(self):
        from robopilot.rl_signals import Signal
        self.write("main.py", "pass")
        with patch("robopilot.project_scan.analyze", return_value=[Signal("algorithm", "unlisted_text", 1, "call")]):
            with self.assertRaises(ChatError):
                self.s.ask("/project ai")
        self.client.send.assert_not_called()


class ProjectChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_switching_project_in_online_window_is_local(self):
        from textual.widgets import Markdown
        from robopilot.ui import PilotApp
        client = Client("openai", "test", "test", "unit-test-placeholder")
        client.send = Mock(side_effect=AssertionError("不能联网"))
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "train.py").write_text("from stable_baselines3 import PPO\nPPO()")
        session = Session(client, db=":memory:", save_history=True)
        self.addCleanup(session.close)
        app = PilotApp(session)
        async with app.run_test(size=(86, 30)) as pilot:
            for prompt in (f"/project {root}", "这项目用了什么强化学习框架"):
                app.prompt.value = prompt
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
                result = list(app.query(Markdown))[-1].source
                self.assertIn("PPO", result)
                self.assertIn("train.py:2", result)
                self.assertNotIn(str(root), str(app.query(".question").last().content))
                self.assertEqual(session.mode, "live")
        self.assertFalse(session.memory.sessions())
        client.send.assert_not_called()
