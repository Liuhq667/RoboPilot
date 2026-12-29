from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot import h10
from robopilot.__main__ import parse
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.transport import ChatError


HEADER = "iteration,episodes,train_mean_score,val_quality,val_pass,val_n"
CURVE = HEADER + "\n0,7,,0.1,3,7\n1,21,2,0.9,7,7\n2,35,-3,0.2,1,7\n"


class H10Tests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.lab = self.root / "hardware/Project/experiments/h10_loop"
        self.file = self.write(self.lab / "training/rounds.csv", CURVE)
        self.other = self.root / "handoff_results/20300101_050012_short_private"

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf8")
        return path

    def session(self, client=None):
        s = Session(client, db=":memory:", h10_root=self.root, save_history=True)
        self.addCleanup(s.close)
        return s

    def test_baseline_reloads_and_separates_validation_from_training(self):
        s = self.session()
        result = s.ask("/h10")
        for word in ("平衡基线", "验证", "第 1 轮", "第 2 轮", "7/7", "1/7", "回落", "35"):
            self.assertIn(word, result)
        self.assertNotIn("PPO", result)
        self.assertNotIn("ARS", result)
        self.assertIn("H10", s.ask("/sources"))
        self.assertIn("已取证", s.ask("/plan"))
        self.assertIn("inspect_h10", s.ask("/trace"))
        self.assertIn("7/7", s.ask("/evidence"))
        self.file.write_text(CURVE.replace("0.2,1,7", "1.7,6,7"))
        self.assertIn("6/7", s.ask("/check H10 训练情况"))
        self.assertNotIn("回落", s.ask("/evidence"))
        self.assertEqual(s.memory.sessions(), [])

    def test_local_only_in_live_mode_and_no_training_in_next_prompt(self):
        client = Client("openai", "gpt-6.3-astra", "test", "unit-test-placeholder")
        client.send = Mock(side_effect=AssertionError("禁止联网"))
        s = self.session(client)
        previous = list(s.turns)
        for prompt in ("/h10", "检查 EvoBot-H10 的训练结果", "我的 H10 训练情况如何", "/check H10 训练记录", "帮我看看H10训练曲线", "/h10 base"):
            self.assertIn("7/7", s.ask(prompt))
            self.assertFalse(s.last["online"])
        self.assertNotIn("inspect_h10", s._tools("检查 H10"))
        self.assertEqual(s.turns, previous)
        self.assertEqual(s.memory.sessions(), [])
        self.assertEqual(s.meter.monthly().count, 0)
        self.assertIn("未调用在线模型", s.usage_line())
        client.send.assert_not_called()
        client.send.return_value = {"role": "assistant", "content": "好的"}
        client.send.side_effect = None
        s.ask("你好")
        payload = str(client.send.call_args)
        for term in ("7/7", "val_quality", str(self.root), "inspect_h10"):
            self.assertNotIn(term, payload)

    def test_motion_batch_latest_and_explicit_natural_language(self):
        motion = self.root / "handoff_results/20300102_050010_motion_private"
        self.write(motion / "cem/rounds.csv", "round,kind,mean_val,best_iter,best_mean\n0,jump,8,0,8\n")
        self.write(motion / "climb/rounds.csv", "generation,h_mm,mean_val,best_gen,passed,strict\n0,29,7,0,0,0\n")
        s = self.session()
        overview = s.ask("/h10")
        for keyword in ("跳跃", "爬升课程"):
            self.assertIn(keyword, overview)
        self.assertNotIn("MuJoCo", overview)
        latest = s.ask("/h10 latest")
        self.assertIn("爬升课程", latest)
        self.assertNotIn("平衡基线", latest)
        self.assertIn("跳跃", s.ask("只看 H10 跳跃搜索"))
        self.assertNotIn("爬升课程", s.ask("/evidence"))
        with patch.object(h10, "_read", side_effect=AssertionError("不应加载训练表")):
            self.assertIn("未确认", s.ask("EvoBot-H10 用的是什么强化学习框架"))
            self.write(self.lab / "main.py", "import gymnasium as gym\ngym.make('env')")
            fresh = s.ask("/h10 framework")
            self.assertIn("Gymnasium", fresh)
            self.assertNotIn("MuJoCo", fresh)
            self.assertIn("冻结", s.ask("/h10 help"))
            self.assertIn("未读取", s.ask("不需要读取 H10 的训练数据"))

    def test_wrong_evaluation_table_does_not_get_mislabeled(self):
        self.write(self.lab / "confirmation/summary.csv", "method,group,condition,seed,ok\nARS,normal,flat,6,True\n")
        self.assertIn("错误", h10.inspect(self.root, "confirm"))

    def test_grouped_runs_are_separate_even_at_same_timestamp(self):
        for tag in ("watch", "short"):
            self.write(self.root / ("handoff_results/20300102_011011_" + tag + "_trial/training/rounds.csv"), CURVE)
        latest = h10.inspect(self.root, "latest")
        self.assertEqual(len(latest["记录"]), 1)
        self.assertEqual(len(h10.inspect(self.root, "list")["记录"]), 3)

    def test_consistent_iteration_zero_and_validation_counts(self):
        for data in (CURVE.replace("7,,", "7,NaN,"), CURVE.replace("0,7,,", "0,8,,"),
                     CURVE.replace("1,21,", "1,14,")):
            self.file.write_text(data)
            self.assertIn("错误", h10.inspect(self.root, "base"))

    def test_no_online_fallback_on_missing_path_and_no_inspection_on_denial(self):
        c = Client("openai", "one", "test", "unit-test-placeholder")
        c.send = Mock(side_effect=AssertionError("禁止联网"))
        s = self.session(c)
        with patch.object(h10, "inspect", side_effect=AssertionError("不应读取文件")):
            self.assertIn("未读取", s.ask("不要检查 H10 训练"))
            self.assertIn("尚未执行", s.ask("/plan 检查H10训练"))
        s.h10_root = None
        self.assertIn("--h10", s.ask("检查 H10 训练情况"))
        self.assertIn("证据不足", s.ask("/plan"))
        c.send.assert_not_called()

    def test_list_selection_and_no_implicit_other_run_on_bad_data(self):
        data = self.write(self.other / "training/rounds.csv", CURVE.replace("0.9,7,7", "1.4,5,7"))
        self.write(self.other / "training/best.json", "NEVER_LOAD")
        s = self.session()
        runs = s.ask("/h10 list")
        self.assertIn("2030-01-01", runs)
        self.assertNotIn("private", runs)
        self.assertIn("5/7", s.ask("/h10 2"))
        self.assertIn("7/7", s.ask("/h10 base"))
        self.assertNotIn("5/7", s.ask("/h10 base"))
        data.write_text("unsafe-raw-field")
        self.assertIn("无法", s.ask("/h10 latest"))
        self.assertNotIn("unsafe-raw-field", s.ask("/evidence"))
        self.assertNotIn("7/7", s.ask("/evidence"))
        self.assertNotIn(str(self.root), runs + s.ask("/trace") + s.ask("/evidence"))
        self.assertNotIn("7/7", s.ask("/h10 ../../training"))
        self.assertNotIn("7/7", s.ask("/h10 99"))

    def test_stairs_variants_do_not_invent_denominators(self):
        d = self.root / "handoff_results"
        for tag, fields in [("stairs", "val_crossed,val_strict"), ("50mm", "passed,strict")]:
            self.write(d / ("20300201_040000_" + tag + "_test/training/rounds.csv"),
                       "iteration,episodes,val_quality,best_round," + fields + "\n0,6,3.5,0,5,2\n1,20,3.4,0,2,1\n")
            answer = self.session().ask("/h10 " + tag)
            self.assertIn("严格", answer)
            self.assertIn("第 0 轮", answer)
            self.assertNotIn("5/6", answer)
            self.assertNotIn("2/20", answer)

    def test_inconsistent_data_is_not_treated_as_valid(self):
        for data in (CURVE.replace("0.9", "NaN"), CURVE.replace("0.2", "1e999"),
                     CURVE.replace("7,7\n", "8,7\n"), CURVE.replace("2,35", "1,35"),
                     CURVE.replace("2,35", "2,12"), CURVE.replace("val_pass", "val_n"),
                     CURVE + "junk", "", CURVE.replace("0.9", "arbitrary-private-marker")):
            with self.subTest(size=len(data)):
                self.file.write_text(data)
                result = h10.inspect(self.root, "base")
                self.assertIn("错误", result)
                self.assertNotIn("private", str(result))

    def test_block_symlinks_large_files_and_invalid_paths(self):
        self.file.unlink()
        try:
            self.file.symlink_to(self.write(self.root / "outside", CURVE))
        except OSError:
            self.skipTest("当前系统不允许创建符号链接")
        self.assertIn("错误", h10.inspect(self.root, "base"))
        self.file.unlink()
        self.file.write_text(CURVE)
        with patch.object(h10, "MAX_BYTES", 12):
            self.assertIn("错误", h10.inspect(self.root, "base"))
        self.file.parent.rename(self.lab / "external")
        self.file.parent.symlink_to(self.lab / "external", target_is_directory=True)
        self.assertIn("错误", h10.inspect(self.root, "base"))

    def test_latest_respects_batch_boundaries_with_flat_tables(self):
        layout = self.root / "test-layout.toml"
        custom = h10.DEFAULT_LAYOUT.read_text(encoding="utf8").replace("training/rounds.csv", "curve.csv")
        self.write(layout, custom)
        self.write(self.other / "curve.csv", CURVE)
        self.write(self.root / "handoff_results/20300102_051230_other/curve.csv", CURVE)
        with patch.object(h10, "LOCAL_LAYOUT", layout):
            latest = h10.inspect(self.root, "latest")
        self.assertEqual(len(latest["记录"]), 1)
        self.assertNotIn("平衡短训", str(latest))

    def test_refused_reads_stay_private(self):
        s = self.session()
        with patch.object(h10, "inspect", side_effect=AssertionError):
            for q in ("别读取 H10 训练记录", "无需读取 H10 训练数据", "不要打开 H10 训练记录",
                      "不用再读取 H10 训练数据", "禁止加载 H10 的实验", "不要查看 H10 训练记录", "不要把 H10 的训练数据上传"):
                self.assertIn("未读取", s.ask(q))

    def test_layout_supports_different_project_structure_and_rejects_escapes(self):
        layout = self.root / "test-layout.toml"
        custom = h10.DEFAULT_LAYOUT.read_text(encoding="utf8").replace(
            "hardware/Project/experiments/h10_loop", "alternate/run").replace(
            "training/rounds.csv", "stats/curve.csv")
        self.write(self.root / "alternate/run/stats/curve.csv", CURVE.replace("0.2,1,7", "0.2,4,7"))
        with patch.object(h10, "LOCAL_LAYOUT", layout):
            self.write(layout, custom)
            self.assertIn("4/7", self.session().ask("/h10 base"))
            for path in ("../elsewhere", "/outside", "other/../../private", ".hidden", "D:/other"):
                self.write(layout, custom.replace("alternate/run", path))
                self.assertIn("错误", h10.inspect(self.root, "base"))
            self.write(layout, custom.replace('base = ["平衡基线", "stats/curve.csv"]',
                                               'base = {a="abc","b.csv"="foo"}'))
            self.assertIn("错误", h10.inspect(self.root, "help"))
            self.write(layout, "not a profile")
            self.assertIn("错误", h10.inspect(self.root, "base"))

    def test_named_non_record_questions_do_not_load_tables_or_switch_projects(self):
        s = self.session()
        with patch.object(h10, "_tables", side_effect=AssertionError):
            for query in ("什么是 H10", "只看 H10 源码", "帮我看看 H10", "介绍一下 H10 训练"):
                self.assertNotIn("7/7", s.ask(query))

    def test_cli_and_config(self):
        self.assertEqual(parse(["--h10", str(self.root)]).h10, str(self.root))
        for args in (["--h10", ""], ["--h10", "tests/fixtures"], ["--h10", "//server/data"],
                     ["--eval", "--h10", str(self.root)]):
            with self.assertRaises(ChatError):
                parse(args)
        config = self.root / "h10.local"
        with patch.object(h10, "CONFIG", config):
            self.assertIsNone(h10.local_root())
            config.write_text(str(self.root) + "\n", encoding="utf-8")
            self.assertEqual(Path(h10.local_root()), self.root)
            config.write_text("relative/path\n", encoding="utf-8")
            self.assertIsNone(h10.local_root())


