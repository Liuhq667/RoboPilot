from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from robopilot import serial_capture as capture
from robopilot.telemetry import Telemetry


EXAMPLE = Path(__file__).resolve().parent / "fixtures" / "telemetry.json"
FRAME = b'{"driver":{"left":"timeout","serial":"jitter"}}\n'


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "sample.json"

    def cli(self, *args):
        text = StringIO()
        with redirect_stdout(text), redirect_stderr(text):
            status = capture.main([*args, "--output", str(self.path)])
        return status, text.getvalue()

    def test_real_stdin_pipeline_round_trip(self):
        packet = json.dumps(json.loads(EXAMPLE.read_text(encoding="utf-8"))).encode() + b"\r\n"
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "robopilot.serial_capture",
             "--stdin", "--out", str(self.path)],
            input=packet + b"private\n", capture_output=True, timeout=10,
            cwd=EXAMPLE.parents[2],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(b"private", result.stdout + result.stderr + self.path.read_bytes())
        reader = Telemetry("file", path=self.path)
        self.assertEqual(reader.get_serial_status()["来源"], "本地遥测快照")
        self.assertIn("左轮反馈超时", reader.get_motor_status()["状态"])

    def test_rejects_truncated_oversize_unknown_and_forged_fields(self):
        for packet in (
            FRAME.rstrip(), b"\n", b"{}\n", b" " * capture.MAX_FRAME + FRAME, b"\xff\n",
            b'{"source":"ros2","driver":{"left":"ok"}}\n',
            b'{"driver":{"left":"ok","left":"timeout"}}\n',
            b'{"driver":{"left":"sk-private-' + b'x' * 16 + b'"}}\n',
            b'{"driver":{"right_rad_s":NaN}}\n', b'{"logs":{"ERROR":1}}\n',
        ):
            with self.subTest(size=len(packet)), patch.object(capture, "_stdin_line", return_value=packet):
                status, text = self.cli("--stdin")
                self.assertNotEqual(status, 0)
                self.assertFalse(self.path.exists())
                self.assertNotIn("private", text)
                self.assertNotIn(str(self.path), text)

    def test_no_open_or_overwrite_even_if_file_is_created_during_capture(self):
        def race():
            self.path.write_bytes(b"original")
            return FRAME

        with patch.object(capture, "_stdin_line", side_effect=race):
            self.assertNotEqual(self.cli("--stdin")[0], 0)
        with patch.object(capture, "_serial_line") as receive:
            self.assertNotEqual(self.cli("--port", "COM7")[0], 0)
            receive.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b"original")

    def test_single_source_required_and_invalid_args_not_printed(self):
        with patch.object(capture, "_serial_line") as serial, patch.object(capture, "_stdin_line") as pipe:
            for args in [(), ("--stdin", "--port", "COM7"), ("--private",),
                         ("--port", "COM7", "--baud", "private")]:
                status, text = self.cli(*args)
                self.assertNotEqual(status, 0)
                self.assertNotIn("private", text)
            serial.assert_not_called()
            pipe.assert_not_called()

    def test_port_names_are_local_and_platform_specific(self):
        for platform, valid in (("linux", ("/dev/ttyACM0", "/dev/ttyUSB1")), ("win32", ("COM3", "COM42"))):
            with patch.object(sys, "platform", platform):
                for name in valid:
                    self.assertEqual(capture._port_name(name), name)
                for name in ("socket://host", "COM0", "COM1:", "/dev/ttyS0", "/dev/ttyUSB0/../a", "COM3\n"):
                    with self.assertRaises(capture.CaptureError):
                        capture._port_name(name)

    def test_fake_usb_receives_once_never_sends_and_closes_on_failure(self):
        serial, tools = MagicMock(), MagicMock()
        port = SimpleNamespace(device="COM7", vid=1, pid=2)
        tools.list_ports.comports.return_value = [port]
        channel = serial.Serial.return_value
        channel.read_until.side_effect = [OSError("private"), FRAME]
        with patch.dict(sys.modules, {"serial": serial, "serial.tools": tools}), patch.object(sys, "platform", "win32"):
            self.assertNotEqual(self.cli("--port", "COM6")[0], 0)
            serial.Serial.assert_not_called()
            status, text = self.cli("--port", "COM7")
            self.assertNotEqual(status, 0)
            self.assertNotIn("private", text)
            self.assertIn("DTR/RTS", text)
            self.assertFalse(self.path.exists())
            self.assertEqual(self.cli("--port", "COM7")[0], 0)
            self.assertEqual(channel.close.call_count, 2)
            self.assertFalse(channel.dtr)
            self.assertFalse(channel.rts)
            channel.write.assert_not_called()
            channel.read_until.assert_called_with(expected=b"\n", size=capture.MAX_FRAME + 1)
            self.assertEqual(serial.Serial.call_args.kwargs["timeout"], capture.TIMEOUT)

    def test_unavailable_optional_driver(self):
        with patch.dict(sys.modules, {"serial": None}), patch.object(sys, "platform", "win32"):
            status, text = self.cli("--port", "COM7")
        self.assertNotEqual(status, 0)
        self.assertIn("pyserial", text)
        self.assertFalse(self.path.exists())
