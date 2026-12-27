from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(sys.platform == "linux", "仅验证 Ubuntu 启动脚本")
class UbuntuLauncherTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        project = self.root / "project with spaces"
        python = project / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(
            '#!/bin/sh\n'
            'test -z "${PYTHONHOME+x}${PYTHONPATH+x}" || exit 9\n'
            'printf "%s\\000" "$@"\n',
            encoding="utf-8",
        )
        python.chmod(0o700)
        self.launcher = project / "robopilot-ubuntu.sh"
        shutil.copyfile(Path(__file__).resolve().parents[1] / self.launcher.name, self.launcher)

    def launch(self, *args):
        result = subprocess.run(
            ["/bin/sh", self.launcher, *args], cwd=self.root, capture_output=True, check=True, timeout=5,
            env={"PATH": "/usr/bin:/bin", "PYTHONHOME": "unused", "PYTHONPATH": "unused"},
        )
        received = result.stdout.decode("utf-8").split("\0")
        self.assertEqual(received[:5], ["-B", "-X", "utf8", "-m", "robopilot"])
        self.assertEqual(received[-1], "")
        return received[5:-1]

    def test_no_arguments_open_online_menu(self):
        self.assertEqual(self.launch(), ["--live", "--provider", "menu"])
        self.assertEqual(self.launch("--project", "/project folder"),
                         ["--live", "--provider", "menu", "--project", "/project folder"])

    def test_explicit_arguments_are_passed_through_unchanged(self):
        for args in (["--eval"], ["--stateless", "--ask", "/check 只看内存"],
                     ["--live", "--provider", "openai"], ["--plain"], ["--ask", ""]):
            with self.subTest(args=args):
                self.assertEqual(self.launch(*args), args)
