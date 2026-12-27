import json
import re
from types import SimpleNamespace
import subprocess
import unittest
from unittest.mock import patch

from robopilot.system_tools import SystemTools


def journal(*messages, returncode=0, stderr=b""):
    rows = [{"MESSAGE": message, "PRIORITY": "3", "_HOSTNAME": "private-host",
             "__REALTIME_TIMESTAMP": str(1704067200000000 + index * 1000000)}
            for index, message in enumerate(messages)]
    return SimpleNamespace(stdout=b"\n".join(json.dumps(row).encode() for row in rows),
                           returncode=returncode, stderr=stderr)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("sys.platform", "linux"))
        self.run = self.enterContext(patch("subprocess.run"))

    def test_classification_and_privacy(self):
        messages = [
            "Out of memory: Killed process 12 (private)",
            "Memory cgroup out of memory",
            "process invoked oom-killer: gfp_mask=0",
            "usb 1-2: device descriptor read/64, error -71",
            "NVRM: Xid (PCI:private): 43",
            "amdgpu: failed to load firmware",
            "Buffer I/O error on dev private",
            "EXT4-fs error (device private)",
            "Network is unreachable",
            "Failed to mount /private",
            "Journal file /private corrupted or uncleanly shut down",
            "Failed to start private.service",
            "Permission denied",
        ]
        self.run.return_value = journal(*messages)
        report = SystemTools().get_error_logs()
        counts = {row["类型"]: row["次数"] for row in report["分类"]}
        self.assertEqual(counts, {"OOM 终止进程": 1, "内存压力": 1, "OOM 触发": 1,
                                  "USB 设备异常": 1, "驱动异常": 2, "存储异常": 2,
                                  "网络异常": 1, "启动或挂载异常": 1, "异常关机或重启线索": 1,
                                  "服务启动失败": 1, "权限不足": 1})
        self.assertNotIn("private", str(report))

    def test_oom_uses_specific_filter_across_boots_and_does_not_pollute_other_queries(self):
        self.run.side_effect = [
            journal("A process of this unit has been killed by the OOM killer.",
                    "oom-kill:constraint=CONSTRAINT_NONE", "Out of memory: Killed process 23 (private)"),
            journal("Permission denied"),
        ]
        reader = SystemTools()
        seen = reader.get_oom_logs()
        self.assertEqual(seen["OOM线索数"], 3)
        self.assertEqual(reader.get_oom_logs(), seen)
        self.assertEqual(reader.get_error_logs()["分类"][0]["类型"], "权限不足")
        self.assertEqual(self.run.call_count, 2)
        command = self.run.call_args_list[0].args[0]
        self.assertIn("--since=-24h", command)
        self.assertIn("--lines=120", command)
        self.assertIn("_TRANSPORT=kernel", command)
        self.assertIn("_PID=1", command)
        self.assertNotIn("--boot=0", command)
        pattern = next(item.removeprefix("--grep=") for item in command if item.startswith("--grep="))
        self.assertIsNone(re.search(pattern, "Started systemd-oomd.service - Userspace OOM Manager.", re.I))
        self.assertIsNotNone(re.search(pattern, "A process has been killed by the OOM killer.", re.I))
        self.assertNotIn("private", str(seen))

    def test_grep_no_match_is_distinct_from_failure_or_missing_journal(self):
        self.run.side_effect = [
            journal(returncode=1), journal(returncode=1, stderr=b"Failed to open private"),
            journal(stderr=b"No journal files were found."),
            journal(returncode=1, stderr=b"No journal files were opened due to insufficient permissions."),
            journal("private", stderr=b"Hint: You are currently not seeing messages from other users and the system."),
            FileNotFoundError("private-path"), subprocess.TimeoutExpired("private", 4),
        ]
        reports = [SystemTools().get_oom_logs() for _ in range(7)]
        self.assertEqual(reports[0]["OOM线索数"], 0)
        self.assertIn("未发现", reports[0]["状态"])
        for index, reason in [(1, "失败"), (2, "没有"), (3, "权限"), (5, "journalctl"), (6, "超时")]:
            self.assertIn(reason, reports[index]["错误"])
            self.assertNotIn("记录数", reports[index])
        self.assertIn("权限", reports[4]["状态"])
        self.assertNotIn("private", str(reports))

    def test_metadata_limit_and_invalid_output(self):
        self.run.side_effect = [journal(*[None] * 120),
                               SimpleNamespace(stdout=b"private", stderr=b"", returncode=0),
                               journal(returncode=1), journal("starting normally")]
        report = SystemTools().get_kernel_logs()
        self.assertEqual(report["记录数"], 120)
        self.assertIn("上限", report["状态"])
        self.assertIn("正文", report["状态"])
        self.assertIn("错误", SystemTools().get_system_logs())
        self.assertIn("错误", SystemTools().get_kernel_logs())
        self.assertEqual(SystemTools().get_error_logs()["未分类数"], 1)

    def test_unsupported_query_invalid_priority_and_output_limits(self):
        self.run.side_effect = [
            journal(returncode=1, stderr=b"journalctl: unrecognized option --private"),
            SimpleNamespace(stdout=b'{"PRIORITY":"private","MESSAGE":"private"}'),
            SimpleNamespace(stdout=b"private" + b"x" * (1024 * 1024)),
        ]
        for reason in ("不支持", "格式", "上限"):
            data = SystemTools().get_boot_logs()
            self.assertIn(reason, data["错误"])
            self.assertNotIn("记录数", data)
            self.assertNotIn("private", str(data))

    def test_kernel_and_boot_queries_are_bounded_and_distinct(self):
        self.run.side_effect = [journal("usb 1-2: unable to enumerate USB device"),
                                journal("Failed to start private.service")]
        reader = SystemTools()
        self.assertIn("内核", reader.get_kernel_logs()["范围"])
        self.assertIn("启动", reader.get_boot_logs()["范围"])
        kernel, boot = [record.args[0] for record in self.run.call_args_list]
        self.assertIn("_TRANSPORT=kernel", kernel)
        self.assertIn("--boot=0", boot)
        for command in (kernel, boot):
            self.assertIn("--priority=warning", command)
            self.assertIn("--since=-24h", command)
            self.assertIn("--lines=120", command)
            self.assertNotIn("--quiet", command)

    def test_context_labels_require_alarm_and_do_not_assert_hardware_damage(self):
        self.run.return_value = journal("ACPI BIOS Error", "NVRM: private", "nvme0: private", "Bluetooth: private",
                                        "module verification failed")
        data = SystemTools().get_error_logs()
        self.assertEqual([row["类型"] for row in data["分类"]],
                         ["ACPI 或固件告警", "显卡相关告警", "存储相关告警", "无线连接相关告警", "内核模块告警"])
        self.run.return_value = SimpleNamespace(stdout=b'{"MESSAGE":"NVIDIA enabled","PRIORITY":"6"}')
        data = SystemTools(service="example.service").get_error_logs()
        self.assertEqual(data["分类"], [])
        self.assertIn("未发现异常", data["状态"])
        self.assertNotIn("--priority=warning", self.run.call_args.args[0])

    def test_service_filter_is_never_broadened(self):
        self.run.return_value = journal(returncode=1)
        unit = SystemTools(service="example.service")
        self.assertIn("错误", unit.get_kernel_logs())
        self.assertIn("错误", unit.get_boot_logs())
        self.assertIn("错误", SystemTools("file", path="private.log").get_oom_logs())
        self.assertIn("服务", unit.get_oom_logs()["范围"])
        self.run.assert_called_once()
        command = self.run.call_args.args[0]
        self.assertIn("--unit=example.service", command)
        self.assertNotIn("_TRANSPORT=kernel", command)

    def test_service_load_exit_signal_and_no_false_success(self):
        def status(raw):
            self.run.return_value = SimpleNamespace(stdout=raw.encode(), stderr=b"", returncode=0)
            return SystemTools(service="example.service").get_service_status()

        self.assertEqual(status("LoadState=not-found")["是否存在"], "否")
        active = status("LoadState=loaded\nActiveState=active\nSubState=running\n"
                        "Result=success\nExecMainCode=0\nExecMainStatus=0")
        self.assertEqual(active["是否存在"], "是")
        self.assertEqual(active["状态"], "运行中")
        self.assertNotIn("退出码", active)
        stopped = status("LoadState=loaded\nActiveState=active\nSubState=exited\n"
                         "Result=success\nExecMainCode=1\nExecMainStatus=0")
        self.assertEqual(stopped["退出码"], 0)
        self.assertIn("已退出", stopped["状态"])
        failed = status("LoadState=loaded\nActiveState=failed\nResult=signal\n"
                        "ExecMainCode=2\nExecMainStatus=9\nUser=private")
        self.assertEqual(failed["终止信号"], 9)
        self.assertEqual(failed["状态"], "失败")
        self.assertNotIn("private", str(failed))
        self.assertIn("错误", status(""))
        for record in self.run.call_args_list:
            self.assertIn("show", record.args[0])
            self.assertIn("--no-ask-password", record.args[0])

    def test_service_permission_bus_and_unavailable(self):
        self.run.side_effect = [journal(returncode=1, stderr=b"Failed to connect to bus: Permission denied"),
                                journal(returncode=1, stderr=b"System has not been booted with systemd as init system"),
                                FileNotFoundError("private")]
        for reason in ("权限", "systemd", "systemctl"):
            result = SystemTools(service="example.service").get_service_status()
            self.assertIn(reason, result["错误"])
            self.assertEqual(result["状态"], "未知")
            self.assertNotIn("private", str(result))

    @patch("sys.platform", "win32")
    def test_specialties_do_not_trigger_windows_queries(self):
        reader = SystemTools()
        for query in (reader.get_oom_logs, reader.get_kernel_logs, reader.get_boot_logs):
            self.assertIn("错误", query())
        self.run.assert_not_called()
