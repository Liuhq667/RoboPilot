import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from robopilot import linux_gpu as gpu


PCI_LIST = """
0000:01:00.0 "VGA [0300]" "NVIDIA [10de]" "Test A [1001]" -ra1
0000:02:00.0 "3D [0302]" "NVIDIA [10de]" "Test B [1002]"
0000:03:00.0 "Display [0380]" "AMD [1002]" "Test C [1003]"
0000:03:00.1 "Audio [0403]" "AMD [1002]" "Not GPU [1004]"
0000:04:00.0 "VGA [0300]" "Intel [8086]" "Test D [1005]"
"""
SMI = """00000000:02:00.0, NVIDIA B, 570.1, 4096, 512, 3000, 5, 48
00000000:01:00.0, NVIDIA A, 570.1, 8192, [N/A], 1024, [Not Supported], 45
"""


def output(text):
    return subprocess.CompletedProcess([], 0, text.encode())


class LinuxGPUTests(unittest.TestCase):
    def setUp(self):
        self.pci = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(gpu, "PCI", self.pci))
        self.run_command = self.enterContext(patch.object(subprocess, "run"))
        self.version = self.enterContext(patch.object(gpu.metadata, "version"))
        self.version.side_effect = gpu.metadata.PackageNotFoundError("torch")

    def test_multi_vendor_and_reordered_nvidia_rows(self):
        self.run_command.side_effect = [output(PCI_LIST), output(SMI), output("1")]
        result = gpu.get_gpu_info()
        a, b, amd, intel = result["显示适配器"]
        self.assertEqual((a["型号"], a["总显存 (GiB)"], a["已用显存 (GiB)"]), ("NVIDIA A", 8, 1))
        self.assertIsNone(a["空闲显存 (GiB)"])
        self.assertIsNone(a["GPU 使用率 (%)"])
        self.assertEqual((b["型号"], b["驱动版本"], b["GPU 温度 (°C)"]), ("NVIDIA B", "570.1", 48))
        self.assertEqual((amd["厂商"], intel["厂商"]), ("AMD", "Intel"))
        self.assertIsNone(intel["总显存 (GiB)"])
        self.assertIsNone(result["PyTorch CUDA 可用"])
        self.assertEqual(result["当前环境 PyTorch"], "未在当前环境找到")
        self.assertEqual(result["CUDA 驱动可枚举设备数"], 1)
        self.assertEqual(self.run_command.call_count, 3)

    @unittest.skipIf(sys.platform == "win32", "Linux PCI 地址含 Windows 文件名不支持的冒号")
    def test_sysfs_without_commands_and_bounded_metrics(self):
        root = self.pci / "0000:05:00.0"
        (root / "hwmon/hwmon2").mkdir(parents=True)
        (root / "driver/module").mkdir(parents=True)
        for name, value in {"class": "0x030000", "vendor": "0x1002", "device": "0x1234",
                            "mem_info_vram_total": 2**30, "mem_info_vram_used": 2**28,
                            "gpu_busy_percent": 101, "hwmon/hwmon2/temp1_input": 42000,
                            "driver/module/version": "6.2.1"}.items():
            (root / name).write_text(str(value), encoding="ascii")
        self.run_command.side_effect = FileNotFoundError("sensitive")
        result = gpu.get_gpu_info()
        card, = result["显示适配器"]
        self.assertEqual((card["厂商"], card["驱动版本"]), ("AMD", "6.2.1"))
        self.assertEqual((card["总显存 (GiB)"], card["已用显存 (GiB)"], card["空闲显存 (GiB)"]),
                         (1, 0.25, 0.75))
        self.assertEqual(card["GPU 温度 (°C)"], 42)
        self.assertIsNone(card["GPU 使用率 (%)"])
        self.assertNotIn("sensitive", str(result))

    def test_driver_timeout_retains_pci_inventory_without_leaking_errors(self):
        self.run_command.side_effect = [output(PCI_LIST), subprocess.TimeoutExpired("private-path", 5),
                                        output("init_failed")]
        result = gpu.get_gpu_info()
        self.assertIn("超时", result["nvidia-smi"])
        self.assertEqual(result["显示适配器"][0]["型号"], "Test A")
        self.assertIsNone(result["显示适配器"][0]["驱动版本"])
        self.assertNotIn("private-path", str(result))
        self.assertIsNone(result["CUDA 驱动可枚举设备数"])
        self.assertIn("初始化失败", result["CUDA 驱动检查"])
        for args, kwargs in self.run_command.call_args_list[:2]:
            self.assertTrue(args[0][0].startswith("/usr/bin/"))
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertLessEqual(kwargs["timeout"], 5)
            self.assertFalse(kwargs.get("shell", False))
            self.assertEqual(set(kwargs["env"]), {"PATH", "LC_ALL"})

    def test_unknown_and_malformed_inventory_do_not_confirm_absence(self):
        self.run_command.side_effect = [output('0000:00:00.0 "VGA [0300]" "V [8086]" "/home/fake [0001]"'),
                                        output("unknown error: /home/fake")]
        result = gpu.get_gpu_info()
        self.assertNotIn("fake", str(result))
        self.assertIsNone(result["PyTorch CUDA 可用"])
        self.run_command.side_effect = PermissionError("private")
        result = gpu.get_gpu_info()
        self.assertFalse(result["显示适配器"])
        self.assertIn("无法确认", result["说明"])
        self.assertIn("权限", result["nvidia-smi"])

    def test_smi_without_pci_and_card_limit(self):
        text = "".join(f"00000000:{i:02X}:00.0, Test, 550.42, 1024, 512, 512, 38, 45\n" for i in range(24))
        self.run_command.side_effect = [FileNotFoundError(), output(text), output("0")]
        result = gpu.get_gpu_info()
        self.assertTrue(result["显示适配器"])
        self.assertIn("上限", result["说明"])
        self.assertLess(len(json.dumps(result, ensure_ascii=False)), 6000)
        self.assertEqual(result["CUDA 驱动可枚举设备数"], 0)

    def test_driver_probe_does_not_require_torch_or_start_compute(self):
        self.run_command.side_effect = [output(PCI_LIST), FileNotFoundError(), output("1")]
        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "0"}):
            result = gpu.get_gpu_info()
        self.assertEqual(result["CUDA 驱动可枚举设备数"], 1)
        self.assertIsNone(result["PyTorch CUDA 可用"])
        args, kwargs = self.run_command.call_args
        self.assertEqual(args[0][:3], [sys.executable, "-I", "-B"])
        self.assertIn("cuDeviceGetCount", args[0][-1])
        self.assertNotIn("torch", args[0][-1])
        self.assertNotIn("cuCtx", args[0][-1])
        self.assertEqual(kwargs["env"]["CUDA_CACHE_DISABLE"], "1")
        self.assertEqual(kwargs["env"]["CUDA_VISIBLE_DEVICES"], "0")

    def test_torch_probe_uses_isolated_interpreter_and_preserves_device_mask(self):
        self.version.side_effect = None
        self.version.return_value = "2.7.0+cu128"
        for response, expected in ((output("available"), True), (output("unavailable"), False),
                                   (output("no_cuda_build"), False), (output("untrusted"), None),
                                   (subprocess.TimeoutExpired("private", 8), None)):
            self.run_command.side_effect = [output(PCI_LIST), output(SMI), output("2"), response]
            with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "", "UNRELATED": "private"}):
                result = gpu.get_gpu_info()
            self.assertIs(result["PyTorch CUDA 可用"], expected)
            self.assertNotIn("private", str(result))
            args, kwargs = self.run_command.call_args
            self.assertEqual(args[0][:3], [sys.executable, "-I", "-B"])
            self.assertIn("torch.cuda.is_available()", args[0][-1])
            self.assertNotIn("torch.cuda.get_device_properties", args[0][-1])
            self.assertEqual(kwargs["env"]["CUDA_VISIBLE_DEVICES"], "")
            self.assertNotIn("UNRELATED", kwargs["env"])
