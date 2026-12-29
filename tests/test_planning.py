import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from robopilot import planning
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

    def test_classify_once_per_turn_without_caching_the_reading(self):
        s = self.session()
        with patch.object(planning, "targets", wraps=planning.targets) as classify:
            for i in range(2):
                s.ask("/check 只检查内存")
                self.assertEqual(s.last["calls"], 1)
                self.assertEqual(classify.call_count, i + 1)

    def test_local_decisions_do_not_load_memory_or_history(self):
        s = self.session()
        with patch.object(s.memory, "notes", side_effect=AssertionError), patch(
                "robopilot.session._recent", side_effect=AssertionError):
            self.assertTrue(s.ask("你好"))
            self.assertTrue(s.ask("检查内存"))
        self.assertEqual(len(s.turns), 2)

    def test_online_readings_require_current_evidence_regardless_of_wording(self):
        s = self.session(live=True)
        for question, claim in (
            ("我的 CPU 温度是多少", "CPU 温度为 66°C。"),
            ("如何看 CPU，帮我实测一下", "42 度。"),
            ("CPU 现在几度", "66 度。"),
            ("请解释我的 CPU 当前温度是多少", "66°C。"),
            ("CPU 的温度怎么样", "有 60 度。"),
            ("我电脑的状态如何？", "一切正常。"),
            ("这台电脑的 CPU 型号是什么", "处理器是测试型号。"),
            ("What is my CPU temperature?", "It is 66 degrees."),
            ("How much memory is free?", "16 GiB."),
            ("我的电机在线吗", "电机在线。"),
            ("我的显存还剩多少", "还剩 8 GB。"),
            ("你好", "你的 CPU 温度为 66°C。"),
            ("你好", "CPU 温度为 66"),
            ("你好", "Your GPU is at 52°C."),
            ("你好", "你的电机全部在线。"),
            ("你好", "你的 CPU 型号是 14900K。"),
            ("你好", "当前内存剩余 16 GiB。"),
            ("你好", "GPU usage is 10%."),
            ("你好", "检测到机器人关节全部正常。"),
            ("什么是处理器？", "实测你的 CPU 温度为 66℃。"),
        ):
            with self.subTest(question=question, claim=claim):
                self.client.send.return_value = {"role": "assistant", "content": claim}
                answer = s.ask(question)
                self.assertIn("未取得", answer)
                self.assertNotIn(claim, answer)
                self.assertNotIn(claim, s.ask("/history"))
                self.assertEqual(s.last["calls"], 0)

    def test_wrong_or_missing_temperature_evidence_does_not_validate_a_claim(self):
        question = "我的 CPU 温度是多少"
        for tool, data in (
            ("get_cpu_info", {"物理核心数": 8}),
            ("get_gpu_info", {"GPU 温度 (°C)": 66}),
            ("propose_plan", {"计划": ["get_cpu_temperature"]}),
            ("get_cpu_temperature", {"错误": "传感器不可用"}),
            ("get_cpu_temperature", {"来源": "主机", "CPU 温度 (°C)": None}),
            ("get_cpu_temperature", {}),
        ):
            with self.subTest(tool=tool, data=data):
                result = {"answer": "温度 66°C，状态正常。", "evidence": {(tool, "{}"): data}}
                self.assertNotIn("66", planning.check_observations(question, result))

    def test_online_readings_come_from_fresh_tools_even_when_model_changes_values(self):
        s = self.session(live=True)
        fake = {"role": "assistant", "content": "CPU 温度为 99°C。"}
        self.client.send.side_effect = [message(call("get_cpu_temperature")), fake, fake]
        with patch("robopilot.pc_tools.get_cpu_temperature", return_value={"CPU 温度 (°C)": 42.5}):
            answer = s.ask("What is my CPU temperature?")
        self.assertIn("42.5", answer)
        self.assertIn("助手所在主机", answer)
        self.assertNotIn("99°C", answer)
        self.assertIn("未取得", s.ask("我的 CPU 温度是多少"))
        self.assertFalse(s.last["evidence"])

    def test_live_advice_can_follow_a_real_measurement(self):
        s = self.session(live=True)
        advice = "建议检查散热器接触情况，确认风扇是否正常。"
        self.client.send.side_effect = [message(call("get_cpu_temperature")),
                                        {"role": "assistant", "content": advice}]
        with patch("robopilot.pc_tools.get_cpu_temperature", return_value={"CPU 温度 (°C)": 42.5}):
            self.assertIn(advice, s.ask("核对一下 CPU 温度，给我些建议"))

    def test_model_cannot_invent_values_after_reading_other_hardware_fields(self):
        result = {"answer": "Your GPU is healthy.", "evidence": {
            ("get_gpu_info", "{}"): {"显示适配器": [], "说明": "未检测到显卡。"}}}
        self.assertNotIn("healthy", planning.check_observations("Is my GPU working?", result))
        result = {"answer": "剩余 28 GiB", "evidence": {
            ("get_memory_info", "{}"): {"系统可见总内存 (GiB)": 28, "当前可用内存 (GiB)": 4.5}}}
        answer = planning.check_observations("内存剩余多少？", result)
        self.assertIn("当前可用内存 (GiB) 4.5", answer)
        self.assertNotIn("剩余 28", answer)

    def test_temperature_paraphrases_use_same_tool_locally(self):
        s = self.session(live=True)
        with patch("robopilot.pc_tools.get_cpu_temperature", return_value={"CPU 温度 (°C)": 42.5}):
            for question in ("CPU 现在几度？", "What is my CPU temperature?", "处理器 的 温度是多少"):
                with self.subTest(question=question):
                    self.assertIn("42.5", s.ask("/check " + question))
                    self.assertEqual([k[0] for k in s.last["evidence"]], ["get_cpu_temperature"])
        self.client.send.assert_not_called()
        self.assertIn("get_oom_logs", planning.objectives("check out of memory events"))

    def test_online_concept_and_general_advice_are_not_measurements(self):
        s = self.session(live=True)
        for question, explanation in (
            ("假设 D 盘空闲 68 GiB，写入 40 GiB 后还剩多少？", "D 盘还剩 28 GiB。"),
            ("什么是 CPU 温度？", "这是传感器的温度读数。"),
            ("What is a CPU?", "It is a processor."),
            ("显存和内存的区别是什么？", "显卡可能有 8 GB 显存，系统内存可以是 32 GB。"),
            ("How do I check CPU temperature?", "Check the sensors available to your OS."),
            ("CPU 温度一般多少合适？", "例如 55°C 是否合适，要看处理器型号和负载。"),
            ("如何降低 GPU 的显存占用？", "可以尝试减小批次。"),
            ("如何查看 GPU 温度？", "可以先确认 GPU 状态是否正常。"),
            ("帮我用 Python 写一个排序函数", "可以用 sorted。"),
            ("帮我写个 Python 脚本", "可以。"),
            ("请解释这个错误 NameError", "名称没有定义。"),
            ("我想学 Python 编程", "从简单的函数开始。"),
        ):
            with self.subTest(question=question):
                self.client.send.return_value = {"role": "assistant", "content": explanation}
                self.assertEqual(s.ask(question), explanation)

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
        answer = s.ask("请综合检查 PPO 训练曲线和 Sim2Real")
        self.assertIn("合成样例", answer)
        self.assertIn("跌倒率", s.ask("/evidence"))
        self.assertIn("观测顺序", s.ask("/evidence"))
        self.assertFalse(s.last["online"])
        self.assertFalse(s.turns)
        self.client.send.assert_not_called()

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
