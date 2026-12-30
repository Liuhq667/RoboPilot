from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from robopilot.transport import ChatError
from robopilot.__main__ import parse
from robopilot.operations import CHECK_PROMPT, CHECK_TOOLS, DIAGNOSTICS
from robopilot.session import Session
from tests.support import FIXTURES, fixture_session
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
        self.windows = self.enterContext(patch("robopilot.system_tools._windows_events", side_effect=AssertionError))
        self.journal = self.enterContext(patch("robopilot.linux_journal._run", side_effect=AssertionError))

    def session(self, *args, live=False):
        opts = parse(list(args))
        result = Session(self.client if live else None, db=":memory:", source=opts.robot,
                         path=opts.snapshot, sources=opts.sources)
        self.addCleanup(result.close)
        return result

    def fixture(self, healthy=False):
        result = fixture_session(healthy=healthy)
        self.addCleanup(result.close)
        return result

    def test_all_file_flags_reject_the_test_directory(self):
        for flag, name in (("--log-file", "robot-demo.log"), ("--telemetry-file", "telemetry.json"),
                           ("--training", "training.json"), ("--metrics", "ppo.csv"),
                           ("--sim2real", "sim2real.json"), ("--mcp", "mcp.json")):
            with self.subTest(flag=flag), self.assertRaises(ChatError):
                parse([flag, str(FIXTURES / name)])
        with self.assertRaises(ChatError):
            parse(["--robot", "file", "--snapshot", str(FIXTURES / "robot.json")])

    def test_missing_motor_does_not_reuse_previous_evidence(self):
        s = self.session(live=True)
        s.ask("/check 检查 CPU 信息")
        self.assertIn("测试处理器", s.ask("/evidence"))
        with patch("robopilot.telemetry._host_serial", side_effect=AssertionError) as serial:
            self.assertIn("检测不到", s.ask("检查电机"))
            self.assertEqual((s.last["rounds"], s.last["calls"]), (0, 0))
            self.assertEqual(s.last["evidence"], {})
            self.assertNotIn("测试处理器", s.ask("/evidence"))
            self.client.send.assert_not_called()
            serial.assert_not_called()

    def test_model_cannot_invoke_unrequested_ros_or_robot_tools(self):
        s = fixture_session(self.client)
        self.addCleanup(s.close)
        with patch("robopilot.telemetry.Telemetry._collect", side_effect=AssertionError) as read:
            self.client.send.side_effect = [message(call("get_ros2_logs"))]
            with self.assertRaises(ChatError):
                s.ask("检查电脑的 CPU 信息")
            request = self.client.send.call_args.args[0]
            names = {tool["function"]["name"] for tool in request["tools"]}
            self.assertIn("get_cpu_info", names)
            self.assertFalse(names.intersection({"get_ros2_logs", "get_ros2_nodes", "get_topic_frequency",
                                                "get_imu_data", "get_motor_status", "get_error_logs"}))
            read.assert_not_called()

    def test_host_check_never_probes_devices_or_ros_even_if_dependencies_exist(self):
        with patch("robopilot.ros_read.available", return_value=True), \
                patch("robopilot.ros_read.sample", side_effect=AssertionError) as ros, \
                patch("robopilot.telemetry._host_serial", side_effect=AssertionError) as serial, \
                patch("robopilot.system_tools.SystemTools.get_error_logs",
                      return_value={"来源": "当前主机", "记录数": 2, "错误数": 1}) as logs:
            s = self.session()
            result = s.ask("/check")
            self.assertIn("测试处理器", result)
            self.assertEqual({n for n, _ in s.last["evidence"]},
                             {"get_cpu_info", "get_memory_info", "get_cpu_temperature", "get_error_logs"})
            logs.assert_called_once_with()
            ros.assert_not_called()
            serial.assert_not_called()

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
        host = {"get_system_info", "get_cpu_info", "get_memory_info", "get_gpu_info", "get_python_env", "get_disk_info",
                "get_skill", "search_knowledge", "get_cpu_temperature", "get_serial_status",
                "get_error_logs", "get_system_logs"}
        extra = {"get_oom_logs", "get_kernel_logs", "get_boot_logs"}
        self.assertEqual(set(s._tools()), host | (extra if sys.platform == "linux" else set()))
        configured = {"inspect_training_run", "inspect_metrics", "inspect_sim2real", "diagnose_robot",
                      "read_robot_status", *DIAGNOSTICS} - {"get_can_status"} - extra
        self.assertEqual(set(self.fixture()._tools()), host | configured)
        self.assertIn("get_error_logs", s.ask("/skill operations"))
        self.assertIn("串口", s.ask("/search USB 串口断连"))
        for cmd in ("/task", "/home", "/voice"):
            self.assertIn("未知命令", s.ask(cmd))
        s = self.session(live=True)
        self.client.send.side_effect = [message(call("restart_service"))]
        with self.assertRaises(ChatError):
            s.ask("请检查系统日志")

    def test_targeted_checks(self):
        s = self.fixture()
        for q, names in [
            ("检查系统日志、报错与服务状态", {"get_system_logs", "get_error_logs", "get_service_status"}),
            ("检查 ROS 2 节点、日志和话题频率", {"get_ros2_nodes", "get_ros2_logs", "get_topic_frequency"}),
            ("检查 ROS 日志", {"get_ros2_logs"}),
            ("电机输出报错是什么原因", {"get_motor_status"}),
            ("检查电机反馈和系统错误日志", {"get_motor_status", "get_system_logs", "get_error_logs"}),
            ("帮我找一下 USB 串口故障", {"get_serial_status"}),
            ("检查左右轮电机、IMU", {"get_motor_status", "get_imu_data"}),
            ("检查处理器温度", {"get_cpu_temperature"}),
            ("Linux CPU、内存和温度", {"get_cpu_info", "get_memory_info", "get_cpu_temperature"}),
        ]:
            with self.subTest(q=q):
                s.ask(q)
                self.assertEqual({k for k, _ in s.last["evidence"]}, names)

    def test_general_check_and_evidence(self):
        s = self.fixture()
        answer = s.ask(CHECK_PROMPT)
        for fragment in ("本地日志文件", "左轮反馈超时", "测试处理器", "6.25", "未知"):
            self.assertIn(fragment, answer)
        self.assertNotRegex(answer, "话题到达频率|ROS 2 节点|IMU 不稳")
        self.assertEqual(set(CHECK_TOOLS), {"get_cpu_info", "get_memory_info", "get_cpu_temperature", "get_error_logs"})
        self.assertEqual({k for k, _ in s.last["evidence"]}, set(CHECK_TOOLS))
        self.assertEqual(s.last["calls"], len(CHECK_TOOLS))
        self.assertIn("get_cpu_info", s.ask("/trace"))
        self.assertNotIn("get_imu_data", s.ask("/evidence"))
        normal = self.fixture(healthy=True)
        self.assertIn("IMU 稳定", normal.ask("/check 检查 IMU"))
        self.assertIn("10/10", normal.ask("机器人诊断"))
        self.assertIn("8/10", s.ask("机器人诊断"))

    def test_files_never_activate_other_sources(self):
        telemetry = self.temp / "driver.json"
        log = self.temp / "events.log"
        telemetry.write_bytes((FIXTURES / "telemetry.json").read_bytes())
        log.write_bytes((FIXTURES / "robot-demo.log").read_bytes())
        with patch("robopilot.telemetry._host_serial") as serial:
            s = self.session("--telemetry-file", str(telemetry))
            self.assertIn("检测不到", s.ask("只检查系统日志"))
            self.assertIn("左轮反馈超时", s.ask("检查电机"))
            self.assertIn("检测不到", s.ask("机器人诊断"))
            t = self.session("--log-file", str(log))
            self.assertIn("左轮反馈超时", t.ask("检查日志报错"))
            self.assertIn("检测不到", t.ask("检查串口"))
            original = t.ask("/sources")
            t.ask("/sample demo")
            self.assertEqual(t.ask("/sources"), original)
            self.journal.assert_not_called()
            self.windows.assert_not_called()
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
