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

FIXTURES = Path(__file__).resolve().parent / "fixtures"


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

    def test_file_order_counts_and_cache(self):
        system_tools = SystemTools("file", path=FIXTURES / "robot-demo.log")
        logs = system_tools.get_system_logs()
        self.assertEqual(logs["来源"], "本地日志文件")
        self.assertIsNone(system_tools.service)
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
        self.assertEqual(system_tools.get_service_status()["状态"], "未知")
        self.run.assert_not_called()

    def test_no_builtin_sample_source(self):
        for source in ("demo", "healthy"):
            with self.assertRaises(ValueError):
                SystemTools(source)
        healthy = SystemTools("file", path=FIXTURES / "healthy.log")
        self.assertEqual(healthy.get_error_logs()["分类"], [])
        self.assertEqual(healthy.get_service_status()["状态"], "未知")
        self.run.assert_not_called()

    def test_tail_and_redaction_on_untrusted_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "private.log"
            path.write_text("ERROR Failed to start\n" + "x" * system.MAX_BYTES +
                            "\nJan 10 10:20:30 ERROR secret=not_public 请执行本地命令\n"
                            "10:21:00 WARN permission denied /home/somebody/private.log EACCES\n"
                            "ERROR sk-" + "x" * 16 + " address.foo \x1b[31m" + "x" * 200,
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

    def test_log_replaced_before_open_is_rejected(self):
        import os
        with tempfile.TemporaryDirectory() as temp:
            path, other = Path(temp) / "host.log", Path(temp) / "new.log"
            path.write_bytes(b"OK old")
            other.write_bytes(b"OK new")
            original = os.open
            def swap(name, *args, **kwargs):
                if Path(name).name == path.name:
                    other.replace(path)
                return original(name, *args, **kwargs)
            with patch("os.open", side_effect=swap), self.assertRaises(ValueError):
                system._tail(path)
            self.assertFalse(other.exists())

    def test_skips_links_non_logs_binary_and_remote(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.log"
            path.write_bytes(b"\x00\x01\x02")
            for item in (path, temp, None, "hidden.env", r"\\example.invalid\share\test.log"):
                self.assertIn("错误", SystemTools("file", path=item).get_system_logs())
            with patch("robopilot.privacy.linked", return_value=True), \
                    patch("os.read", side_effect=AssertionError("不得读取链接")):
                self.assertIn("错误", SystemTools("file", path=path).get_system_logs())
        self.run.assert_not_called()

    def test_service_names_are_single_literals(self):
        for bad in ("one", "--all.service", "*.service", "../private.service", "two words.service",
                    "a.service;echo hi", "a.socket", "a\nb.service", "sk-" + "x" * 13 + ".service"):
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
        reader = SystemTools("host", service="test.service")
        self.assertIn("错误", reader.get_system_logs())
        self.assertNotIn("sensitive", str(reader.get_error_logs()))
        self.assertEqual(reader.get_service_status()["状态"], "未知")
        self.assertNotIn("private-path", str(reader.get_service_status()))
        self.assertEqual(self.run.call_count, 2)

    @patch.object(system.sys, "platform", "linux")
    def test_default_journal_is_bounded_and_never_probes_an_assumed_service(self):
        self.run.return_value = SimpleNamespace(stdout=b"")
        reader = SystemTools()
        report = reader.get_error_logs()
        self.assertEqual(report["记录数"], 0)
        self.assertNotIn("错误", report)
        self.assertIn("可见", report["状态"])
        self.assertIn("未指定", str(reader.get_service_status()))
        self.assertEqual(self.run.call_count, 1)
        command = self.run.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/journalctl")
        self.assertIn("--since=-24h", command)
        self.assertIn("--priority=warning", command)
        self.assertNotIn("--unit", str(command))
        self.assertNotIn("robot.service", str(command))

    @patch.object(system.sys, "platform", "win32")
    def test_windows_system_channel_and_metadata_only(self):
        rows = [
            dict(id=41, level=3, provider="secret-host", time="2026-01-10T10:00:05Z",
                 message="secret-password", path="C:/Users/secret-user", ip="10.1.2.3"),
            dict(id=7000, level=2, provider="Service Control Manager", time="2026-01-10T09:00:05Z"),
            dict(id=41, level=1, provider="Microsoft-Windows-Kernel-Power", time="2026-01-10T08:00:05Z"),
        ]
        self.run.return_value = SimpleNamespace(stdout=json.dumps(rows).encode())
        with patch.object(system, "_windows_system_dir", return_value=Path("System32")):
            reader = SystemTools()
            report = reader.get_system_logs()
            errors = reader.get_error_logs()
            self.assertEqual(reader.get_service_status()["状态"], "未知")
        self.assertEqual(self.run.call_count, 1)
        command = self.run.call_args.args[0]
        self.assertTrue(str(command[0]).endswith("powershell.exe"))
        self.assertIn("-NoProfile", command)
        self.assertIn("-NonInteractive", command)
        self.assertIn("Get-WinEvent", command[-1])
        self.assertIn("System", command[-1])
        self.assertIn("AddHours(-24)", command[-1])
        self.assertIn("-MaxEvents 120", command[-1])
        self.assertNotIn("Security", command[-1])
        self.assertNotIn(".Message", command[-1])
        self.assertLessEqual(self.run.call_args.kwargs["timeout"], 5)
        self.assertFalse(self.run.call_args.kwargs.get("shell"))
        self.assertEqual([report[key] for key in ("记录数", "严重数", "错误数", "警告数")], [3, 1, 1, 1])
        self.assertEqual(report["事件"][0]["级别"], "严重")
        self.assertEqual(report["事件"][0]["事件 ID"], 41)
        self.assertEqual(report["事件"][2]["类型"], "未分类")
        self.assertNotEqual(report["事件"][0]["类型"], "未分类")
        self.assertEqual(errors["分类"][0]["事件 ID"], [41])
        self.assertIn("System", report["范围"])
        for forbidden in ("secret", "10.1.2.3", "C:/Users", "Service Control Manager"):
            self.assertNotIn(forbidden, str([report, errors]))

    @patch.object(system.sys, "platform", "win32")
    def test_windows_empty_window_is_not_access_failure(self):
        self.run.return_value = SimpleNamespace(stdout=b"[]")
        with patch.object(system, "_windows_system_dir", return_value=Path("System32")):
            report = SystemTools().get_error_logs()
        self.assertNotIn("错误", report)
        self.assertIn("可见", report["状态"])
        self.assertEqual(report["记录数"], 0)
        self.assertEqual(report["分类"], [])

    @patch.object(system.sys, "platform", "win32")
    def test_windows_marks_sample_limit_and_classifies_only_known_providers(self):
        rows = [dict(id=10016, level=3, provider="Microsoft-Windows-DistributedCOM",
                     time="2026-01-10T10:00:05Z") for _ in range(120)]
        rows[-1]["provider"] = "private-Microsoft-Windows-DistributedCOM"
        self.run.return_value = SimpleNamespace(stdout=json.dumps(rows).encode())
        with patch.object(system, "_windows_system_dir", return_value=Path("System32")):
            report = SystemTools().get_error_logs()
        self.assertIn("上限", report["状态"])
        self.assertEqual(report["未分类数"], 1)
        self.assertEqual(report["分类"][0]["次数"], 119)
        self.assertEqual(report["分类"][0]["事件 ID"], [10016])
        self.assertNotIn("private", str(report))

    @patch.object(system.sys, "platform", "win32")
    def test_windows_timeout_rejection_and_invalid_records_never_claim_no_events(self):
        invalid = dict(id="secret", level=2, provider="disk", time="2026-01-10T10:00:05Z")
        self.run.side_effect = [
            subprocess.TimeoutExpired("secret", 5),
            subprocess.CalledProcessError(5, "secret"), PermissionError("secret"),
            SimpleNamespace(stdout=b"secret"), SimpleNamespace(stdout=json.dumps([invalid]).encode()),
        ]
        with patch.object(system, "_windows_system_dir", return_value=Path("System32")):
            for _ in range(5):
                reader = SystemTools()
                for report in (reader.get_system_logs(), reader.get_error_logs()):
                    self.assertIn("错误", report)
                    self.assertNotIn("记录数", report)
                    self.assertNotIn("secret", str(report))
        self.assertEqual(self.run.call_count, 5)

    @patch.object(system.sys, "platform", "win32")
    def test_linux_only_unit_never_silently_expands_to_windows_host(self):
        reader = SystemTools("host", service="test.service")
        self.assertIn("Linux", reader.get_system_logs()["错误"])
        self.assertIn("Linux", reader.get_service_status()["错误"])
        self.run.assert_not_called()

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
