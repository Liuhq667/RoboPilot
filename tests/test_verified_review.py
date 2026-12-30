import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from robopilot import project_report, project_scan
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.tools import run
from robopilot.transport import ChatError


def claim(code, label="PPO", strength="call"):
    return json.dumps({"claims": [{"module": code, "label": label, "strength": strength}]})


def call(name, **args):
    return {"role": "assistant", "tool_calls": [{"type": "function", "id": "r",
            "function": {"name": name, "arguments": json.dumps(args)}}]}


class VerifiedReviewTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.main = self.root / "main.py"
        self.main.write_text("from stable_baselines3 import PPO\nPPO()")
        self.client = Client("openai", "test", "test", "unit-test-placeholder")
        self.client.send = Mock(side_effect=AssertionError("no network"))
        self.s = Session(self.client, db=":memory:", project_root=self.root, save_history=True)
        self.addCleanup(self.s.close)

    def review(self, answer, *tools):
        self.client.send.side_effect = [*tools, {"role": "assistant", "content": answer}]
        return self.s.ask("/project ai")

    def test_unsupported_text_ids_labels_and_strengths_are_hidden(self):
        for raw in ("M99 的算法是 SAC", claim("M99"), claim("M1", "SAC"), claim("M1", strength="pattern"),
                    claim("M1").replace('"module":', '"module":"M99","module":'),
                    claim("M1").replace('"claims":', '"details":"SAC","claims":'), '{"claims":[null]}'):
            answer = self.review(raw)
            self.assertIn("未通过证据核验", answer)
            self.assertIn("PPO", answer)
            for marker in ("M99", "SAC"):
                self.assertNotIn(marker, answer + str(self.s.last) + self.s.ask("/trace"))
        self.assertFalse(self.s.turns)
        self.assertFalse(self.s.memory.sessions())

    def test_only_reachable_evidence_receives_a_local_citation(self):
        (self.root / "retired.py").write_text("from stable_baselines3 import SAC\nSAC()")
        self.assertIn("未通过证据核验", self.review(claim("M2", "SAC")))
        answer = self.review(claim("M1"))
        self.assertIn("已核验", answer)
        self.assertIn("M1 " + chr(96) + "main.py" + chr(96), answer)
        self.assertNotIn("main.py", str(self.client.send.call_args_list))

    def test_page_and_link_traversal_and_unseen_claim(self):
        names = [f"private_module_{i:02}" for i in range(50)]
        for n in names:
            (self.root / (n + ".py")).write_text("from stable_baselines3 import PPO\nPPO('hidden')")
        self.main.write_text("\n".join("import " + n for n in names))
        facts, ids = project_report.module_index(project_scan.explore(self.root))
        self.assertEqual(len(facts), 51)
        key = ids["main.py"]
        self.assertEqual(len(facts[key]["引用"]), 50)
        self.assertIn("M41", self.s.ask("/project preview 2"))
        self.assertIn("页码", self.s.ask("/project preview 99"))
        self.assertEqual(self.s.project_root, self.root)
        self.client.send.assert_not_called()
        self.assertIn("未通过证据核验", self.review(claim("M41")))
        result = self.review(claim("M41"), call("list_modules", page="2"),
                             call("inspect_links", module=key, page="2"))
        self.assertIn("已核验", result)
        self.assertIn("M41", result)
        payload = str(self.client.send.call_args_list)
        self.assertNotIn("private_module_", payload)
        self.assertNotIn("hidden", payload)
        for bad in (call("list_modules", page="3"), call("inspect_module", module="M999"),
                    call("inspect_links", module="M1", page="2")):
            with self.assertRaises(ChatError):
                self.review(claim("M1"), bad)

    def test_index_and_tool_responses_remain_bounded(self):
        from robopilot.project_review import Catalog
        facts = {f"M{i}": {"范围": "入口关联", "引用": [], "操作特征": [],
                           "线索": ["源码调用 PPO"] * 30} for i in range(1, 2049)}
        facts["M1"]["引用"] = list(facts)[1:]
        catalog = Catalog(facts)
        question, tools = catalog.request()
        self.assertLess(len(question), 6000)
        self.assertLess(len(str([t.schema(k) for k, t in tools.items()])), 5000)
        for name, args, marker in (("list_modules", {"page": "52"}, "M2048"),
                                   ("inspect_links", {"module": "M1", "page": "171"}, "M2048"),
                                   ("inspect_module", {"module": "M1"}, "M13")):
            item = run(tools[name], args, lambda text: True)
            self.assertIn(marker, str(item))
