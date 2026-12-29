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

    def test_filename_strings_are_not_launches(self):
        self.write("archive/old.py", "from stable_baselines3 import PPO\nPPO()")
        for code in ("memo='old.py'", "print('archive/old.py')",
                     "import subprocess\nsubprocess.run(['echo', 'archive/old.py'])"):
            with self.subTest(code=code):
                self.write("main.py", code)
                answer = self.s.ask("/project")
                self.assertIn("未确认", answer)
                self.assertNotIn("PPO", answer.split("其他")[0])
                self.assertIn("其他模块", self.s.ask("/project preview"))
        for code in ("import runpy\nrunpy.run_path('archive/old.py')",
                     "import subprocess, sys\nsubprocess.run([sys.executable, 'archive/old.py'])"):
            with self.subTest(code=code):
                self.write("main.py", code)
                self.assertIn("PPO", self.s.ask("/project").split("其他")[0])
                self.assertIn("入口引用链", self.s.ask("/evidence"))

    def test_unused_function_and_imported_main_guard_are_not_training_evidence(self):
        self.write("main.py", "from worker import choose as start\nstart()")
        self.write("worker.py", "from stable_baselines3 import SAC, PPO, DQN\n"
                   "def unused(): return PPO()\n"
                   "def make(): return SAC()\n"
                   "def choose(): return make()\n"
                   "if __name__ == '__main__': DQN()")
        answer = self.s.ask("/project")
        self.assertIn("SAC", answer.splitlines()[2])
        for algorithm in ("PPO", "DQN"):
            self.assertNotIn(algorithm, answer.splitlines()[2])
            self.assertNotIn("源码调用 " + algorithm, self.s.ask("/project preview"))
        self.assertIn("未确认调用", answer)
        self.write("main.py", "import worker")
        answer = self.s.ask("/project")
        self.assertIn("未确认", answer.splitlines()[2])
        self.assertNotIn("入口引用链", answer)
        self.write("main.py", "import worker as w\nw.unused()")
        answer = self.s.ask("/project")
        self.assertIn("PPO", answer.splitlines()[2])
        self.assertNotIn("SAC", answer.splitlines()[2])

    def test_dead_function_does_not_link_imports_or_promote_algorithm(self):
        self.write("main.py", "from stable_baselines3 import PPO\n"
                   "def unused():\n import archived\n return PPO().learn(100)")
        self.write("archived.py", "from stable_baselines3 import SAC\nSAC()")
        answer = self.s.ask("/project")
        self.assertIn("未确认", answer.splitlines()[2])
        self.assertNotIn("入口引用链", answer)
        self.assertNotIn("SAC", answer.split("其他")[0])
        preview = self.s.ask("/project preview")
        self.assertNotIn("训练接口", preview)
        self.assertNotIn("源码调用 PPO", preview)
        self.assertIn("未确认调用 PPO", preview)

    def test_guard_in_imported_module_and_shadowed_names_do_not_prove_a_call(self):
        self.write("train.py", "from worker import old\n"
                   "def run(old): old()\nrun(lambda: None)")
        self.write("worker.py", "from stable_baselines3 import DQN, SAC\n"
                   "def old(): return SAC()\nif __name__ == '__main__': DQN()")
        answer = self.s.ask("/project")
        self.assertIn("未确认", answer.splitlines()[2])
        self.assertNotIn("入口引用链", answer)

    def test_unlinked_algorithm_pattern_and_repeated_call_sites(self):
        source = ("import numpy as np\nfrom stable_baselines3 import SAC\n"
                  "def unused():\n SAC()\n delta = np.random.randn(8)\n a = score(w + delta)\n"
                  " b = score(w - delta)\n rewards = a - b\n w += delta * rewards / np.std(rewards)\n"
                  "if __name__ == '__main__': SAC()")
        self.write("main.py", source)
        answer = self.s.ask("/project")
        self.assertIn("SAC", answer.splitlines()[2])
        self.assertNotIn("ARS", answer.splitlines()[2])
        self.assertIn("main.py:10", answer)
        self.assertIn("未关联的实现特征", answer)

    def test_constructor_reaches_only_invoked_methods(self):
        self.write("main.py", "from stable_baselines3 import SAC, PPO\n"
                   "class Trainer:\n def __init__(self): self.make()\n"
                   " def make(self): SAC()\n def unused(self): PPO()\nTrainer()")
        answer = self.s.ask("/project")
        self.assertIn("SAC", answer.splitlines()[2])
        self.assertNotIn("PPO", answer.splitlines()[2])

    def test_local_launcher_resolves_only_the_python_script_argument(self):
        code = ("from pathlib import Path\nimport sys, subprocess\n"
                "ROOT = Path(__file__).resolve().parent\nLAB = ROOT / 'nested' / 'tasks'\n"
                "def main():\n def dispatch(path, *args):\n"
                "  cmd = [sys.executable, '-B', '-X', 'utf8', str(path), *map(str, args)]\n"
                "  subprocess.run(cmd, cwd=ROOT, check=True)\n"
                " dispatch(LAB / 'worker.py', 'old.py')\n"
                "if __name__ == '__main__': main()")
        self.write("nested/tasks/worker.py", "from stable_baselines3 import SAC\n"
                   "def execute(): return SAC()\nif __name__ == '__main__': execute()")
        self.write("nested/tasks/old.py", "from stable_baselines3 import PPO\nPPO()")
        self.write("archive/worker.py", "from stable_baselines3 import DQN\nDQN()")
        self.write("main.py", code)
        summary = self.s.ask("/project").splitlines()[2]
        self.assertIn("SAC", summary)
        self.assertNotIn("PPO", summary)
        self.assertNotIn("DQN", summary)
        for other in (code.replace("sys.executable", "'echo'"), code.replace("'-B'", "'-c'"),
                      code.replace("LAB /", "unknown /"), code.replace("subprocess.run(cmd,", "print(cmd,"),
                      code.replace("': main()", "': pass"), code.replace("str(path)", "'other.py'")):
            with self.subTest(other=other):
                self.write("main.py", other)
                self.assertIn("未确认", self.s.ask("/project").splitlines()[2])

    def test_console_entry_respects_target_function_and_refreshes_cached_scopes(self):
        self.write("src/engine.py", "from stable_baselines3 import SAC, PPO\n"
                   "def first(): SAC()\ndef second(): PPO()")
        for name, yes, no in (("first", "SAC", "PPO"), ("second", "PPO", "SAC")):
            self.write("pyproject.toml", f'[project.scripts]\ntrain = "engine:{name}"')
            summary = self.s.ask("/project").splitlines()[2]
            self.assertIn(yes, summary)
            self.assertNotIn(no, summary)

    def test_recursive_calls_and_imports_preserve_an_acyclic_entry_chain(self):
        self.write("main.py", "import worker\nworker.go()")
        self.write("worker.py", "import main\nfrom stable_baselines3 import PPO\n"
                   "def go():\n if retry: go()\n PPO()")
        first = self.s.ask("/project")
        self.assertIn("PPO", first.splitlines()[2])
        self.assertIn("入口引用链　`main.py` → `worker.py`", first)
        self.assertEqual(first, self.s.ask("/project"))

    def test_constant_true_branch_and_local_control_module_are_not_algorithm_evidence(self):
        self.write("control.py", "def lqr(): pass")
        self.write("main.py", "import control\ncontrol.lqr()\nif True: pass\nelse:\n"
                   " from stable_baselines3 import PPO\n PPO()")
        report = self.s.ask("/project")
        self.assertNotIn("LQR", report)
        self.assertNotIn("PPO", report)

    def test_long_chain_preserves_both_ends(self):
        self.write("main.py", "import stage0")
        for i in range(8):
            self.write(f"stage{i}.py", f"import stage{i+1}")
        self.write("stage8.py", "from stable_baselines3 import PPO\nPPO()")
        chain = next(row for row in self.s.ask("/project").splitlines() if "入口引用链" in row)
        self.assertIn("main.py", chain)
        self.assertIn("stage8.py", chain)

    def test_changing_manifest_refreshes_without_parse_on_hits(self):
        from robopilot import project_scan
        self.write("main.py", "import torch")
        self.write("pyproject.toml", '[project]\ndependencies=["gym"]')
        with patch.object(project_scan, "_declarations", wraps=project_scan._declarations) as parse:
            answer = self.s.ask("/project")
            self.assertIn("Gym", answer)
            self.assertEqual(answer, self.s.ask("/project"))
            self.assertEqual(parse.call_count, 1)
            self.write("pyproject.toml", '[project]\ndependencies=["jax"]')
            self.assertIn("JAX", self.s.ask("/project"))
            self.assertEqual(parse.call_count, 2)

    def test_inverse_or_swapped_main_guard_does_not_promote_unreached_side(self):
        for test in ('__name__ != "__main__"', '"__main__" != __name__'):
            with self.subTest(test=test):
                self.write("main.py", "from stable_baselines3 import SAC, PPO\n"
                           f"if {test}: PPO()\nelse: SAC()")
                headline = self.s.ask("/project").splitlines()[2]
                self.assertIn("SAC", headline)
                self.assertNotIn("PPO", headline)

    def test_broken_source_reuses_only_a_failure_marker_until_edited(self):
        from robopilot import project_scan
        self.write("train.py", "def never_store_unparsed_literal(")
        with patch.object(project_scan, "_module", wraps=project_scan._module) as parse:
            for _ in range(2):
                self.assertIn("跳过 1", self.s.ask("/project"))
            self.assertEqual(parse.call_count, 1)
            self.assertNotIn("never_store_unparsed_literal", repr(self.s.project_cache))
            self.write("train.py", "from stable_baselines3 import SAC\nSAC()")
            self.assertIn("SAC", self.s.ask("/project"))
            self.assertEqual(parse.call_count, 2)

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
            for denial in ("不要读取项目源码", "不要自动读取项目源码，只看 CPU 温度",
                           "不要直接扫描项目，告诉我怎么搭建环境", "禁止擅自去打开项目目录"):
                self.assertIn("未读取", self.s.ask(denial))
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
