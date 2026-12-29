from pathlib import Path
import re
from unittest import TestCase
from unittest.mock import Mock

from robopilot.providers import Client
from robopilot.session import Session


class LessonTests(TestCase):
    def setUp(self):
        client = Client("openai", "test", "test", "unit-test-placeholder")
        client.send = Mock(side_effect=AssertionError("课程不可联网"))
        self.s = Session(client, db=":memory:", save_history=True)
        self.addCleanup(self.s.close)

    def test_local_reading_and_navigation_dont_replace_evidence(self):
        self.s.ask("/check 只检查内存")
        prior = self.s.ask("/evidence")
        index = self.s.ask("/learn")
        self.assertIn("第 20 章", index)
        first = self.s.ask("/learn 1")
        self.assertIn("大语言模型 API", first)
        self.assertIn("robopilot/providers.py", first)
        self.assertIn("第 2 章", self.s.ask("/learn next"))
        self.assertIn("第 1 章", self.s.ask("/learn prev"))
        self.assertEqual(prior, self.s.ask("/evidence"))
        self.assertEqual(self.s.turns, [])
        self.assertFalse(self.s.memory.sessions())
        self.s.client.send.assert_not_called()

    def test_offline_course_navigation_and_local_links(self):
        from tools.build_course import render
        page = render()
        self.assertEqual(page.count('<article id="ch'), 20)
        for index in range(1, 21):
            self.assertIn(f'href="#ch{index}"', page)
        for url in re.findall(r'href="([^"]+)"', page):
            self.assertTrue(url.startswith(("#ch", "../")))
        self.assertNotIn("{{", page)
        self.assertNotIn("<script src", page)
        self.assertIn("default-src 'none'", page)

    def test_lesson_source_files_and_prompts(self):
        from robopilot.lessons import chapters
        docs = Path(__file__).resolve().parents[1] / "docs"
        self.assertEqual(len(chapters()), 20)
        for n, (title, content) in enumerate(chapters(), 1):
            self.assertIn(title, self.s.ask(f"/learn {n}"))
            self.assertIn("面试", content)
            links = re.findall(r"\]\(([^)]+)\)", content)
            self.assertTrue(links)
            for name in links:
                path = (docs / name).resolve()
                self.assertTrue(path.is_relative_to(docs.parent) and path.is_file(), name)
        for key in ("0", "23", "2 3", "../private", "９"):
            self.assertIn("1 到 20", self.s.ask("/learn " + key))
        self.s.client.send.assert_not_called()
