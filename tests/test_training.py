import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from robopilot.training import inspect_training_run


DEMO = Path(__file__).parent / "fixtures" / "training.json"


class TrainingTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(DEMO.read_text(encoding="utf-8"))
        self.file = Path(self.enterContext(TemporaryDirectory())) / "summary.json"

    def analyze(self, part):
        self.file.write_text(json.dumps(part), encoding="utf-8")
        return inspect_training_run(self.file)

    def test_demo_report_is_traceable(self):
        self.assertIn("未指定", inspect_training_run()["错误"])
        report = inspect_training_run(DEMO)
        self.assertEqual(report["来源"], "本地训练摘要")
        self.assertEqual(len(report["待复核"]), 5)
        self.assertIn("16.0%", str(report["指标"]))
        self.assertIn("13.2 ms", str(report["指标"]))
        self.assertNotIn("demo3", str(report))

    def test_comparison_uses_only_chosen_file(self):
        report = inspect_training_run(DEMO.with_name("training_comparison.json"))
        self.assertEqual(report["来源"], "本地训练摘要")
        self.assertEqual(report["待复核"], [])
        self.assertIn("2.0%", str(report["指标"]))

    def test_matched_policy_dimensions_do_not_authorize_deployment(self):
        policy = self.data["policy"]
        policy.update(runtime_obs_dim=48, inference_p99_ms=4)
        result = self.analyze({"policy": policy})
        self.assertEqual(result["待复核"], [])
        self.assertIn("不能据此批准", result["限制"])
        self.assertCountEqual(result["未提供"], ["il", "rl"])
        policy.update(runtime_action_dim=4, inference_p99_ms=10)
        self.assertEqual(len(self.analyze({"policy": policy})["待复核"]), 2)

    def test_separate_demonstrations(self):
        il = self.data["il"]
        il.update(val_episodes=["sample-private"], val_loss=[0.4, 0.3, 0.2])
        report = self.analyze({"il": il})
        self.assertEqual(report["待复核"], [])
        self.assertNotIn("sample-private", str(report))
        il.update(val_episodes=["demo1", "demo1"])
        self.assertIn("1 个示教回合", str(self.analyze({"il": il})))

    def test_different_window_sizes_use_rates(self):
        rl = dict(mean_return=[3, 1], episodes=[100, 1000], falls=[5, 10])
        result = self.analyze({"rl": rl})
        self.assertIn("5.0% → 1.0%", str(result))
        self.assertEqual(result["待复核"], [])

    def test_missing_ill_typed_and_nonfinite_values(self):
        for group, name, value in [
            ("rl", "falls", [0, 1, 101]), ("rl", "episodes", [0, 10, 20]),
            ("rl", "mean_return", [1, 2]), ("rl", "mean_return", [0, 2, float("nan")]),
            ("il", "val_loss", [1, float("inf"), 2]), ("il", "train_episodes", []),
            ("policy", "runtime_action_dim", True), ("policy", "policy_period_ms", 0),
            ("policy", "runtime_obs_dim", "48"), ("policy", "inference_p99_ms", -1)]:
            with self.subTest(group=group, field=name):
                result = self.analyze({group: {**self.data[group], name: value}})
                self.assertIn("错误", result)
                self.assertNotIn("待复核", result)

    def test_corrupt_unexpected_or_large_data_never_falls_back_to_demo(self):
        for invalid in ('{"policy":1,"policy":{}}', "{}", "bad", "0" * 65537,
                        '{"other":"PRIVATE"}', "[]", '{"rl":null}'):
            self.file.write_text(invalid, encoding="utf-8")
            result = inspect_training_run(self.file)
            self.assertIn("错误", result)
            self.assertNotIn("PRIVATE", str(result))
            self.assertNotIn("模拟", str(result))
            self.assertNotIn(str(self.file), str(result))
