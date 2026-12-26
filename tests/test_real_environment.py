import unittest
from unittest.mock import Mock, patch

from robopilot.__main__ import parse
from robopilot.operations import Sources
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.transport import ChatError


class RealEnvironmentTests(unittest.TestCase):
    def session(self, online=False, **kwargs):
        client = Client("deepseek", "deepseek-flash", "test", "placeholder-key") if online else None
        if client:
            client.send = Mock(return_value={"role": "assistant", "content": "已收到"})
        session = Session(client, db=":memory:", **kwargs)
        self.addCleanup(session.close)
        return session

    def test_no_normal_launcher_or_command_selects_examples(self):
        for args in ([], ["--live", "--provider", "menu"], ["--plain"]):
            opts = parse(args)
            self.assertEqual((opts.robot, opts.sources.logs, opts.sources.telemetry), ("off", "host", "host"))
            self.assertIsNone(opts.sources.service)
        for flag in ("--logs", "--telemetry", "--robot"):
            for sample in ("demo", "healthy"):
                with self.assertRaises(ChatError):
                    parse([flag, sample])
        with self.assertRaises(ChatError):
            parse(["--log-file", "tests/fixtures/robot-demo.log"])
        s = self.session()
        s.ask("/sample demo")
        self.assertNotRegex(s.ask("/sources"), "模拟|合成|robot.service")
        self.assertNotIn("/sample", s.ask("/help"))

    def test_no_device_no_network_no_fake_measurement(self):
        s = self.session(online=True)
        with patch("robopilot.ros_read.sample") as ros, patch("robopilot.telemetry.Telemetry._collect") as collect:
            for q in ("检查我的电机", "检查 ROS 日志", "检查ros2节点", "查下 IMU", "检查 CAN 总线",
                      "机器人诊断", "检查训练摘要", "PPO 训练曲线", "Sim2Real 检查", "机器人突然失去平衡"):
                with self.subTest(q=q):
                    answer = s.ask(q)
                    self.assertIn("检测不到", answer)
                    self.assertNotRegex(answer, "模拟故障|ENODEV|左轮反馈超时|8/10")
                    self.assertEqual(s.last["evidence"], {})
                    self.assertFalse(s.last["online"])
            ros.assert_not_called()
            collect.assert_not_called()
            s.client.send.assert_not_called()

    def test_plain_pc_request_does_not_probe_or_offer_robot_or_logs(self):
        s = self.session(online=True)
        with patch("robopilot.ros_read.available", side_effect=AssertionError):
            s.ask("帮我看看我的电脑配置能不能训练 YOLO")
            offered = {tool["function"]["name"] for tool in s.client.send.call_args.args[0]["tools"]}
            self.assertTrue({"get_gpu_info", "get_memory_info"} <= offered)
            self.assertFalse(offered & {"get_motor_status", "get_imu_data", "get_can_status",
                                        "get_ros2_nodes", "get_ros2_logs", "get_topic_frequency",
                                        "get_serial_status", "get_system_logs", "get_error_logs",
                                        "diagnose_robot", "inspect_training_run", "inspect_metrics"})

    def test_configured_devices_not_offered_for_unrelated_checks(self):
        s = self.session(online=True, sources=Sources(telemetry="ros2"))
        with patch("robopilot.ros_read.available", return_value=True):
            s.ask("检查一下Windows系统日志")
            offered = {tool["function"]["name"] for tool in s.client.send.call_args.args[0]["tools"]}
            self.assertIn("get_system_logs", offered)
            self.assertFalse(offered & {"get_motor_status", "get_imu_data", "get_ros2_logs", "get_ros2_nodes"})
            s.ask("检查 ROS 日志")
            offered = {tool["function"]["name"] for tool in s.client.send.call_args.args[0]["tools"]}
            self.assertIn("get_ros2_logs", offered)
            self.assertNotIn("get_system_logs", offered)
        with patch("robopilot.ros_read.available", return_value=False):
            self.assertIn("检测不到", s.ask("检查 ROS 日志"))
            self.assertEqual(s.client.send.call_count, 2)

    def test_conceptual_motor_question_still_gets_an_answer(self):
        s = self.session(online=True)
        s.ask("什么是电机编码器？")
        s.client.send.assert_called_once()

    def test_partial_request_keeps_cpu_and_reports_missing_device(self):
        s = self.session()
        with patch.dict("robopilot.pc_tools.TOOLS", {"get_cpu_info": (lambda: {"型号": "本机测试CPU"}, "CPU")}):
            text = s.ask("/check 检查 CPU 和电机")
        self.assertIn("本机测试CPU", text)
        self.assertIn("检测不到", text)
        self.assertEqual([k[0] for k in s.last["evidence"]], ["get_cpu_info"])

    def test_health_check_plan_stays_on_host(self):
        s = self.session()
        plan = s.ask("/plan 运维体检")
        self.assertIn("get_error_logs", plan)
        self.assertIn("get_memory_info", plan)
        self.assertNotRegex(plan, "串口|电机|CAN|ROS|IMU|robot.service")

    def test_pc_plan_and_evidence_checks_match_the_offline_route(self):
        s = self.session(online=True)
        question = "帮我检查一下这台电脑的配置"
        preview = s.ask("/plan " + question)
        for name in ("get_cpu_info", "get_gpu_info", "get_disk_info", "get_memory_info", "get_python_env"):
            self.assertIn(name, preview)
        self.assertNotRegex(preview, "get_error_logs|机器人|关节|ROS")
        self.assertIn("未取得", s.ask(question))

    def test_host_failure_is_not_a_robot_failure(self):
        s = self.session()
        for question in ("排查一下电脑故障", "Windows 为什么总是蓝屏", "系统频繁死机"):
            with self.subTest(question=question):
                plan = s.ask("/plan " + question)
                self.assertIn("get_error_logs", plan)
                self.assertNotRegex(plan, "机器人|关节|电机|ROS")
        self.assertNotIn("关节", s.ask("/plan 请检查故障"))

    def test_actual_pc_readings_include_source_and_time(self):
        s = self.session()
        with patch.dict("robopilot.pc_tools.TOOLS", {"get_disk_info": (lambda: {"容量": 20}, "磁盘")}):
            reply = s.ask("检查磁盘")
        reading = s.last["evidence"][("get_disk_info", "{}")]
        self.assertIn("主机", reading["来源"])
        self.assertRegex(reading["采集时间"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
        self.assertIn(reading["采集时间"], reply)

    def test_unsupported_temperature_does_not_count_as_measured(self):
        s = self.session()
        with patch("robopilot.pc_tools.get_cpu_temperature", return_value={"CPU 温度 (°C)": None}):
            reply = s.ask("查看 CPU 温度")
        self.assertIn("检测不到", reply)
        self.assertIn("证据不足", s.ask("/plan"))

    def test_unsubstantiated_online_diagnosis_is_not_shown(self):
        s = self.session(online=True)
        s.client.send.return_value = {"role": "assistant", "content": "系统日志发现左轮异常"}
        answer = s.ask("检查系统日志")
        self.assertIn("未取得", answer)
        self.assertNotIn("左轮异常", answer)
        self.assertFalse(s.last["evidence"])

    def test_permission_failure_cannot_be_reported_as_healthy(self):
        from tests.test_graph import message, call
        s = self.session(online=True)
        s.client.send.side_effect = [message(call("get_system_logs")),
                                     {"role": "assistant", "content": "一切正常"}]
        with patch("robopilot.system_tools.SystemTools.get_system_logs",
                   return_value={"来源": "Windows 系统事件", "错误": "没有读取权限"}):
            answer = s.ask("检查系统日志")
        self.assertNotIn("一切正常", answer)
        self.assertIn("没有读取权限", answer)

    def test_bare_ros_never_routes_to_windows_logs(self):
        s = self.session()
        with patch("robopilot.system_tools.SystemTools.get_system_logs") as host:
            self.assertIn("检测不到", s.ask("检查ROS系统日志"))
            host.assert_not_called()
