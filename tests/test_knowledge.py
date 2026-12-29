import importlib.util
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from robopilot import knowledge as kb


class BuiltinLibrary(unittest.TestCase):
    def test_top_hit_by_question(self):
        cases = [
            ("YOLOv8s 显存不足怎么办", "yolo", "GPU 显存不足"),
            ("YOLO 内存不足怎么办", "yolo", "系统内存"),
            ("怎样验证 PyTorch CUDA 可用", "yolo", "Python 环境"),
            ("数据集需要多少磁盘空间", "yolo", "磁盘"),
            ("ROS2 关节离线", "robot", "关节离线"),
            ("CANable 设备节点缺失", "robot", "CAN 总线"),
            ("末端执行器配置不匹配", "robot", "末端"),
            ("ROS 2 /diagnostics STALE", "robot", "ROS2"),
            ("双足轮腿 强化学习 模仿学习 策略部署", "locomotion", "强化学习"),
            ("RL 奖励涨了但跌倒率上升", "locomotion", "RL 奖励"),
            ("IL 示教数据泄漏和 episode 重叠", "locomotion", "IL 示教"),
            ("训练损失下降，验证损失反而上升", "locomotion", "行为克隆"),
            ("观测维度和动作维度不匹配", "locomotion", "观测维度"),
            ("策略部署延迟超出控制周期", "locomotion", "策略部署延迟"),
            ("仿真到真实的差异与轮胎打滑", "locomotion", "仿真到真实"),
        ]
        for query, name, title in cases:
            with self.subTest(query=query):
                hits = kb.search(query)["结果"]
                self.assertTrue(1 <= len(hits) <= 3)
                self.assertTrue(hits[0]["来源"].startswith(f"knowledge/{name}.md#{title}"))
                self.assertTrue(hits[0]["内容"])
                scores = [item["分数"] for item in hits]
                self.assertEqual(scores, sorted(scores, reverse=True))
                self.assertTrue(all(0 < score <= 1 for score in scores))

    def test_empty_and_invalid_questions(self):
        self.assertEqual(kb.search("月球表面重力")["结果"], [])
        for query in (None, " ", "a" * 513, "sk-" + "x" * 20, "显存\x1b"):
            result = kb.search(query)
            self.assertIn("错误", result)
            self.assertEqual(result["结果"], [])

    def test_skills_and_invalid_names(self):
        catalog = kb.load_skills()
        for name, tool in (("robot", "read_robot_status"), ("yolo", "get_gpu_info"),
                           ("locomotion", "inspect_training_run")):
            skill = kb.get_skill(name)
            self.assertEqual(skill["说明"], catalog[name])
            self.assertIn(tool, skill["步骤"][0])
            self.assertEqual(skill["来源"], f"skills/{name}.md")
        for name in (None, "not_a_skill", "../skills/yolo", r"..\skills\robot", "robot.md", "x" * 33):
            self.assertIn("错误", kb.get_skill(name))

    def test_python_fallback(self):
        with patch.dict(sys.modules, {"faiss": None}):
            answer = kb.search("CUDA OOM")
        self.assertIn("Python", answer["检索方式"])
        self.assertIn("batch", answer["结果"][0]["内容"])

    @unittest.skipUnless(importlib.util.find_spec("faiss"), "未安装可选 FAISS 后端")
    def test_faiss_matches_fallback(self):
        query = "机器人 ROS2 电机异常 关节离线"
        result = kb.search(query)
        self.assertIn("FAISS", result["检索方式"])
        with patch.dict(sys.modules, {"faiss": None}):
            baseline = kb.search(query)
        self.assertEqual(result["结果"], baseline["结果"])


