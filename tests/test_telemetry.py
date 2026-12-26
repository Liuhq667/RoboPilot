import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, patch

from robopilot import ros_read, telemetry
from robopilot.telemetry import Telemetry


METHODS = ("get_ros2_nodes", "get_ros2_logs", "get_topic_frequency", "get_can_status",
           "get_motor_status", "get_imu_data", "get_serial_status")
FIXTURES = Path(__file__).resolve().parent / "fixtures"


class TelemetryTests(unittest.TestCase):
    def test_only_explicit_snapshot_files_report_device_data(self):
        with patch.object(ros_read, "sample") as ros, patch.object(telemetry, "Robot") as can:
            fault = Telemetry("file", path=FIXTURES / "telemetry.json")
            healthy = Telemetry("file", path=FIXTURES / "telemetry-healthy.json")
            for obj in (fault, healthy):
                for method in METHODS:
                    data = getattr(obj, method)()
                    self.assertIn("来源", data)
                    self.assertNotIn("错误", data)
                    self.assertLess(len(json.dumps(data, ensure_ascii=False, allow_nan=False)), 3000)
                self.assertEqual(obj.get_can_status()["状态"], "未启用")
            ros.assert_not_called()
            can.assert_not_called()
        self.assertIn("左轮反馈超时", fault.get_motor_status()["状态"])
        self.assertEqual(fault.get_imu_data()["状态"], "IMU 不稳")
        self.assertEqual(fault.get_serial_status()["状态"], "USB 串口抖动")
        self.assertEqual(healthy.get_topic_frequency()["频率 (Hz)"], 100)
        self.assertEqual(fault.get_topic_frequency()["频率 (Hz)"], 40)
        self.assertEqual(fault.get_motor_status()["来源"], "本地遥测快照")
        self.assertEqual(healthy.get_motor_status()["来源"], "本地遥测快照")
        self.assertIn("serial_bridge", obj.get_ros2_nodes()["白名单节点"])

    def test_default_motor_check_does_not_probe_other_hardware(self):
        with patch.object(ros_read, "sample") as ros, patch("robopilot.robot._socketcan") as can, \
                patch.object(telemetry, "_host_serial") as serial, patch("importlib.util.find_spec") as lookup:
            obj = Telemetry()
            motors = obj.get_motor_status()
            self.assertEqual(motors["状态"], "未采集")
            self.assertIn("电机", motors["说明"])
            self.assertNotIn("超时", str(motors))
            self.assertIn("IMU", obj.get_imu_data()["说明"])
            lookup.assert_not_called()
            for method in (obj.get_ros2_logs, obj.get_ros2_nodes, obj.get_topic_frequency):
                self.assertEqual(method()["状态"], "未采集")
                self.assertIn("ROS 2", method()["说明"])
            ros.assert_not_called()
            can.assert_not_called()
            serial.assert_not_called()

    def test_host_only_enumerates_candidates_when_asked(self):
        with patch.object(telemetry.sys, "platform", "linux"), patch.object(telemetry.os, "listdir") as ls:
            ls.return_value = ["ttyACM0", "ttyUSB12", "ttyS1", "private"]
            obj = Telemetry("host")
            self.assertEqual(obj.get_imu_data()["状态"], "未采集")
            ls.assert_not_called()
            self.assertEqual(obj.get_serial_status()["数量"], 2)
            self.assertNotIn("private", str(obj.get_serial_status()))
            ls.assert_called_once_with("/dev")
            ls.return_value = []
            self.assertIn("未发现", Telemetry("host").get_serial_status()["状态"])
            ls.side_effect = PermissionError("private")
            self.assertIn("错误", Telemetry("host").get_serial_status())

    def test_host_windows_does_not_read_registry_values(self):
        winreg = MagicMock()
        winreg.QueryInfoKey.return_value = (0, 3, 0)
        with patch.object(telemetry.sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": winreg}):
            self.assertEqual(Telemetry("host").get_serial_status()["数量"], 3)
            winreg.QueryValueEx.assert_not_called()
            winreg.EnumValue.assert_not_called()

    def test_can_is_separate_from_ros_and_opt_in(self):
        with patch.object(ros_read, "sample") as sample, patch("robopilot.robot._socketcan", return_value="已监听到") as recv:
            obj = Telemetry("ros2", can_enabled=True)
            recv.assert_not_called()
            self.assertIn("已监听到", str(obj.get_can_status()))
            self.assertEqual(obj.get_can_status()["来源"], "SocketCAN can0")
            recv.assert_called_once()
            sample.assert_not_called()
            recv.side_effect = OSError("private")
            self.assertIn("错误", Telemetry(can_enabled=True).get_can_status())

    def test_invalid_source_topic_and_can_flag_are_refused(self):
        for options in ({"source": "other"}, {"source": "demo"}, {"source": "healthy"},
                        {"topic": "/private"}, {"can_enabled": "false"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                Telemetry(**options)
        with self.assertRaises(ValueError):
            ros_read.sample("/private")

    def test_jsonl_last_record_and_one_sample_per_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "telemetry.jsonl"
            file.write_text('{"driver":{"left":"ok"}}\n{"driver":{"left":"timeout"}}\n', encoding="utf-8")
            obj = Telemetry("file", path=file)
            self.assertEqual(obj.get_imu_data()["状态"], "未采集")
            file.write_text('{"driver":', encoding="utf-8")
            self.assertIn("左轮反馈超时", obj.get_motor_status()["状态"])
            self.assertIn("错误", Telemetry("file", path=file).get_motor_status())

    def test_no_secret_or_path_echo_from_malformed_data(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "private.json"
            for text in ('{"raw":"private"}', '{"driver":{"left":"private"}}', '{"driver":{"baud":true}}',
                         '{"nodes":["private"]}', '{"topics":{"/private":[10,10]}}',
                         '{"topics":{"/imu/data":[-1,0]}}', '{"driver":{"max_gap_ms":NaN}}',
                         '{"logs":{"INFO":"private"}}', '{"logs":{},"logs":{}}',
                         '{"imu":{"gyro_count":5,"gyro_rms_rad_s":1e999}}', ' '*262145):
                with self.subTest(text=text[:64]):
                    file.write_text(text, encoding="utf-8")
                    result = Telemetry("file", path=file).get_serial_status()
                    self.assertIn("错误", result)
                    self.assertNotIn("private", str(result))


def driver(level=0, **fields):
    status = NS(name="robot/telemetry", level=level,
                values=[NS(key=k, value=v) for k, v in fields.items()])
    return NS(status=[status])


class RosTests(unittest.TestCase):
    def test_dependency_probe_never_opens_a_ros_node(self):
        names = {"rclpy", "rcl_interfaces", "sensor_msgs", "diagnostic_msgs"}
        with patch.object(ros_read, "sample") as sample, patch("importlib.util.find_spec") as lookup:
            lookup.side_effect = lambda name: object() if name in names else None
            self.assertTrue(ros_read.available())
            names.remove("diagnostic_msgs")
            self.assertFalse(ros_read.available())
            lookup.side_effect = ValueError("invalid module metadata")
            self.assertFalse(ros_read.available())
            sample.assert_not_called()

    def test_real_adapter_boundary_uses_aggregates(self):
        obj = ros_read.Window("/imu/data")
        obj.receive("/rosout", NS(level=40, msg="private USB serial timeout", file="/private"))
        obj.receive("/joint_states", NS(name=["private", "right_wheel_joint"], velocity=[42, -1.5]))
        obj.receive("/diagnostics", driver(b"\x02", left="timeout", serial="jitter", baud="115200"))
        vector = NS(x=3, y=4, z=0)
        imu = NS(angular_velocity_covariance=[0], angular_velocity=vector,
                 linear_acceleration_covariance=[-1])
        with patch.object(ros_read, "monotonic", side_effect=[1.0, 1.01, 1.02]):
            for _ in range(3):
                obj.receive("/imu/data", imu)
        snapshot = obj.snapshot(["private", "serial_bridge", ros_read.READER])
        self.assertNotIn("private", str(snapshot))
        with patch.object(ros_read, "sample", return_value=snapshot) as sample:
            tele = Telemetry("ros2")
            nodes = tele.get_ros2_nodes()
            self.assertEqual(nodes["其余节点数"], 1)
            nodes["白名单节点"].clear()
            self.assertEqual(tele.get_ros2_nodes()["白名单节点"], ["serial_bridge"])
            self.assertEqual(tele.get_ros2_logs()["等级计数"]["ERROR"], 1)
            self.assertEqual(tele.get_topic_frequency()["频率 (Hz)"], 100)
            self.assertEqual(tele.get_serial_status()["波特率 (Bd)"], 115200)
            self.assertEqual(tele.get_motor_status()["右轮末次角速度 (rad/s)"], -1.5)
            self.assertEqual(tele.get_imu_data()["角速度模长 RMS (rad/s)"], 5)
            self.assertNotIn("加速度样本数", tele.get_imu_data())
            self.assertIn("未知", tele.get_imu_data()["状态"])
            sample.assert_called_once_with("/imu/data")

    def test_unrelated_robot_status_does_not_imply_a_broken_motor(self):
        obj = ros_read.Window("/joint_states")
        unrelated = driver(left="timeout", serial="offline")
        unrelated.status[0].name = "another_robot/telemetry"
        obj.receive("/diagnostics", unrelated)
        with patch.object(ros_read, "sample", return_value=obj.snapshot(["esp32_bridge"])):
            tele = Telemetry("ros2")
            self.assertEqual(tele.get_motor_status()["状态"], "未采集")
            self.assertEqual(tele.get_serial_status()["状态"], "未采集")
            self.assertEqual(tele.get_ros2_nodes()["白名单节点"], ["esp32_bridge"])

    def test_stale_driver_and_insufficient_frequency_never_imply_failure(self):
        obj = ros_read.Window("/joint_states")
        obj.receive("/diagnostics", driver(left="timeout"))
        obj.receive("/diagnostics", driver(b"\x03", left="timeout"))
        obj.receive("/joint_states", NS(name=[], velocity=[]))
        with patch.object(ros_read, "sample", return_value=obj.snapshot([])):
            tele = Telemetry("ros2", topic="/joint_states")
            self.assertEqual(tele.get_motor_status()["状态"], "未采集")
            self.assertIn("未知", tele.get_topic_frequency()["状态"])

    def test_no_sample_error_fallback(self):
        for failure in (ImportError("private"), TimeoutError("private"), RuntimeError("private")):
            with patch.object(ros_read, "sample", side_effect=failure) as sample:
                tele = Telemetry("ros2")
                self.assertIn("错误", tele.get_imu_data())
                self.assertNotIn("private", str(tele.get_ros2_nodes()))
                self.assertNotIn("模拟", str(tele.get_ros2_nodes()))
                sample.assert_called_once()

    def test_transport_timeout_and_cleanup(self):
        modules = {name: MagicMock() for name in ("diagnostic_msgs.msg", "rcl_interfaces.msg",
                   "rclpy.context", "rclpy.node", "rclpy.executors", "rclpy.qos",
                   "sensor_msgs.msg", "geometry_msgs.msg")}
        node = modules["rclpy.node"].Node.return_value
        node.get_node_names.return_value = [ros_read.READER]
        executor = modules["rclpy.executors"].SingleThreadedExecutor.return_value
        with patch.dict(sys.modules, modules), patch.object(ros_read, "monotonic", side_effect=[0, 0, 3]):
            obj = Telemetry("ros2", topic="/cmd_vel")
            self.assertEqual(obj.get_topic_frequency()["状态"], "无消息")
            self.assertEqual(obj.get_ros2_nodes()["节点数"], 0)
        self.assertEqual({c.args[1] for c in node.create_subscription.call_args_list},
                         set(telemetry.TOPICS) - {"/odom"})
        executor.spin_once.assert_called_once_with(timeout_sec=3.0)
        executor.shutdown.assert_called_once()
        node.create_publisher.assert_not_called()
        node.destroy_node.assert_called_once()
        modules["rclpy.context"].Context.return_value.try_shutdown.assert_called_once()
