import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from robopilot.metrics import inspect_metrics
from robopilot.privacy import safe_text


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "private-progress.csv"

    def analyze(self, text, kind="auto"):
        self.path.write_text(text, encoding="utf-8-sig")
        report = inspect_metrics(self.path, kind=kind)
        serialized = json.dumps(report, ensure_ascii=False, allow_nan=False)
        self.assertTrue(safe_text(serialized))
        self.assertLess(len(serialized), 5000)
        self.assertNotIn("private", serialized)
        self.assertNotIn("模拟", report["来源"])
        return report

    def test_only_explicit_files_are_analyzed(self):
        for kind, issue in (("yolo", "过拟合"), ("ppo", "回报上升但跌倒率也上升")):
            with self.subTest(kind=kind):
                self.assertIn("未指定", inspect_metrics(kind=kind)["错误"])
                demo = Path(__file__).parent / "fixtures" / (kind + ".csv")
                report = inspect_metrics(demo, kind=kind)
                expected = "YOLO" if kind == "yolo" else "PPO 兼容格式（算法未确认）"
                self.assertEqual(report["类型"], expected)
                self.assertEqual(report["记录数"], 8)
                self.assertEqual("本地训练曲线", report["来源"])
                self.assertIn(issue, str(report["待复核"]))
                self.assertIn("不能", report["限制"])
                self.assertEqual(inspect_metrics(demo), report)
        self.assertEqual(inspect_metrics(), inspect_metrics(kind="ppo"))
        self.assertIn("错误", inspect_metrics(kind="private"))

    def test_shared_metrics_never_identify_an_algorithm(self):
        for column in ("mean_return", "mean_reward", "eval/mean_return", "rollout/ep_rew_mean",
                       "fall_rate", "train/approx_kl", "clip_fraction", "entropy_loss",
                       "train/value_loss", "explained_variance"):
            for kind in ("auto", "ppo"):
                with self.subTest(column=column, kind=kind):
                    report = self.analyze(f"step,{column}\n1,0.2\n2,0.4\n", kind)
                    self.assertEqual(report["类型"], "强化学习（算法未确认）")
                    self.assertEqual(report["横轴"], "step 1 → 2")
                    self.assertEqual(len(report["指标"]), 1)
                    self.assertNotIn("PPO", str(report))
                    if kind == "ppo":
                        self.assertIn("无法核实指定算法", report["限制"])

    def test_incomplete_or_unreliable_optimization_pairs_stay_generic(self):
        header = "step,mean_return,train/approx_kl,train/clip_fraction\n"
        for values in ("1,5,,\n", "1,5,.01,\n2,6,,.02\n",
                       "1,5,.01,5\n", "1,5,.01,.2\n2,6,NaN,.3\n"):
            with self.subTest(values=values):
                report = self.analyze(header + values)
                self.assertEqual(report["类型"], "强化学习（算法未确认）")
                self.assertIn("回报", str(report["指标"]))
        report = self.analyze("step,approx_kl,clip_fraction\n1,0,0\n")
        self.assertEqual(report["类型"], "PPO 兼容格式（算法未确认）")
        self.assertIn("不能确认", report["限制"])

    def test_yolo_padded_header_and_best_epoch(self):
        report = self.analyze(" epoch , metrics/mAP50-95(B) ,private\n"
                              "1,0.3,private\n2,0.8,private\n3,0.7,private\n4,0.7,private\n")
        self.assertEqual(report["类型"], "YOLO")
        self.assertIn("80.0%", str(report["指标"]))
        self.assertIn("epoch 2", str(report["指标"]))
        self.assertIn("70.0%", str(report["指标"]))
        self.assertTrue(report["未提供"])
        self.assertNotIn("过拟合", str(report["待复核"]))

    def test_reloads_csv_and_detects_improvement(self):
        text = "step,mean_reward,fall_rate\n1,-15,0.2\n2,-12,0.2\n3,0,0.1\n4,1,0.1\n"
        report = self.analyze(text)
        self.assertFalse(report["待复核"])
        self.assertIn("20.0% → 10.0%", str(report["指标"]))
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write("5,4,0.1\n")
        self.assertEqual(inspect_metrics(self.path)["记录数"], 5)
        self.assertIn("错误", inspect_metrics(self.path, kind="yolo"))

    def test_sparse_rows_and_missing_axis(self):
        report = self.analyze("rollout/ep_rew_mean,eval/fall_rate,train/approx_kl\n"
                              "1,,\n,0.01,0.01\n4,,0.02\n,0.4,0.02\n")
        self.assertIn("记录序号", report["横轴"])
        self.assertIn("未对齐", str(report))
        self.assertNotIn("回报上升但跌倒率也上升", str(report))
        self.assertNotIn("非有限", str(report["待复核"]))

    def test_unreliable_values_not_used_for_correlations(self):
        for invalid in ("NaN", "+inf", "-Infinity", "1e500", "private", "2", "-0.5", "=1+1"):
            with self.subTest(invalid=invalid):
                report = self.analyze("step,eval/mean_reward,eval/fall_rate\n1,1,0.01\n2,2,0.02\n"
                                      f"3,3,{invalid}\n4,4,0.2\n5,5,0.4\n")
                self.assertIn("异常值", str(report["待复核"]))
                self.assertNotIn("回报上升但跌倒率也上升", str(report))

    def test_performance_drop_not_a_causal_claim(self):
        r = self.analyze("epoch,train/box_loss,val/box_loss\n1,2,0.3\n2,1,0.6\n")
        self.assertNotIn("过拟合", str(r["待复核"]))
        self.assertTrue(r["未提供"])
        r = self.analyze("epoch,train/box_loss,val/cls_loss\n1,4,0.1\n2,3,0.2\n3,2,0.3\n4,1,0.4\n")
        self.assertNotIn("过拟合", str(r["待复核"]))

    def test_early_and_recent_windows_do_not_include_middle_samples(self):
        rows = ["rollout/ep_rew_mean,rollout/fall_rate"]
        rows += ["-1,0.1"] * 5 + ["1000,0.9"] + ["3,0.15"] * 5
        report = self.analyze("\n".join(rows))
        self.assertIn("采样回报 -1 → 3", str(report["待复核"]))
        self.assertIn("采样跌倒率 10.0% → 15.0%", str(report["待复核"]))
        self.assertIn("各 5 点", str(report["待复核"]))

    def test_invalid_eval_reward_never_falls_back_to_rollout(self):
        report = self.analyze("step,rollout/ep_rew_mean,eval/mean_reward,eval/fall_rate\n"
                              "1,0,5,.1\n2,1,4,.1\n3,2,3,.2\n4,3,2,.2\n5,4,NaN,.2\n")
        self.assertIn("4.5 → 2.5", str(report["指标"]))
        self.assertIn("评估回报 有 1 个异常值", str(report["待复核"]))
        self.assertNotIn("跌倒率上升", str(report["待复核"]))
        self.assertNotIn("回报上升", str(report["待复核"]))
        self.assertIn("不能归因", str(report["未提供"]))

    def test_cross_source_metrics_show_separate_values_only(self):
        for header in ("rollout/ep_rew_mean,eval/fall_rate", "eval/mean_reward,rollout/fall_rate",
                       "mean_reward,eval/fall_rate", "rollout/ep_rew_mean,fall_rate"):
            with self.subTest(header=header):
                report = self.analyze(header + "\n1,.1\n2,.1\n3,.2\n4,.2\n")
                self.assertEqual(len(report["指标"]), 2)
                self.assertFalse(report["待复核"])
                self.assertIn("不能归因", str(report["未提供"]))
        same = self.analyze("mean_reward,fall_rate\n1,.1\n2,.1\n3,.2\n4,.2\n")
        self.assertIn("回报上升但跌倒率也上升", str(same["待复核"]))

    def test_rounding_does_not_create_invisible_trends(self):
        report = self.analyze("eval/mean_reward,eval/fall_rate\n1,.11101\n1,.11101\n"
                              "1.0000001,.11102\n1.0000001,.11102\n")
        self.assertFalse(report["待复核"])
        report = self.analyze("eval/mean_reward,eval/fall_rate\n1,.1\n1,.1\n"
                              "1.0000001,.2\n1.0000001,.2\n")
        self.assertIn("跌倒率上升", str(report["待复核"]))
        self.assertNotIn("回报上升", str(report["待复核"]))
        yolo = self.analyze("train/box_loss,val/box_loss\n1.0000001,2\n1.0000001,2\n1,3\n1,3\n")
        self.assertNotIn("过拟合", str(yolo))

    def test_all_invalid_points_remain_unknown(self):
        text = "time/total_timesteps,rollout/ep_rew_mean\n1,NaN\n2,private\n3,\n4," + "9" * 10000 + "n"
        report = self.analyze(text)
        self.assertIn("3 个异常值", str(report["待复核"]))
        self.assertIn("无有效记录", str(report["未提供"]))
        self.assertEqual(report["指标"], [])

    def test_rejects_untrusted_or_ambiguous_inputs(self):
        for csv in ("", "private\n1\n", "epoch,train/box_loss\n", "epoch,train/box_loss\n1,0.1,private",
                    "mean_reward\n2\x00", "mean_reward\n" + "1\n" * 50001,
                    "step,fall_rate\n2,0.2\n2,0.3", "step,mean_reward\n2,15\n1,20",
                    "epoch,train/box_loss,mean_reward\n1,1,2", "epoch,val/cls_loss,val/cls_loss\n1,2,3",
                    "step,mean_reward\nprivate,2", "mean_reward,private\n2,\"unterminated"):
            with self.subTest(csv=csv):
                self.assertIn("错误", self.analyze(csv))
        for path in (self.path.with_suffix(".pt"), self.path.parent, self.path.with_name("absent.csv")):
            self.assertIn("错误", inspect_metrics(path))
        self.path.write_bytes(b"private\xff")
        self.assertIn("错误", inspect_metrics(self.path))
        self.path.write_bytes(b"x" * (8 * 1024 * 1024 + 1))
        self.assertIn("错误", inspect_metrics(self.path))
