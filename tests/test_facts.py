import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from robopilot.providers import Client
from robopilot.session import Session
from robopilot.transport import ChatError
from tests.test_graph import STOP


class FactTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "memory.db"
        self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection", side_effect=AssertionError))

    def live(self, profile="first"):
        client = Client("deepseek", "deepseek-flash", "mock", "private-placeholder")
        client.profile_id = profile
        client.send = Mock(return_value=STOP)
        s = Session(client, db=self.path)
        self.addCleanup(s.close)
        return s

    def test_reopen_update_delete_and_scopes(self):
        s = self.live()
        s.ask("/remember 习惯先看结论")
        self.assertIn("F1", s.ask("/remember 设备 训练机 = RTX 3060"))
        self.assertIn("已存在", s.ask("/remember 设备 训练机 = RTX 3060"))
        s.ask("/new")
        restart = self.live()
        self.assertIn("3060", restart.ask("/recall 显卡"))
        self.assertIn("第 2 版", restart.ask("/remember 设备 训练机 = RTX 4060"))
        self.assertNotIn("3060", restart.ask("/memory"))
        other = self.live("other")
        self.assertNotIn("4060", other.ask("/memory"))
        self.assertIn("未找到", other.ask("/forget F1"))
        self.assertIn("4060", s.ask("/memory"))
        self.assertIn("已删除", s.ask("/forget f1"))
        self.assertIn("习惯", s.ask("/memory"))
        self.assertNotIn("4060", restart.ask("/memory"))
        s.client.send.assert_not_called()

    def test_only_ranked_facts_reach_live_question_and_local_is_isolated(self):
        s = self.live()
        s.ask("/remember 故障 左腿 = 陀螺仪偏置")
        s.ask("/remember 项目 导航 = 走廊测试")
        for n in range(5):
            s.ask(f"/remember 设备 开发机{n} = RTX 4060 笔记本{n}")
        s.ask("/check 你好")
        self.assertNotIn("笔记本", str(s.last))
        self.assertIn("偏置", s.ask("/recall IMU"))
        s.client.send.assert_not_called()
        s.ask("显卡适合训练吗")
        prompt = s.client.send.call_args.args[0]["messages"][-1]["content"]
        self.assertEqual(prompt.count("笔记本"), 3)
        self.assertNotIn("走廊", prompt)
        self.assertNotIn("偏置", prompt)
        self.assertIn("召回记忆", s.ask("/trace"))
        self.assertNotIn("笔记本", s.ask("/trace"))

    def test_invalid_or_secret_fact_is_never_saved(self):
        s = self.live()
        for value in ("设备 主机", "设备 = 问题", "设备 主机 = ", "故障 串口 = private-placeholder",
                      "方案 过热 = " + "x"*241, "项目 训练 = sk-" + "x"*26):
            with self.assertRaises(ChatError):
                s.ask("/remember " + value)
        self.assertEqual(s.memory.facts(), [])
        self.assertNotIn(s.client.key.encode(), self.path.read_bytes())
