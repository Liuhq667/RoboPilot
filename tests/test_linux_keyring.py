import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from robopilot import providers
from robopilot.profiles import ProfileStore
from robopilot.transport import ChatError


@unittest.skipUnless(sys.platform == "linux", "Linux 桌面密钥环")
class DesktopCredentialTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": str(self.base), "OPENAI_API_KEY": "never-forward"}))
        self.enterContext(patch("robopilot.profiles.discover", return_value=["model-a", "model-b"]))
        self.enterContext(patch("robopilot.providers.read_api_key", side_effect=AssertionError("不应提示")))
        self.run = self.enterContext(patch("subprocess.run", side_effect=self.process))
        self.secrets = {}
        self.secret = "unit-test-placeholder"
        self.store = ProfileStore()

    def process(self, args, *, input, env, **kwargs):
        self.assertEqual(args[:3], ["/usr/bin/python3", "-I", "-B"])
        self.assertNotIn(self.secret, repr(args))
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertFalse(kwargs.get("shell"))
        method, target, key = input.split(b"\n", 2)
        self.assertTrue(target.startswith(b"connections/openai/"))
        if method == b"set":
            self.secrets[target] = key
        elif method == b"delete":
            self.secrets.pop(target, None)
        value = self.secrets.get(target, b"") if method == b"read" else b""
        return subprocess.CompletedProcess(args, 0, value)

    def form(self, key=None):
        return dict(provider="openai", api_key=key or self.secret, model="model-a", save=True)

    def test_test_button_never_saves_and_restart_restores_only_correct_profile(self):
        self.assertEqual(self.store.path, self.base / "robopilot" / "connections.sqlite3")
        self.assertEqual(self.store.profiles(), [])
        self.assertIn("目录连接成功", self.store.test_api(self.form()))
        self.assertFalse(self.store.path.exists())
        self.run.assert_not_called()
        first = self.store.add_api(self.form())
        second = self.store.add_api(self.form("second-placeholder"))
        self.assertNotEqual(first.profile_id, second.profile_id)
        self.assertEqual(len(self.secrets), 2)
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.store.path.parent.stat().st_mode), 0o700)
        self.assertNotIn(self.secret.encode(), self.store.path.read_bytes())
        self.assertNotIn(b"second-placeholder", self.store.path.read_bytes())
        self.store.pick(first.profile_id, "model-b")
        new = ProfileStore()
        recent = new.profiles()[0]
        self.assertEqual(recent["model"], "model-b")
        self.assertEqual(new.pick(recent["id"], recent["model"]).key, self.secret)
        new.delete(first.profile_id)
        self.assertEqual(len(self.secrets), 1)
        self.assertEqual(new.pick(second.profile_id, "model-a").key, "second-placeholder")

    def test_failed_save_and_delete_preserve_directory_consistency(self):
        c = self.store.add_api(self.form())
        self.run.side_effect = lambda *a, **k: subprocess.CompletedProcess([], 3, self.secret.encode())
        with self.assertRaisesRegex(ChatError, "密钥环") as error:
            self.store.add_api(self.form())
        self.assertNotIn(self.secret, str(error.exception))
        with self.assertRaises(ChatError):
            self.store.delete(c.profile_id)
        self.assertEqual([p["id"] for p in self.store.profiles()], [c.profile_id])
        self.assertNotIn(self.secret.encode(), self.store.path.read_bytes())

    def test_no_implicit_storage_or_binding_to_cli(self):
        self.assertIsNone(providers._vault("openai"))
        self.assertIsNone(self.store.add_api(dict(provider="openai", api_key=self.secret)).profile_id)
        self.run.assert_not_called()
        self.assertFalse(self.store.profiles())

    def test_missing_or_locked_desktop_never_falls_back_to_plaintext(self):
        for exc in (FileNotFoundError(self.secret), subprocess.TimeoutExpired("test", 3)):
            self.run.side_effect = exc
            with self.assertRaisesRegex(ChatError, "密钥环") as error:
                self.store.add_api(self.form())
            self.assertNotIn(self.secret, str(error.exception))
            self.assertFalse(self.store.profiles())
            self.assertFalse(self.secrets)

    def test_refuses_linked_or_public_directory_before_secret_write(self):
        directory = self.base / "robopilot"
        directory.mkdir(mode=0o700)
        directory.chmod(0o755)
        with self.assertRaises(ChatError):
            self.store.add_api(self.form())
        directory.chmod(0o700)
        self.store.path.symlink_to(self.base / "elsewhere")
        with self.assertRaises(ChatError):
            self.store.add_api(self.form())
        self.run.assert_not_called()
