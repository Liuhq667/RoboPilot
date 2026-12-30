import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from robopilot import __main__ as cli
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.transport import ChatError
from tools import verify_release


class BoundaryTests(TestCase):
    def session(self, **options):
        client = Client("openai", "test", "test", "unit-test-placeholder")
        client.send = Mock(side_effect=AssertionError("no network"))
        s = Session(client, db=":memory:", save_history=True, **options)
        self.addCleanup(s.close)
        return s

    def test_empty_registry_removes_commands_and_flags(self):
        s = self.session(adapters=())
        self.assertNotIn("H10", s.ask("/help") + s.ask("/sources"))
        self.assertIn("未知命令", s.ask("/h10"))
        self.assertIn("尚未选择", s.ask("/project"))
        with patch.object(cli, "BUILTINS", ()):
            with self.assertRaises(ChatError):
                cli.parse(["--h10", "unused"])
            self.assertEqual(cli.parse(["--project", "other"]).project, "other")
        s.client.send.assert_not_called()

    def test_another_adapter_is_local_and_project_selection_is_temporary(self):
        from robopilot.adapters import Adapter
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "main.py").write_text("from stable_baselines3 import SAC\nSAC()")
        other = root / "other"
        other.mkdir()
        reader = Mock(return_value={"说明": "local observation"})
        adapter = Adapter("lab", "Lab", "lab report", "/lab list", "lab dir",
                          lambda text: text[5:] if text.startswith("/lab ") else None,
                          reader, lambda data: data["说明"], lambda: None)
        s = self.session(adapters=(adapter,), lab_root=root, project_root=other)
        self.assertIn("/lab", s.ask("/help"))
        self.assertIn("Lab", s.ask("/sources"))
        self.assertIn("lab report", s.ask("/plan /lab list"))
        self.assertIn("SAC", s.ask("/lab framework"))
        self.assertEqual(s.project_root, other)
        reader.assert_not_called()
        self.assertEqual(s.ask("/lab list"), "local observation")
        reader.assert_called_once_with(root, "list")
        self.assertIn("仅本地", s.usage_line())
        self.assertNotIn("inspect_lab", s._tools())
        s.client.send.assert_not_called()
        self.assertFalse(s.turns)
        self.assertFalse(s.memory.sessions())
        with self.assertRaises(TypeError):
            self.session(adapters=(adapter,), other_root=root)
        with self.assertRaises(ValueError):
            self.session(adapters=(adapter, adapter))

    def test_generic_modules_do_not_depend_on_a_specific_adapter(self):
        root = Path(cli.__file__).parent
        for file in ("__main__", "session", "commands", "adapters", "agent_runtime", "request_policy",
                     "project_scan", "project_flow", "project_report", "project_review"):
            self.assertNotIn("h10", (root / (file + ".py")).read_text(encoding="utf8").lower(), file)

    def test_keyring_has_no_provider_dependency_even_inside_functions(self):
        root = Path(cli.__file__).parent
        for file in ("linux_keyring", "credentials"):
            tree = ast.parse((root / (file + ".py")).read_text(encoding="utf8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(node.module, "providers")
        from robopilot.credentials import validate_key
        with self.assertRaises(ChatError):
            validate_key("invalid")
        with self.assertRaises(ChatError):
            validate_key("sk-proj-test", "deepseek")

    def test_local_material_is_blocked_even_when_added_to_the_manifest(self):
        for path in ("docs/AGENT.md", "docs/LEARN_99.md", "docs/WALKTHROUGH.md", "tools/course.html",
                     "robopilot/lessons.py", "dist/RoboPilot-Guide.html"):
            with self.assertRaisesRegex(ValueError, "不能发布"):
                verify_release.check_files({path: b"text"})
        with self.assertRaisesRegex(ValueError, "不能发布"):
            verify_release.check_files({"docs/moved.md": "## 第 20 章".encode()})
