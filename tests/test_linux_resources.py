import json
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from robopilot import pc_tools as pc


class LinuxResources(unittest.TestCase):
    def setUp(self):
        self.files = {}
        self.enterContext(patch.object(pc, "_kernel", None))
        self.enterContext(patch.object(pc.sys, "platform", "linux"))
        self.read = self.enterContext(patch.object(pc, "_linux_text", side_effect=self.read_text))

    def read_text(self, path):
        value = self.files.get(path, "")
        return next(value) if not isinstance(value, str) else value

    def test_core_count_is_scoped_to_package_and_usage_excludes_guest_and_wait(self):
        self.files["/proc/cpuinfo"] = "\n\n".join(
            f"processor: {index}\nphysical id: {index // 2}\ncore id: 0" for index in range(4))
        self.files["/proc/loadavg"] = "0.01 1.02 2.03 1/2 123"
        self.files["/proc/stat"] = iter(["cpu 100 0 100 100 1 0 0 0 0 0\ncpu0 0 0 111",
                                         "cpu 110 0 115 170 6 0 0 0 5 0"])
        with patch.object(pc.os, "cpu_count", return_value=4):
            cpu = pc.get_cpu_info()
        self.assertEqual(cpu["物理核心数"], 2)
        self.assertEqual(cpu["CPU 使用率 (%)"], 25)
        self.assertEqual(cpu["系统负载 (1/5/15 分钟)"], "0.01 / 1.02 / 2.03")

    def test_no_guess_for_partial_topology_or_invalid_cpu_counters(self):
        self.files["/proc/cpuinfo"] = "processor: 0\nphysical id: 0\ncore id: 0\n\nprocessor: 1"
        self.files["/proc/stat"] = iter(["cpu 50 1 5 100", "cpu 1 0 2 201"])
        with patch.object(pc.os, "cpu_count", return_value=2):
            cpu = pc.get_cpu_info()
        self.assertIsNone(cpu["物理核心数"])
        self.assertIsNone(cpu["CPU 使用率 (%)"])
        self.assertIsNone(cpu["系统负载 (1/5/15 分钟)"])

    def test_sysfs_topology_for_arm_without_package_fields(self):
        for i, core in enumerate(["0", "1", "0", "1"]):
            path = f"/sys/devices/system/cpu/cpu{i}/topology"
            self.files[path + "/physical_package_id"] = "0"
            self.files[path + "/core_id"] = core
        with patch.object(pc.os, "cpu_count", return_value=4):
            self.assertEqual(pc.get_cpu_info()["物理核心数"], 2)

    def test_hwmon_cpu_only_and_no_guessed_normality(self):
        for i, name in enumerate(["amdgpu", "nvme", "k10temp", "coretemp"]):
            path = f"/sys/class/hwmon/hwmon{i}"
            self.files[path + "/name"] = name
            self.files[path + "/temp1_input"] = ["99000", "88000", "60375", "55000"][i]
        self.files["/sys/class/hwmon/hwmon2/temp3_input"] = "69000"
        result = pc.get_cpu_temperature()
        self.assertEqual(result["CPU 温度 (°C)"], 69)
        self.assertIn("k10temp", str(result))
        self.assertNotIn("温度正常", str(result))

    def test_memory_uses_available_not_free_and_includes_swap(self):
        self.files["/proc/meminfo"] = ("MemTotal: 4194304 kB\nMemAvailable: 1048576 kB\nMemFree: 8192 kB\n"
                                       "SwapTotal: 2097152 kB\nSwapFree: 1572864 kB")
        memory = pc.get_memory_info()
        self.assertEqual(memory["已使用内存 (GiB)"], 3)
        self.assertEqual(memory["内存使用率 (%)"], 75)
        self.assertEqual(memory["Swap 已用 (GiB)"], 0.5)
        self.assertEqual(memory["Swap 总量 (GiB)"], 2)

    def test_cgroup_limits_include_parents_and_keep_paths_private(self):
        self.files["/proc/self/cgroup"] = "0::/personal/worker"
        self.files["/sys/fs/cgroup/personal/worker/memory.max"] = "max"
        self.files["/sys/fs/cgroup/personal/worker/memory.current"] = str(2**28)
        self.files["/sys/fs/cgroup/personal/memory.max"] = str(2**30)
        self.files["/sys/fs/cgroup/personal/memory.current"] = str(2**29)
        memory = pc.get_memory_info()
        self.assertIsNone(memory["系统可见总内存 (GiB)"])
        self.assertEqual(memory["cgroup"]["可见内存上限 (GiB)"], 1)
        self.assertEqual(memory["cgroup"]["当前组已用 (GiB)"], 0.25)
        self.assertEqual(memory["cgroup"]["距限额余量 (GiB)"], 0.5)
        self.assertNotIn("personal", str(memory))

    def test_reject_cgroup_traversal_and_inconsistent_meminfo(self):
        self.files["/proc/self/cgroup"] = "0::/../../private"
        self.files["/proc/meminfo"] = "MemTotal: 512 kB\nMemAvailable: 1024 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB"
        memory = pc.get_memory_info()
        self.assertIsNone(memory["已使用内存 (GiB)"])
        self.assertIsNone(memory["内存使用率 (%)"])
        self.assertEqual(memory["Swap 已用 (GiB)"], 0)
        self.assertNotIn("private", str(self.read.call_args_list))

    def test_local_mounts_only_once_with_redaction_and_low_space_warnings(self):
        self.files["/proc/self/mountinfo"] = "\n".join([
            "4 1 8:1 /source /duplicate rw - ext4 /dev/primary rw",
            "1 0 8:1 / / rw - ext4 /dev/primary rw",
            "5 1 0:8 / /run rw - tmpfs tmpfs rw",
            "6 1 0:9 / /share rw - nfs host:/directory rw",
            "7 1 8:3 / /media/private/My\\040Disk rw - xfs /dev/secondary rw",
            "8 1 8:3 /bind /alias rw - xfs /dev/secondary rw",
            "9 1 7:0 / /snap/test ro - squashfs /dev/loop0 ro",
        ])
        stats = SimpleNamespace(f_blocks=100, f_bfree=10, f_bavail=5, f_frsize=2**30, f_files=200,
                                f_ffree=1, f_favail=1)
        with patch("robopilot.linux_resources.os.statvfs", return_value=stats, create=True) as stat:
            disk = pc.get_disk_info()
        self.assertEqual(stat.call_args_list, [call("/"), call("/media/private/My Disk")])
        self.assertEqual(disk["根文件系统"]["文件系统"], "ext4")
        self.assertEqual(len(disk["挂载分区"]), 1)
        data = disk["挂载分区"][0]
        self.assertEqual(data["文件系统"], "xfs")
        self.assertEqual(data["剩余空间 (GiB)"], 5)
        self.assertEqual(data["使用率 (%)"], 94.74)
        self.assertEqual(data["inode 使用率 (%)"], 99.5)
        self.assertIn("inode", str(data["告警"]))
        self.assertIn("空间", str(data["告警"]))
        for term in ("private", "My Disk", "secondary", "primary"):
            self.assertNotIn(term, json.dumps(disk, ensure_ascii=False))

    def test_failed_volume_does_not_hide_others_or_leak_paths(self):
        self.files["/proc/self/mountinfo"] = ("1 0 8:1 / / rw - ext4 /dev/primary rw\n"
                                               "2 1 8:2 / /data rw - vfat /dev/extra rw")
        stats = SimpleNamespace(f_blocks=100, f_bfree=80, f_bavail=80, f_frsize=2**30, f_files=0,
                                f_ffree=0, f_favail=0)
        with patch("robopilot.linux_resources.os.statvfs", side_effect=[stats, PermissionError("/private")],
                   create=True):
            disk = pc.get_disk_info()
        self.assertIsNone(disk["根文件系统"]["inode 使用率 (%)"])
        self.assertIn("权限", str(disk["挂载分区"][0]))
        self.assertNotIn("private", str(disk))

    def test_cgroup_v1_reads_current_only_once_and_bounds_remaining(self):
        self.files["/proc/self/cgroup"] = "3:cpu,cpuacct:/system\n4:memory:/group"
        self.files["/sys/fs/cgroup/memory/group/memory.limit_in_bytes"] = str(2**30)
        self.files["/sys/fs/cgroup/memory/group/memory.usage_in_bytes"] = iter([str(2**30 + 4096)])
        self.files["/sys/fs/cgroup/memory/memory.limit_in_bytes"] = str(2**63 - 4096)
        group = pc.get_memory_info()["cgroup"]
        self.assertEqual(group["版本"], "v1")
        self.assertEqual(group["可见内存上限 (GiB)"], 1)
        self.assertEqual(group["距限额余量 (GiB)"], 0)

    def test_visible_unlimited_group_is_distinct_from_unreadable_group(self):
        self.files["/proc/self/cgroup"] = "0::/"
        self.assertIsNone(pc.get_memory_info()["cgroup"])
        self.files["/sys/fs/cgroup/memory.max"] = "max"
        self.files["/sys/fs/cgroup/memory.current"] = str(2**29)
        group = pc.get_memory_info()["cgroup"]
        self.assertIsNone(group["可见内存上限 (GiB)"])
        self.assertIn("未见有限上限", group["限额状态"])

    def test_mount_cap_preserves_overlay_root_and_stays_within_tool_size_limit(self):
        self.files["/proc/self/mountinfo"] = "1 0 0:8 / / rw - overlay overlay rw\n" + "\n".join(
            f"{i} 1 8:{i} / /mnt/disk{i} rw - btrfs /dev/sd{i} rw" for i in range(2, 52))
        stats = SimpleNamespace(f_blocks=100, f_bfree=10, f_bavail=5, f_frsize=2**30, f_files=100,
                                f_ffree=3, f_favail=3)
        with patch("robopilot.linux_resources.os.statvfs", return_value=stats, create=True) as stat:
            disk = pc.get_disk_info()
        self.assertEqual(stat.call_count, 17)
        self.assertEqual(disk["根文件系统"]["文件系统"], "overlay")
        self.assertIn("上限", disk["说明"])
        self.assertLess(len(json.dumps(disk, ensure_ascii=False)), 6000)