class TemporaryLibrary(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.docs = self.root / "knowledge"
        self.skills = self.root / "skills"
        self.docs.mkdir()
        self.skills.mkdir()
        self.enterContext(patch.object(kb, "ROOT", self.root))

    def test_markdown_is_reloaded_and_only_valid_sections_are_read(self):
        self.assertEqual(kb.search("离线")["结果"], [])
        note = self.docs / "new.md"
        note.write_text("# 例子\n\n## 离线\n\n第一段\n第二段\n\n## 太长\n" + "x" * 481,
                        encoding="utf-8-sig")
        hits = kb.search("离线")["结果"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["内容"], "第一段 第二段")
        note.write_text("## 离线\n新内容", encoding="utf-8")
        self.assertEqual(kb.search("离线")["结果"][0]["内容"], "新内容")

    def test_skip_malformed_private_and_oversized_files(self):
        (self.docs / "binary.md").write_bytes(b"\xff\xfe")
        (self.docs / "big.md").write_bytes(b"## data\ntext\n" + b"x" * kb.MAX_BYTES)
        (self.docs / "note.md").write_text("## data\ntext\n## other\nsk-" + "k" * 16, encoding="utf-8")
        (self.docs / "hidden.txt").write_text("## data\ntext", encoding="utf-8")
        (self.skills / "note.md").write_text("# 条目\n1. 密码=notreal", encoding="utf-8")
        (self.skills / "bad.md").write_text("# 条目\n2. 顺序不对", encoding="utf-8")
        (self.skills / "good.md").write_text("# 条目\n1. 核对结果", encoding="utf-8")
        self.assertEqual(kb.search("data")["结果"], [])
        self.assertEqual(kb.load_skills(), {"good": "条目"})

    def test_document_index_reused_without_storing_questions_or_plaintext(self):
        (self.docs / "note.md").write_text("## compass\nsolemarker north engine", encoding="utf8")
        self.assertEqual(kb.search("north")["结果"][0]["内容"], "solemarker north engine")
        with patch.object(kb, "_terms", wraps=kb._terms) as tokenize:
            answer = kb.search("engine unrelatedquery")
            answer["结果"][0]["内容"] = "modified"
            self.assertEqual(kb.search("compass")["结果"][0]["内容"], "solemarker north engine")
            self.assertEqual(tokenize.call_count, 2)
        for marker in ("solemarker", "unrelatedquery", "compass"):
            self.assertNotIn(marker, repr(kb._INDEX))

    def test_same_size_and_time_content_replacement_rename_and_delete(self):
        path = self.docs / "note.md"
        path.write_text("## motors\nsouth", encoding="utf8")
        old = path.stat()
        self.assertTrue(kb.search("south")["结果"])
        path.write_text("## motors\nnorth", encoding="utf8")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertFalse(kb.search("south")["结果"])
        self.assertTrue(kb.search("north")["结果"])
        other = path.rename(self.docs / "other.md")
        self.assertFalse(kb.search("note")["结果"])
        self.assertEqual(kb.search("other")["结果"][0]["来源"], "knowledge/other.md#motors")
        other.unlink()
        self.assertFalse(kb.search("north")["结果"])

    def test_prior_valid_content_then_training_data_or_key_cannot_be_replayed(self):
        path = self.docs / "cached.md"
        skill = self.skills / "cached.md"
        path.write_text("## motor\ncheck", encoding="utf8")
        skill.write_text("# 电机\n1. 检查", encoding="utf8")
        self.assertTrue(kb.search("motor")["结果"])
        self.assertIn("cached", kb.load_skills())
        for private in ("step,mean_return\n1,3", "sk-" + "y" * 22):
            path.write_text("## motor\n" + private, encoding="utf8")
            skill.write_text("# 电机\n1. " + private, encoding="utf8")
            self.assertFalse(kb.search("motor")["结果"])
            self.assertFalse(kb.load_skills())
            self.assertIn("错误", kb.get_skill("cached"))

    def test_skill_catalog_revalidates_bytes_and_is_not_mutable_by_callers(self):
        path = self.skills / "active.md"
        path.write_bytes("  \r\n  # 提示\r\n1. 查看状态".encode("utf-8-sig"))
        old = path.stat()
        catalog = kb.load_skills()
        self.assertEqual(catalog, {"active": "提示"})
        catalog["active"] = "spoofed"
        with patch.object(kb, "safe_text", wraps=kb.safe_text) as validate:
            self.assertEqual(kb.load_skills(), {"active": "提示"})
            validate.assert_not_called()
        path.write_bytes("  \r\n  # 新版\r\n1. 复核状态".encode("utf-8-sig"))
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(kb.load_skills(), {"active": "新版"})
        self.assertEqual(kb.get_skill("active")["步骤"], ["复核状态"])
        self.assertNotIn("复核状态", repr(kb._INDEX))

    def test_ties_section_cap_and_mixed_line_endings(self):
        source = "## sample\nfirst row\r\nsecond line\r\n" * 128 + "## outsider\nlast"
        (self.docs / "notes.md").write_bytes(source.encode("utf-8-sig"))
        answer = kb.search("sample")["结果"]
        self.assertEqual(len(answer), 3)
        self.assertEqual(answer[0]["内容"], "first row second line")
        self.assertFalse(kb.search("outsider")["结果"])
        with patch.dict(sys.modules, {"faiss": None}):
            self.assertEqual(kb.search("sample")["结果"], answer)

    def test_replaced_document_is_not_read_through_prior_stat(self):
        note = self.docs / "motor.md"
        note.write_text("## motor\noriginal", encoding="utf8")
        replacement = self.root / "replacement"
        replacement.write_text("## motor\nswitched", encoding="utf8")
        self.assertTrue(kb.search("motor")["结果"])
        original = os.open

        def swap(file, *args, **kwargs):
            if Path(file).name == note.name:
                replacement.replace(note)
            return original(file, *args, **kwargs)

        with patch.object(os, "open", side_effect=swap):
            self.assertFalse(kb.search("motor")["结果"])
        self.assertEqual(kb.search("motor")["结果"][0]["内容"], "switched")

    def test_skip_links_before_open(self):
        note = self.docs / "linked.md"
        note.write_text("## 离线\n内部记录", encoding="utf-8")
        for metadata in (
            SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2),
            SimpleNamespace(st_mode=stat.S_IFLNK),
            SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT),
        ):
            with patch.object(os, "lstat", return_value=metadata):
                self.assertEqual(kb.search("离线")["结果"], [])
