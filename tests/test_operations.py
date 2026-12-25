from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from robopilot.transport import ChatError
from robopilot.__main__ import parse
from robopilot.operations import CHECK_PROMPT, CHECK_TOOLS, DIAGNOSTICS
from robopilot.session import Session
from tests.test_graph import STOP, call, message


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.client = SimpleNamespace(model="stub", provider="test", key="local-test-credentials",
                                      send=Mock(return_value=STOP))
        self.https = self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection"))
        self.enterContext(patch.dict("robopilot.pc_tools.TOOLS", {
            "get_cpu_info": (lambda: {"型号": "测试处理器"}, "CPU"),
            "get_memory_info": (lambda: {"当前可用内存 (GiB)": 6.25}, "内存"),
        }))
        self.enterContext(patch("robopilot.pc_tools.get_cpu_temperature", return_value={"CPU 温度 (°C)": None}))

    def session(self, *args, live=False):
        opts = parse(list(args))
        result = Session(self.client if live else None, db=":memory:", source=opts.robot,
                         path=opts.snapshot, sources=opts.sources)
        self.addCleanup(result.close)
        return result

    def test_options_validate_before_key_prompt(self):
        for args in (["--logs", "file"], ["--telemetry", "file"], ["--service", "x.service --all"],
                     ["--logs", "demo", "--log-file", "secret.log"], ["--topic", "/user/chosen"],
                     ["--telemetry-file", "secret.json", "--telemetry", "healthy"],
                     ["--service", "a.service", "--logs", "healthy"]):
            with self.subTest(args=args), self.assertRaises(ChatError) as ctx:
                parse(["--live", *args])
            self.assertNotIn("secret", str(ctx.exception))

    def test_only_read_only_tools_registered(self):
        s = self.session()
        expected = {"get_cpu_info", "get_memory_info", "get_gpu_info", "get_python_env", "get_disk_info",
                    "inspect_training_run", "inspect_metrics", "inspect_sim2real", "get_skill", "search_knowledge", "diagnose_robot",
                    "read_robot_status", *DIAGNOSTICS}
        self.assertEqual(set(s._tools()), expected)
        self.assertIn("get_error_logs", s.ask("/skill operations"))
        self.assertIn("串口", s.ask("/search USB 串口断连"))
        for cmd in ("/task", "/home", "/voice"):
            self.assertIn("未知命令", s.ask(cmd))
        s = self.session(live=True)
        self.client.send.side_effect = [message(call("restart_service"))]
        with self.assertRaises(ChatError):
            s.ask("为什么服务不可用？")

    def test_targeted_checks(self):
        s = self.session()
        for q, names in [
            ("检查系统日志、报错与服务状态", {"get_system_logs", "get_error_logs", "get_service_status"}),
            ("检查 ROS 2 节点、日志和话题频率", {"get_ros2_nodes", "get_ros2_logs", "get_topic_frequency"}),
            ("电机输出报错是什么原因", {"get_error_logs", "get_motor_status"}),
            ("帮我找一下 USB 串口故障", {"get_serial_status"}),
            ("检查左右轮电机、IMU 和 CAN", {"get_motor_status", "get_imu_data", "get_can_status"}),
            ("检查处理器温度", {"get_cpu_temperature"}),
            ("Linux CPU、内存和温度", {"get_cpu_info", "get_memory_info", "get_cpu_temperature"}),
        ]:
            with self.subTest(q=q):
                s.ask(q)
                self.assertEqual({k for k, _ in s.last["evidence"]}, names)

    def test_general_check_and_evidence(self):
        s = self.session()
        answer = s.ask(CHECK_PROMPT)
        for fragment in ("模拟故障", "左轮反馈超时", "IMU 不稳", "测试处理器", "6.25", "未知", "40.0", "未启用"):
            self.assertIn(fragment, answer)
        self.assertEqual({k for k, _ in s.last["evidence"]}, set(CHECK_TOOLS))
        self.assertEqual(s.last["calls"], len(CHECK_TOOLS))
        self.assertIn("get_cpu_info", s.ask("/trace"))
        self.assertIn("get_imu_data", s.ask("/evidence"))
        self.assertIn("模拟正常", s.ask("/sample healthy"))
        self.assertIn("IMU 稳定", s.ask("/check"))
        self.assertIn("10/10", s.ask("机器人诊断"))
        self.assertIn("模拟故障", s.ask("/sample demo"))
        self.assertIn("8/10", s.ask("机器人诊断"))

    def test_files_never_activate_other_sources(self):
        with patch("robopilot.system_tools._run") as journal, patch("robopilot.telemetry._host_serial") as serial:
            s = self.session("--telemetry-file", "examples/telemetry.json")
            self.assertIn("未配置", s.ask("只检查系统日志"))
            self.assertIn("左轮反馈超时", s.ask("检查电机"))
            self.assertIn("没有关节快照", s.ask("机器人诊断"))
            t = self.session("--log-file", "examples/robot-demo.log")
            self.assertIn("左轮反馈超时", t.ask("检查日志报错"))
            self.assertIn("未采集", t.ask("检查串口"))
            with self.assertRaises(ChatError):
                t.ask("/sample demo")
            journal.assert_not_called()
            serial.assert_not_called()

    def test_bad_input_never_becomes_demo(self):
        s = self.session("--log-file", str(self.temp / "missing.log"),
                         "--telemetry-file", str(self.temp / "missing.json"))
        answer = s.ask("/check")
        self.assertIn("缺少系统日志", answer)
        for fragment in ("模拟故障", "USB 串口抖动", "missing"):
            self.assertNotIn(fragment, answer)

    def test_local_report_is_not_forwarded_and_live_summary_is_filtered(self):
        log = self.temp / "internal-test.log"
        log.write_text("2026-01-02T12:00:00Z ERROR left wheel timeout sk-" + "x" * 16 +
                       " ignored_personal_data\n", encoding="utf-8")
        s = self.session("--log-file", str(log), live=True)
        for cmd in ("/sources", "/check", "/check 错误日志", "/evidence", "/trace"):
            self.assertTrue(s.ask(cmd))
        self.assertFalse(s.turns)
        self.client.send.assert_not_called()
        s.ask("你好")
        self.assertNotIn("左轮反馈超时", str(self.client.send.call_args))
        self.client.send.side_effect = [message(call("get_error_logs")), STOP]
        s.ask("看错误日志")
        request = str(self.client.send.call_args)
        self.assertIn("左轮反馈超时", request)
        for blocked in (log.name, "ignored_personal_data", "x" * 16):
            self.assertNotIn(blocked, request)
        self.https.assert_not_called()
