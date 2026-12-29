import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from robopilot import project_files as source


class ProjectFilesTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.base / "我的 项目"
        self.root.mkdir()

    def write(self, name, data="raise RuntimeError('never execute')"):
        file = self.root / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(data, encoding="utf-8")
        return file

    def test_nested_sources_manifests_and_order(self):
        names = ["代码/core/training/sim/train_agent.py", "agent/__init__.py", "utils.py",
                 "requirements-dev.txt", "setup.cfg", "pyproject.toml", "environment.yaml"]
        for name in names:
            self.write(name)
        self.write("README.md")
        self.write("logs/training.py")
        self.write("train_agent.ipynb")
        scan = source.inventory(self.root)
        self.assertCountEqual(scan.files, names)
        self.assertLess(scan.files.index(names[0]), scan.files.index("utils.py"))
        self.assertEqual(scan.root, self.root)
        self.assertFalse(scan.limited)
        self.assertIn("never execute", source.read_text(scan, names[0]))

    def test_private_binary_and_output_files_are_not_exposed(self):
        for sub in ("data", "datasets", "training_data", "train-data", "logs", "runs", "results",
                    "handoff_results", "checkpoints", "weights", "models/cache", ".robopilot", ".git",
                    ".venv", "venv", "site-packages", "tests", "fixtures", "__pycache__", "wandb"):
            self.write(f"{sub}/train.py")
        for name in ("config.env", ".env.py", ".token.py", "user.credentials.py", "API_KEYS.py",
                     "password.py", "private_key.py", "secret.py", "test_agent.py", "foo_test.py",
                     "params.json", "main.ckpt", "weights.pt", "dataset.csv", "prompt.md", "replay.npz"):
            self.write(name)
        if os.name == "posix":
            for name in ("[link].py", "a\\b.py", "bad\nname.py", "bad\u202ename.py"):
                self.write(name)
            os.mkfifo(self.root / "pipe.py")
        self.assertEqual(source.inventory(self.root).files, [])

    def test_no_links_or_traversal_even_after_scan(self):
        outside = self.write("../external/serial.py")
        file = self.write("src/train.py")
        index = source.inventory(self.root)
        for name in ("../external/serial.py", str(outside), "src/../src/train.py", "future.py"):
            with self.assertRaises((OSError, ValueError)):
                source.read_text(index, name)
        try:
            (self.root / "jump").symlink_to(outside.parent, target_is_directory=True)
            (self.root / "link.py").symlink_to(outside)
            (self.root / "hard.py").hardlink_to(outside)
        except OSError:
            self.skipTest("需要本机链接支持")
        self.assertEqual(source.inventory(self.root).files, ["src/train.py"])
        with self.assertRaises((OSError, ValueError)):
            source.inventory(self.root / "jump")
        file.unlink()
        file.hardlink_to(outside)
        with self.assertRaises((OSError, ValueError)):
            source.read_text(index, "src/train.py")
        file.unlink()
        file.parent.rmdir()
        file.parent.symlink_to(outside.parent, target_is_directory=True)
        outside.rename(outside.parent / file.name)
        with self.assertRaises((OSError, ValueError)):
            source.read_text(index, "src/train.py")

    def test_root_scope_is_not_the_whole_computer(self):
        nested = self.write("secrets/nested/train.py")
        for root in (Path.home(), Path.home().parent, Path(self.root.anchor), self.root / "missing",
                     nested, nested.parent, "", "//external/remote"):
            with self.subTest(root=root), self.assertRaises((OSError, ValueError)):
                source.inventory(root)

    def test_models_separate_from_code_and_geometry_is_not_loaded(self):
        self.write("assets/model.xml", "<mujoco/>")
        mesh = self.write("assets/shape.msh")
        mesh.write_bytes(b"\x00\xfe")
        self.write("assets/empty.obj", "")
        self.write("assets/secret.xml")
        self.write("logs/dump.xml")
        self.write("logs/shape.stl")
        self.write("assets/replay.bin")
        self.write("assets/model.py")
        self.write("robot/pyvenv.cfg")
        self.write("robot/tool.py")
        scan = source.inventory(self.root)
        self.assertEqual(scan.files, ["assets/model.py"])
        self.assertEqual(source.read_model(scan, "assets/model.xml"), "<mujoco/>")
        self.assertTrue(source.has_mesh(scan, "assets/shape.msh"))
        for name in ("assets/empty.obj", "logs/shape.stl", "assets/replay.bin", "../assets/shape.msh",
                     str(mesh), "assets//shape.msh", "assets\\shape.msh", "assets/model.xml", "missing.obj"):
            self.assertFalse(source.has_mesh(scan, name))
        for name in ("assets/model.py", "assets/secret.xml", "logs/dump.xml", "./assets/model.xml",
                     "assets/../assets/model.xml", str(mesh.with_name("model.xml"))):
            with self.assertRaises(ValueError):
                source.read_model(scan, name)
        try:
            (self.root / "link").symlink_to(mesh.parent, target_is_directory=True)
            (self.root / "alias.obj").hardlink_to(mesh)
        except OSError:
            self.skipTest("需要本机链接支持")
        self.assertFalse(source.has_mesh(scan, "link/shape.msh"))
        self.assertFalse(source.has_mesh(scan, "alias.obj"))
        with self.assertRaises(ValueError):
            source.read_model(scan, "link/model.xml")

    def test_files_that_grow_after_inventory_cannot_bypass_project_byte_budget(self):
        small = self.write("a.py", "a")
        self.write("b.py", "b")
        with patch.object(source, "MAX_BYTES", 2):
            index = source.inventory(self.root)
            small.write_text("oversized")
            with self.assertRaises(ValueError):
                source.read_text(index, "a.py")

    def test_streaming_scan_refuses_replaced_folder_and_file_links(self):
        external = self.write("../outside/other.py")
        inner = self.write("src/other.py")
        first = self.write("main.py")
        index = source.inventory(self.root)
        try:
            first.unlink()
            first.hardlink_to(external)
            inner.parent.rename(self.root / "original")
            inner.parent.symlink_to(external.parent, target_is_directory=True)
        except OSError:
            self.skipTest("需要本机链接支持")
        self.assertEqual(dict(source.sources(index)), {"main.py": None, "src/other.py": None})

    def test_limits_and_binary_recheck(self):
        file = self.write("train.py", "ok")
        index = source.inventory(self.root)
        for data in (b"\xff\xfe", b"\x00bad", b"x" * (source.MAX_FILE + 1)):
            file.write_bytes(data)
            with self.assertRaises((ValueError, OSError)):
                source.read_text(index, "train.py")
        self.assertTrue(source.inventory(self.root).limited)
        self.write("src/ppo.py")
        self.write("src/helper.py")
        with patch.object(source, "MAX_FILES", 1):
            scan = source.inventory(self.root)
            self.assertTrue(scan.limited)
            self.assertLessEqual(len(scan.files), 1)
        with patch.object(source, "MAX_ENTRIES", 1):
            self.assertTrue(source.inventory(self.root).limited)
        with patch.object(source, "MAX_BYTES", 3):
            self.assertEqual(source.inventory(self.root).files, [])
        with patch.object(source, "MAX_DEPTH", 0):
            self.assertTrue(source.inventory(self.root).limited)