class H10ChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_window_renders_local_summary_without_credentials_or_billing(self):
        from textual.widgets import Markdown, Static
        from robopilot.ui import PilotApp
        root = Path(self.enterContext(TemporaryDirectory()))
        csv = root / "hardware/Project/experiments/h10_loop/training/rounds.csv"
        csv.parent.mkdir(parents=True)
        csv.write_text(CURVE, encoding="utf8")
        client = Client("openai", "test-model", "test", "unit-test-placeholder")
        client.send = Mock(side_effect=AssertionError("禁止联网"))
        session = Session(client, db=":memory:", h10_root=root, save_history=True)
        self.addCleanup(session.close)
        app = PilotApp(session)
        async with app.run_test(size=(90, 30)) as pilot:
            app.prompt.value = "/h10"
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            text = app.query_one(Markdown).source
            self.assertIn("验证通过 7/7", text)
            self.assertNotIn(str(root), text)
            self.assertIn("未调用在线模型", str(app.query_one("#meter", Static).content))
            self.assertEqual(session.turns, [])
            with patch("robopilot.rl_environment._probe", return_value=None):
                app.prompt.value = "帮我检查一下我的强化学习环境"
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
            result = list(app.query(Markdown))[-1].source
            self.assertIn("强化学习环境", result)
            self.assertNotIn("--training", result)
            self.assertEqual(session.mode, "live")
            self.assertIn("inspect_rl_environment", session.last["checklist"])
            self.assertEqual(session.meter.monthly().count, 0)
            client.send.assert_not_called()
