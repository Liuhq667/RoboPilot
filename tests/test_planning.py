import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot.__main__ import parse
from robopilot.operations import Sources
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.transport import ChatError
from tests.support import FIXTURES, fixture_session
from tests.test_graph import call, message, STOP


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection", side_effect=AssertionError))
        self.client = Client("deepseek", "deepseek-flash", "test", "test-placeholder")
        self.client.send = Mock(return_value=STOP)

    def session(self, live=False, **kwargs):
        s = fixture_session(self.client if live else None, **kwargs)
        self.addCleanup(s.close)
        return s

    def test_balance_plan_changes_with_evidence(self):
        s = self.session(live=True)
        question = "机器人运行过程中突然失去了平衡"
        initial = {"get_imu_data", "get_motor_status", "get_error_logs"}
        extra = {"get_serial_status", "get_topic_frequency", "get_service_status"}
        with patch("robopilot.telemetry.Telemetry._collect", side_effect=AssertionError) as collect:
            preview = s.ask("/plan " + question)
            self.assertTrue(all(tool in preview for tool in initial))
            self.assertFalse(any(tool in preview for tool in extra))
            self.assertIsNone(s.last)
            collect.assert_not_called()
        result = s.ask("/check " + question)
        self.assertIn("左轮反馈超时", result)
        self.assertEqual(s.last["checklist"].keys(), initial | extra)
        self.assertEqual(s.last["calls"], 6)
        self.assertIn("调整计划", s.ask("/trace"))
        self.assertIn("并行采集", s.ask("/trace"))
        self.assertIn("已取证", s.ask("/plan"))
        s = self.session(live=True, healthy=True)
        s.ask("不要联网，" + question)
        self.assertEqual(s.last["checklist"].keys(), initial)
        self.assertEqual(s.last["calls"], 3)
        self.assertNotIn("调整计划", s.ask("/trace"))
        self.assertFalse(s.turns)
        self.client.send.assert_not_called()

    def test_unconfigured_telemetry_stays_unknown(self):
        s = self.session(sources=Sources(logs="off", telemetry="off"))
        self.assertIn("检测不到", s.ask("机器人突然失衡"))
        self.assertEqual(s.last["calls"], 0)
        self.assertFalse(s.last["evidence"])
        self.assertNotIn("模拟故障", s.ask("/evidence"))

    def test_restricts_declined_tools_in_preview_execution_and_live_agent(self):
        s = self.session(live=True)
        q = "只看 IMU，别查系统日志，机器人失衡"
        self.assertNotIn("get_system_logs", s.ask("/plan " + q))
        s.ask("/check " + q)
        self.assertEqual(list(s.last["checklist"]), ["get_imu_data"])
        self.client.send.side_effect = [message(call("get_system_logs"))]
        with self.assertRaises(ChatError):
            s.ask(q)
        schema = self.client.send.call_args.args[0]["tools"]
        self.assertEqual([t["function"]["name"] for t in schema], ["get_imu_data"])
        s.ask("/check 不要读训练曲线，只查 Sim2Real")
        self.assertEqual(list(s.last["checklist"]), ["inspect_sim2real"])

    def test_model_can_propose_then_skip_tools_without_claiming_evidence(self):
        s = self.session(live=True)
        self.client.send.side_effect = [
            message(call("propose_plan", json.dumps({"steps": "get_imu_data,get_motor_status"}))),
            message(call("get_imu_data")), STOP]
        answer = s.ask("帮我综合检查 IMU 和电机")
        self.assertIn("计划中未执行的检查 · get_motor_status", answer)
        self.assertIn("模型计划", s.ask("/trace"))
        self.assertEqual(s.last["checklist"]["get_imu_data"]["进度"], "已取证")
        self.assertEqual(s.last["checklist"]["get_motor_status"]["进度"], "待检查")
        self.assertIn("未执行", s.ask("/plan"))
        self.assertEqual(s.last["calls"], 2)
        self.assertNotIn(("get_motor_status", "{}"), s.last["evidence"])
        self.assertIn("get_motor_status", self.client.send.call_args.args[0]["messages"][0]["content"])

    def test_plan_never_executes_unknown_functions(self):
        s = self.session(live=True)
        self.client.send.side_effect = [
            message(call("propose_plan", json.dumps({"steps": "get_imu_data,erase_files"}))), STOP]
        s.ask("检查 IMU 和电机并制定计划")
        self.assertIn("错误", s.ask("/evidence"))
        self.assertNotIn("erase_files", s.ask("/plan"))
        self.assertEqual(s.last["calls"], 1)

    def test_sim2real_and_metrics_live_and_offline(self):
        s = self.session(live=True)
        s.ask("/check PPO 训练曲线和 Sim2Real 检查")
        self.assertEqual(s.last["calls"], 2)
        self.assertIn("并行采集", s.ask("/trace"))
        self.assertIn("首末", s.ask("/evidence"))
        self.assertIn("动作尺度", s.ask("/evidence"))
        yolo = self.session(live=True, metrics=FIXTURES / "yolo.csv")
        self.assertIn("YOLO", yolo.ask("/check 分析 YOLO 的 mAP"))
        self.assertIn("inspect_metrics", yolo.ask("/evidence"))
        self.assertIn("PPO", s.ask("/check PPO训练日志"))
        self.assertIn("分别指定", s.ask("/check PPO 和 YOLO 训练曲线"))
        self.assertFalse(s.last["evidence"])
        self.client.send.assert_not_called()
        self.client.send.side_effect = [message(call("inspect_metrics", '{"kind":"ppo"}', "p"),
                                                call("inspect_sim2real", "{}", "s")), STOP]
        answer = s.ask("请综合检查 PPO 训练曲线和 Sim2Real")
        self.assertIn("合成样例", answer)
        request = self.client.send.call_args.args[0]
        self.assertEqual([m["tool_call_id"] for m in request["messages"] if m["role"] == "tool"], ["p", "s"])
        self.assertIn("跌倒率", str(request))
        self.assertIn("观测顺序", str(request))

    def test_personal_file_does_not_mix_with_missing_sample(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "sensitive-filename.csv"
            s = self.session(metrics=file, sim2real=None, training=None)
            q = "/check PPO 训练曲线和 Sim2Real 检查"
            failed = s.ask(q)
            self.assertNotIn("模拟样例", failed)
            self.assertNotIn("Sim2Real 合成样例", failed)
            self.assertNotIn("sensitive-filename", failed)
            self.assertIn("未指定 --sim2real", failed)
            file.write_text("time/total_timesteps,rollout/ep_rew_mean\n1,5\n2,6\n", encoding="utf8")
            self.assertIn("本地训练曲线", s.ask(q))
            self.assertIn("记录数", s.ask("/evidence"))
            self.assertNotIn("sensitive-filename", s.ask("/sources"))
            self.assertNotIn("训练模拟样例", s.ask("/check 训练摘要"))

    def test_production_session_refuses_synthetic_sim2real_even_if_renamed(self):
        with TemporaryDirectory() as folder:
            renamed = Path(folder) / "custom.json"
            renamed.write_bytes((FIXTURES / "sim2real.json").read_bytes())
            s = Session(db=":memory:", source="off", sources=Sources(logs="off", telemetry="off"),
                        sim2real=renamed)
            self.addCleanup(s.close)
            answer = s.ask("/check Sim2Real 检查")
            self.assertNotIn("12.4 ms", answer)
            self.assertRegex(answer, "合成|synthetic|测试")
            self.assertNotIn("动作尺度", s.ask("/evidence"))
            self.assertNotIn("custom.json", answer)

    def test_mcp_is_opt_in_only(self):
        s = self.session()
        self.assertIn("默认关闭", s.ask("/mcp"))
        with self.assertRaises(ChatError):
            s.ask("/mcp mcp_demo_health")
        s = self.session(live=True, mcp=FIXTURES / "mcp.json")
        with patch("subprocess.Popen", side_effect=AssertionError):
            self.assertIn("mcp_demo_health", s.ask("/mcp"))
            s.ask("/check 你好")
        self.assertIn("76", s.ask("/mcp mcp_demo_health"))
        self.client.send.assert_not_called()
        self.client.send.side_effect = [message(call("mcp_demo_health")), STOP]
        s.ask("查询演示电量")
        self.assertIn("电量百分比", str(self.client.send.call_args))

    def test_cli_options_are_isolated(self):
        opts = parse(["--sim2real", "comparison.json", "--metrics", "progress.csv"])
        self.assertEqual((opts.robot, opts.sources.logs, opts.sources.telemetry), ("off", "off", "off"))
        for name in ("--sim2real", "--metrics", "--mcp"):
            for args in (["--eval", name, "test"], [name, " "]):
                with self.assertRaises(ChatError):
                    parse(args)
