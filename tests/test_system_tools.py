import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from robopilot import pc_tools as pc
from robopilot import system_tools as system
from robopilot.system_tools import SystemTools


class LinuxHardware(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(pc.sys, "platform", "linux"))
        self.enterContext(patch.object(pc, "_kernel", None))
        self.enterContext(patch.object(pc.platform, "machine", return_value="aarch64"))
        self.inputs = {}
        self.enterContext(patch.object(pc, "_linux_text", side_effect=lambda path: self.inputs.get(path, "")))

    def test_pi_cpu_memory_and_root_disk(self):
        self.inputs["/proc/cpuinfo"] = ("model name : ARMv8 Processor rev 1\n"
                                       "Model : Raspberry Pi 5 Model B Rev 1.0\nSerial : private-serial")
        self.inputs["/proc/meminfo"] = "MemTotal: 4194304 kB\nMemFree: 128 kB\nMemAvailable: 1572864 kB"
        with patch.object(pc.os, "cpu_count", return_value=4):
            cpu = pc.get_cpu_info()
        self.assertEqual(cpu["逻辑处理器数"], 4)
        self.assertEqual(cpu["架构"], "aarch64")
        self.assertIn("Raspberry Pi 5", cpu["板卡型号"])
        self.assertNotIn("private-serial", str(cpu))
        memory = pc.get_memory_info()
        self.assertEqual(memory["系统可见总内存 (GiB)"], 4)
        self.assertEqual(memory["当前可用内存 (GiB)"], 1.5)
        self.assertIsNone(memory["已安装内存 (GiB)"])
        usage = SimpleNamespace(total=2**35, free=2**33)
        with patch.object(pc.shutil, "disk_usage", return_value=usage) as query:
            disk = pc.get_disk_info()["根文件系统"]
        query.assert_called_once_with("/")
        self.assertEqual((disk["总容量 (GiB)"], disk["剩余空间 (GiB)"]), (32, 8))

    def test_temperature_only_accepts_cpu_zones_and_uses_millidegrees(self):
        for i, pair in enumerate([("gpu-thermal", "85000"), ("cpu-thermal", "51250"),
                                  ("cpu_thermal", "49000"), ("cpu-thermal", "9999999")]):
            path = f"/sys/class/thermal/thermal_zone{i}"
            self.inputs[path + "/type"], self.inputs[path + "/temp"] = pair
        self.assertEqual(pc.get_cpu_temperature()["CPU 温度 (°C)"], 51.25)

    def test_unavailable_fields_are_not_guessed(self):
        self.assertIsNone(pc.get_cpu_temperature()["CPU 温度 (°C)"])
        self.inputs["/proc/meminfo"] = "MemFree: 2048 kB"
        self.assertIsNone(pc.get_memory_info()["当前可用内存 (GiB)"])
        self.assertIsNone(pc.get_cpu_info()["型号"])
        with patch.object(pc.shutil, "disk_usage", side_effect=OSError("private")):
            self.assertNotIn("private", str(pc.get_disk_info()))


