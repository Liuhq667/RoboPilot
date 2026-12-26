from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, patch

from robopilot import robot
from robopilot.robot import Robot


FIXTURES = Path(__file__).resolve().parent / "fixtures"


class SnapshotTests(unittest.TestCase):
    def test_both_scenarios_require_explicit_files(self):
        demo = Robot("file", path=FIXTURES / "robot.json")
        self.assertEqual(demo.read()["来源"], "本地快照")
        self.assertEqual(demo.read()["电机应答"], "8/10")
        self.assertEqual(demo.read()["未应答"], "左臂 3、4")
        findings = " ".join(demo.diagnose()["发现"])
        for term in ("CANable", "左臂 3、4", "8/10", "none", "revo2"):
            self.assertIn(term, findings)
        healthy = Robot("file", path=FIXTURES / "robot-healthy.json")
        self.assertEqual(healthy.read()["电机应答"], "10/10")
        self.assertEqual(healthy.diagnose()["状态"], "已检项目未见异常")

    def test_no_source_means_no_evidence_or_hardware_probes(self):
        with patch.object(robot, "_receive_ros") as ros, patch.object(robot, "_socketcan") as can:
            obj = Robot()
            self.assertIn("未采集", obj.diagnose()["错误"])
            self.assertNotIn("电机应答", obj.read())
            self.assertNotIn("未应答", obj.read())
            ros.assert_not_called()
            can.assert_not_called()

    def test_unknown_source_never_defaults_to_demo(self):
        for name in ("unavailable", "demo", "healthy"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                Robot(name)

    def test_missing_is_not_unresponsive_and_snapshot_is_cached_per_question(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.json"
            path.write_text('{"R1":true,"L2":null}', encoding="utf-8")
            one = Robot("file", path=path)
            self.assertEqual(one.read()["未应答"], "无")
            self.assertIn("左臂 1、2", one.read()["未采集"])
            self.assertIn("1/1", one.read()["电机应答"])
            path.write_text('{"R1":false}', encoding="utf-8")
            self.assertEqual(one.diagnose()["状态"], "证据不足")
            self.assertEqual(Robot("file", path=path).diagnose()["状态"], "发现异常")

    def test_malformed_data_and_paths_are_never_echoed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private.json"
            for invalid in [
                '{"L1":1}', '{"L8":null}', '{"L2":"false"}', '{"L2":true,"L2":false}',
                '{"expected_hand":"private"}', '{"private":1}', '[]', '{', ' ' * 9000 + '{}',
            ]:
                with self.subTest(invalid=invalid[:32]):
                    path.write_text(invalid, encoding="utf-8")
                    result = Robot("file", path=path).diagnose()
                    self.assertIn("错误", result)
                    self.assertNotIn("private", str(result))
            self.assertIn("错误", Robot("file").read())


def message(*items):
    return NS(status=list(items))


def status(level, name="private", **values):
    return NS(level=level, name=name, hardware_id="private", message="private",
              values=[NS(key=k, value=v) for k, v in values.items()])


class TransportTests(unittest.TestCase):
    def test_standard_ros_status_redacts_free_text_and_hardware_ids(self):
        raw = message(status(b'\x02', secret="private"), status(3))
        with patch.object(robot, "_receive_ros", return_value=raw):
            obj = Robot("ros2")
            self.assertEqual(obj.read()["ROS 2 分级"]["ERROR"], 1)
            self.assertEqual(obj.read()["ROS 2 分级"]["STALE"], 1)
            self.assertNotIn("private", str(obj.read()))
            self.assertEqual(obj.diagnose()["状态"], "发现异常")

    def test_ros_mapping_rejects_stale_or_malformed_specific_readings(self):
        for level, value, expected in [(2, "false", "发现异常"), (3, "false", "证据不足")]:
            raw = message(status(level, "robopilot/snapshot", L3=value))
            with patch.object(robot, "_receive_ros", return_value=raw):
                obj = Robot("ros2")
                self.assertEqual(obj.diagnose()["状态"], expected)
                self.assertEqual("左臂 3" in str(obj.diagnose()), level == 2)
        raw = message(status(0, "robopilot/snapshot", L3="private"))
        with patch.object(robot, "_receive_ros", return_value=raw):
            result = Robot("ros2").read()
            self.assertIn("错误", result)
            self.assertNotIn("private", str(result))

    def test_ros_failure_never_falls_back_to_simulation(self):
        for exc in (ImportError, TimeoutError, RuntimeError("private")):
            with patch.object(robot, "_receive_ros", side_effect=exc):
                result = Robot("ros2").diagnose()
                self.assertIn("错误", result)
                self.assertNotIn("private", str(result))
                self.assertNotIn("模拟", str(result))

    def test_quiet_or_expired_ros_messages_cannot_clear_the_whole_robot(self):
        for level in (0, 3):
            with patch.object(robot, "_receive_ros", return_value=message(status(level))):
                obj = Robot("ros2")
                self.assertEqual(obj.diagnose()["状态"], "证据不足")
                self.assertIn("ROS 2", str(obj.diagnose()["发现"]))

    def test_ros_subscribes_only_to_diagnostics_and_releases_resources(self):
        modules = {name: MagicMock() for name in ("diagnostic_msgs.msg", "rclpy.context",
                   "rclpy.node", "rclpy.executors", "rclpy.qos")}
        node = modules["rclpy.node"].Node.return_value
        executor = modules["rclpy.executors"].SingleThreadedExecutor.return_value

        def receive_once(timeout_sec):
            self.assertLessEqual(timeout_sec, 3.0)
            callback = node.create_subscription.call_args.args[2]
            callback(message(status(0)))
        executor.spin_once.side_effect = receive_once
        with patch.dict(sys.modules, modules):
            self.assertIn("ROS 2 分级", Robot("ros2").read())
        self.assertEqual(node.create_subscription.call_args.args[1], "/diagnostics")
        node.create_publisher.assert_not_called()
        node.destroy_node.assert_called_once()
        executor.shutdown.assert_called_once()
        modules["rclpy.context"].Context.return_value.try_shutdown.assert_called_once()

    def test_socketcan_read_only_and_timeout(self):
        fake = MagicMock()
        channel = fake.socket.return_value.__enter__.return_value
        channel.recv.side_effect = [b"private".ljust(16), TimeoutError, OSError("private")]
        with patch.object(robot, "socket", fake):
            self.assertEqual(Robot("socketcan").read()["经典 CAN 帧"], "已监听到")
            self.assertEqual(Robot("socketcan").diagnose()["状态"], "证据不足")
            result = Robot("socketcan").read()
            self.assertIn("错误", result)
            self.assertNotIn("private", str(result))
        channel.bind.assert_called_with(("can0",))
        channel.settimeout.assert_called_with(1.0)
        channel.send.assert_not_called()
        channel.sendto.assert_not_called()


if __name__ == "__main__":
    unittest.main()
