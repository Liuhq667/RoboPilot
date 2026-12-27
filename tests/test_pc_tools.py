import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from robopilot import pc_tools as pc


class PCToolTests(unittest.TestCase):
    def test_python_is_scoped_to_known_packages(self):
        def version(name):
            if name == "torch":
                return "2.7.0+cu128"
            if name == "numpy":
                raise OSError("fake-private-path")
            raise pc.metadata.PackageNotFoundError(name)

        with patch.object(pc.metadata, "version", side_effect=version) as query:
            result = pc.get_python_env()
        packages = result["当前环境包版本"]
        self.assertEqual(set(packages), {"torch", "torchvision", "tensorflow", "transformers", "numpy"})
        self.assertEqual(query.call_count, 5)
        self.assertEqual(packages["torch"], "2.7.0+cu128")
        self.assertIsNone(packages["numpy"])
        self.assertEqual(packages["tensorflow"], "未在当前环境找到")
        self.assertNotIn("fake-private-path", json.dumps(result))

    def test_nvidia_multigpu_and_unknown_memory(self):
        sample = ("NVIDIA Test, 555.10, 8192, 2048\n"
                  "NVIDIA Test, 555.10, 8192, [N/A]\n"
                  "unrelated diagnostic output\n")
        cards = pc._parse_nvidia(sample)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["总显存 (GiB)"], 8.0)
        self.assertEqual(cards[0]["空闲显存 (GiB)"], 2.0)
        self.assertIsNone(cards[1]["空闲显存 (GiB)"])

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_nvidia_error_uses_adapter_fallback_and_minimal_environment(self):
        for failure in [FileNotFoundError("private-location"), subprocess.TimeoutExpired("hidden", 5)]:
            with (patch("robopilot.pc_tools._display_names", return_value=["AMD example"]),
                  patch("robopilot.pc_tools.subprocess.run", side_effect=failure) as run):
                result = pc.get_gpu_info()
            self.assertEqual(result["显示适配器"], ["AMD example"])
            self.assertIsNone(result["NVIDIA 显卡"])
            self.assertNotIn("private-location", json.dumps(result))
            args, kwargs = run.call_args
            self.assertTrue(Path(args[0][0]).is_absolute())
            self.assertFalse(kwargs.get("shell", False))
            self.assertEqual(set(kwargs["env"]), {"SystemRoot", "ProgramFiles"})
            self.assertLessEqual(kwargs["timeout"], 5)

    def test_only_fixed_volumes_and_unreadable_volume(self):
        kernel = Mock()
        kernel.GetLogicalDrives.return_value = 0b111100
        kernel.GetDriveTypeW.side_effect = [3, 4, 2, 3]
        usage = SimpleNamespace(total=100 * 1024**3, free=2 * 1024**3)
        with (patch.object(pc, "_kernel", kernel),
              patch("robopilot.pc_tools.shutil.disk_usage", side_effect=[usage, OSError()]) as read):
            volumes = pc.get_disk_info()["固定盘"]
        self.assertEqual([v["盘符"] for v in volumes], ["C:", "F:"])
        self.assertEqual(read.call_count, 2)
        self.assertEqual(volumes[0]["总容量 (GiB)"], 100)
        self.assertEqual(volumes[0]["剩余空间 (GiB)"], 2)
        self.assertIsNone(volumes[1]["总容量 (GiB)"])

    def test_unknown_platform_without_windows_apis(self):
        with patch.object(pc, "_kernel", None), patch.object(pc.sys, "platform", "other"):
            self.assertIsNone(pc.get_cpu_info()["物理核心数"])
            for tool in (pc.get_disk_info, pc.get_memory_info, pc.get_gpu_info):
                self.assertIn("说明", tool())

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_readonly_smoke(self):
        with patch("robopilot.pc_tools._nvidia_cards", return_value=[]):
            for tool in (pc.get_cpu_info, pc.get_disk_info, pc.get_gpu_info,
                         pc.get_memory_info, pc.get_python_env):
                with self.subTest(tool=tool.__name__):
                    result = tool()
                    self.assertIsInstance(result, dict)
                    self.assertNotIn(":\\", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