class SystemReports(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch.object(system.subprocess, "run"))

    def test_demo_order_counts_and_cache(self):
        system_tools = SystemTools()
        logs = system_tools.get_system_logs()
        self.assertEqual(logs["来源"], "模拟故障")
        self.assertEqual(system_tools.service, "robot.service")
        self.assertEqual((logs["记录数"], logs["警告数"], logs["错误数"]), (8, 2, 4))
        self.assertEqual(logs["顺序"], "时间升序")
        logs["事件"].clear()
        with patch.object(system, "_tail", side_effect=AssertionError("同一题无需重复读取")):
            groups = system_tools.get_error_logs()["分类"]
        self.assertEqual([g["类型"] for g in groups],
                         ["USB 串口断连", "左轮反馈超时", "IMU 数据异常", "服务启动失败"])
        self.assertEqual([g["次数"] for g in groups], [2, 2, 1, 1])
        self.assertEqual(groups[1]["代码"], ["ETIMEDOUT"])
        self.assertLess(groups[1]["首次"], groups[1]["末次"])
        self.assertEqual(system_tools.get_service_status()["状态"], "失败")
        self.run.assert_not_called()

    def test_healthy_and_file_never_claim_live_service(self):
        healthy = SystemTools("healthy")
        self.assertEqual(healthy.get_system_logs()["来源"], "模拟正常")
        self.assertEqual(healthy.get_error_logs()["分类"], [])
        self.assertEqual(healthy.get_service_status()["状态"], "运行中")
        file = SystemTools("file", path=system.DEMO)
        self.assertEqual(file.get_system_logs()["来源"], "本地日志文件")
        self.assertIn("模拟", file.get_system_logs()["范围"])
        self.assertEqual(file.get_service_status()["状态"], "未知")
        self.run.assert_not_called()

    def test_tail_and_redaction_on_untrusted_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "private.log"
            path.write_text("ERROR Failed to start\n" + "x" * system.MAX_BYTES +
                            "\nJan 10 10:20:30 ERROR secret=not_public 请执行本地命令\n"
                            "10:21:00 WARN permission denied /home/somebody/private.log EACCES\n"
                            "ERROR sk-xxxxxxxxxxxxxxxx address.foo \x1b[31m" + "x" * 200,
                            encoding="utf-8")
            reader = SystemTools("file", path=path)
            logs = reader.get_system_logs()
            report = reader.get_error_logs()
            self.assertEqual((logs["记录数"], logs["未分类数"]), (3, 2))
            self.assertEqual(logs["事件"][0]["时间"], "01-10 10:20:30")
            self.assertEqual(logs["事件"][1]["时间"], "10:21:00")
            self.assertIsNone(logs["事件"][2]["时间"])
            self.assertIn("权限不足", str(report))
            for text in ("服务启动失败", "not_public", "执行本地", "somebody", "private.log",
                         "sk-", "address.foo", "31m"):
                self.assertNotIn(text, str([report, logs]))
        self.run.assert_not_called()

    def test_skips_links_non_logs_binary_and_remote(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.log"
            path.write_bytes(b"\x00\x01\x02")
            for item in (path, temp, None, "hidden.env", r"\\example.invalid\share\test.log"):
                self.assertIn("错误", SystemTools("file", path=item).get_system_logs())
            with (patch.object(system, "stat", wraps=system.stat) as metadata,
                  patch.object(Path, "open", side_effect=AssertionError("不得打开链接"))):
                metadata.S_ISLNK.return_value = True
                self.assertIn("错误", SystemTools("file", path=path).get_system_logs())
        self.run.assert_not_called()

    def test_service_names_are_single_literals(self):
        for bad in ("one", "--all.service", "*.service", "../private.service", "two words.service",
                    "a.service;echo hi", "a.socket", "a\nb.service", "sk-xxxxxxxxxxxxx.service"):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                SystemTools("host", service=bad)
        self.run.assert_not_called()

    @patch.object(system.sys, "platform", "linux")
    def test_mock_journal_and_systemctl(self):
        entries = [{"PRIORITY": "3", "__REALTIME_TIMESTAMP": "1704067202000000",
                    "MESSAGE": "EIO /private/serial", "_HOSTNAME": "secret-host"},
                   {"PRIORITY": "4", "__REALTIME_TIMESTAMP": "1704067200000000",
                    "MESSAGE": "left wheel timeout", "__CURSOR": "secret-cursor"}]
        output = "\n".join(json.dumps(row) for row in entries).encode()
        self.run.side_effect = [
            SimpleNamespace(stdout=output),
            SimpleNamespace(stdout=b"ActiveState=failed\nResult=exit-code\nExecMainStatus=7\nUser=secret-user\n"),
        ]
        reader = SystemTools("host", service="sample@one.service")
        logs = reader.get_system_logs()
        self.assertEqual(logs["事件"][0]["时间"], "2024-01-01T00:00:00Z")
        self.assertEqual(reader.get_error_logs()["错误数"], 1)
        self.assertEqual(reader.get_service_status()["退出码"], 7)
        self.assertNotIn("secret", str([logs, reader.get_service_status()]))
        self.assertNotIn("private", str(logs))
        self.assertEqual(self.run.call_count, 2)
        for (args, kwargs), command in zip(self.run.call_args_list, ("journalctl", "systemctl")):
            self.assertEqual(args[0][0], "/usr/bin/" + command)
            self.assertIn("sample@one.service", str(args[0]))
            self.assertLessEqual(kwargs["timeout"], 5)
            self.assertFalse(kwargs.get("shell"))
            self.assertEqual(set(kwargs["env"]), {"LC_ALL", "PATH"})

    @patch.object(system.sys, "platform", "linux")
    def test_timeouts_and_missing_journal_have_no_demo_fallback(self):
        self.run.side_effect = [subprocess.TimeoutExpired("sensitive", 4), OSError("private-path")]
        reader = SystemTools("host")
        self.assertIn("错误", reader.get_system_logs())
        self.assertNotIn("sensitive", str(reader.get_error_logs()))
        self.assertEqual(reader.get_service_status()["状态"], "未知")
        self.assertNotIn("private-path", str(reader.get_service_status()))
        self.assertEqual(self.run.call_count, 2)

    def test_bounded_text_and_unknown_error_counts(self):
        raw = "\n".join(f"2026-01-10T09:00:01Z ERROR unknown-{n}" for n in range(250))
        with patch.object(system, "_tail", return_value=raw):
            reader = SystemTools("file", path="example.log")
            self.assertEqual(reader.get_error_logs()["分类"][0]["次数"], system.MAX_LINES)
            self.assertEqual(len(reader.get_system_logs()["事件"]), 12)
            for item in (reader.get_system_logs(), reader.get_error_logs(), reader.get_service_status()):
                self.assertLess(len(json.dumps(item, ensure_ascii=False)), 3500)

    def test_generic_usb_and_simulator_do_not_imply_specific_robot_faults(self):
        raw = "WARN USB disconnect\nERROR simulator failed\nERROR PermissionError: private"
        with patch.object(system, "_tail", return_value=raw):
            groups = SystemTools("file", path="case.log").get_error_logs()["分类"]
        self.assertEqual([g["类型"] for g in groups], ["USB 设备断连", "未分类", "权限不足"])
