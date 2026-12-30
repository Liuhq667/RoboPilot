from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from robopilot.session import Session


class FlowTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.session = Session(db=":memory:", project_root=self.root)
        self.addCleanup(self.session.close)

    def check(self, source, expected, *excluded):
        (self.root / "main.py").write_text(source, encoding="utf8")
        report = self.session.ask("/project")
        first = report.splitlines()[2]
        self.assertIn(expected, first)
        for label in excluded:
            self.assertNotIn(label, first)
        return report

    def test_instance_across_files_and_alias(self):
        (self.root / "engine.py").write_text(
            "from stable_baselines3 import PPO, SAC\nclass Trainer:\n"
            "    def train(self): PPO().learn(1000)\n    def old(self): SAC()\n")
        answer = self.check("from engine import Trainer as T\nrunner=T()\nother=runner\nother.train()",
                            "PPO", "SAC")
        self.assertIn("engine.py:3", answer)
        self.check("import engine as mod\nmod.Trainer().train()", "PPO", "SAC")
        self.check("from engine import Trainer\nrunner=Trainer()\nrunner=unknown()\nrunner.train()",
                   "未确认", "PPO", "SAC")

    def test_inherited_and_overridden_method(self):
        pre = ("from stable_baselines3 import PPO, SAC\n"
               "class Base:\n    def go(self): PPO()\n")
        self.check(pre + "class Job(Base): pass\nj=Job()\nj.go()", "PPO", "SAC")
        self.check(pre + "class Job(Base):\n    def go(self): SAC()\nj=Job()\nj.go()", "SAC", "PPO")

    def test_positional_and_keyword_forwarding(self):
        (self.root / "job.py").write_text(
            "def fit(policy, env):\n    policy('MlpPolicy', env).learn(42)\n"
            "def wrap(cls):\n    fit(env=None, policy=cls)\n")
        prefix = "from stable_baselines3 import PPO as A, SAC\nfrom job import wrap\n"
        report = self.check(prefix + "def old(): wrap(SAC)\nwrap(A)", "PPO", "SAC")
        self.assertIn("job.py:2", report)
        self.check(prefix + "wrap(cls=SAC)", "SAC", "PPO")
        self.check(prefix + "def old(): wrap(A)", "未确认", "SAC", "PPO")
        self.check(prefix + "def keep(x): return 0\nkeep(A)", "未确认", "PPO")

    def test_factory_and_instance_attribute(self):
        self.check("from stable_baselines3 import PPO, SAC\n"
                   "class Runner:\n    def __init__(self, cls): self.policy = cls\n"
                   "    def train(self): self.policy()\n"
                   "def factory(policy): return Runner(policy)\n"
                   "not_used=factory(SAC)\nselected=factory(PPO)\nselected.train()", "PPO", "SAC")

    def test_alias_shadowing_and_unreachable_branch(self):
        self.check("from stable_baselines3 import PPO\n"
                   "def consume(fn): fn()\n"
                   "def train(PPO): consume(PPO)\ntrain(lambda: None)", "未确认", "PPO")
        self.check("from stable_baselines3 import PPO\n"
                   "def consume(fn): fn()\nif False: consume(PPO)", "未确认", "PPO")

    def test_cyclic_calls_bounded_and_data_stays_local(self):
        self.check("from stable_baselines3 import PPO\n"
                   "def cycle(fn):\n    if retry: cycle(fn)\n    fn('hidden_string_not_cached')\n"
                   "cycle(PPO)", "PPO")
        self.assertNotIn("hidden_string_not_cached", repr(self.session.project_cache))
        self.assertFalse(self.session.turns)

    def test_imported_base_class_and_reexported_policy(self):
        (self.root / "base.py").write_text("from stable_baselines3 import PPO\n"
                                          "class Trainer:\n    def train(self): PPO()\n")
        (self.root / "api.py").write_text("from base import Trainer as Engine, PPO\nclass Run(Engine): pass")
        self.check("from api import Run\nRun().train()", "PPO")
        self.check("from api import Engine\nEngine().train()", "PPO")
        self.check("from api import PPO\ndef train(cls): cls()\ntrain(PPO)", "PPO")

    def test_arguments_respect_python_binding(self):
        start = "from stable_baselines3 import PPO, SAC\n"
        self.check(start + "def train(*, policy): policy()\ntrain(PPO)", "未确认", "PPO")
        self.check(start + "def train(policy, /): policy()\ntrain(policy=PPO)", "未确认", "PPO")
        self.check(start + "def train(policy=PPO): policy()\ntrain()", "PPO")
        self.check(start + "def train(*, policy=PPO): policy()\ntrain(policy=SAC)", "SAC", "PPO")

    def test_local_rebindings_relative_imports_and_dead_statements(self):
        start = "from stable_baselines3 import PPO\n"
        self.check(start + "def run(): PPO()\nrun=unknown\nrun()", "未确认", "PPO")
        self.check("from .stable_baselines3 import PPO\ndef run(fn):fn()\nrun(PPO)", "未确认", "PPO")
        self.check(start + "def run(fn):\n    return None\n    fn()\nrun(PPO)", "未确认", "PPO")

    def test_flow_limit_disclosure_survives_cache_hit(self):
        from unittest.mock import patch
        from robopilot.project_flow import Resolver

        def exhaust(resolver, path, scope):
            resolver.limited = True
            return []

        with patch.object(Resolver, "follow", exhaust):
            self.check("import numpy", "未确认")
        self.assertIn("上限", self.session.ask("/project"))
