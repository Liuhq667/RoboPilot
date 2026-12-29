import asyncio
import threading
import unittest
from unittest.mock import patch

from textual.events import Paste
from textual.widgets import Markdown, Static

from robopilot.transport import ChatError
from robopilot.operations import CHECK_PROMPT, CHECK_TOOLS
from robopilot.providers import Client
from robopilot.privacy import safe_text
from robopilot.session import Session
from robopilot.ui import BLOCKED, PilotApp, parser
from tests.support import fixture_session


class FakeSession:
    mode = "offline"
    source = "off"
    model = "离线规则"
    safe = staticmethod(safe_text)
    reply = ("### 检测结果\n\n| 位置 | 检测结果 |\n|---|---|\n| 左臂 3、4 | 无应答 |\n\n"
             "```python\nprint(8, 10)\n```")

    def __init__(self):
        self.calls = []
        self.release = threading.Event()
        self.release.set()

    def commands(self):
        return "使用 /tools 查看工具。"

    def ask(self, text, emit):
        self.calls.append(text)
        if text in ("/new", "/clear"):
            return "已开始新对话。"
        emit("决策 · 第 1 轮")
        emit("执行 · diagnose_robot()")
        self.release.wait(timeout=5)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


async def send(app, pilot, question="机器人诊断"):
    app.prompt.value = question
    await pilot.click("#send")


async def completed(app, pilot):
    await app.workers.wait_for_complete()
    await pilot.pause()


class PilotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.session = FakeSession()
        self.app = PilotApp(self.session)

    async def test_real_session_locomotion_and_evidence(self):
        session = fixture_session()
        self.addCleanup(session.close)
        app = PilotApp(session)
        async with app.run_test(size=(128, 40)) as pilot:
            await send(app, pilot, "分析训练摘要，检查强化学习、模仿学习和策略部署。")
            await completed(app, pilot)
            self.assertEqual(session.last["rounds"], 3)
            self.assertIn("本地训练摘要", app.query_one(Markdown).source)
            self.assertIn("观测维度不匹配", app.query_one(Markdown).source)
            app.prompt.value = "/evidence"
            await pilot.press("enter")
            await completed(app, pilot)
            self.assertIn("inspect_training_run", list(app.query(Markdown))[-1].source)
            self.assertFalse(session.turns)

    async def test_chat_first_and_direct_diagnosis(self):
        session = fixture_session()
        self.addCleanup(session.close)
        app = PilotApp(session)
        async with app.run_test(size=(80, 24)) as pilot:
            self.assertIn("RoboPilot", app.query_one("#brand", Static).content)
            self.assertFalse(app.query("#home Button"))
            self.assertTrue(app.prompt.has_focus)
            self.assertLess(app.prompt.region.y, 18)
            await pilot.press("f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8")
            self.assertEqual(len(app.screen_stack), 1)
            self.assertFalse(app.query(Markdown))
            self.assertEqual(app.prompt.value, "")
            app.prompt.value = CHECK_PROMPT
            self.assertFalse(session.turns)
            with patch("robopilot.pc_tools.get_cpu_temperature", return_value={"CPU 温度 (°C)": None}), \
                    patch.dict("robopilot.pc_tools.TOOLS", {
                    "get_cpu_info": (lambda: {"型号": "测试处理器"}, "CPU"),
                    "get_memory_info": (lambda: {"内存": "测试内存"}, "内存")}):
                await pilot.press("enter")
                await completed(app, pilot)
            self.assertEqual({key for key, _ in session.last["evidence"]}, set(CHECK_TOOLS))
            self.assertIn("左轮反馈超时", app.query_one(Markdown).source)
            self.assertTrue(app.prompt.has_focus)

    async def test_direct_local_analysis_works_without_api(self):
        from unittest.mock import Mock
        session = fixture_session(store=Mock(profiles=Mock(return_value=[])))
        self.addCleanup(session.close)
        app = PilotApp(session, chat_first=True)
        async with app.run_test(size=(90, 26)) as pilot:
            self.assertTrue(app.query_one("#add-api").display)
            await send(app, pilot, "/check Sim2Real 检查")
            await completed(app, pilot)
            self.assertIn("Sim2Real 合成样例", app.query_one(Markdown).source)
            self.assertIn("12.4 ms", app.query_one(Markdown).source)
            self.assertIn("本地", app.query_one("#status", Static).content)
            self.assertIn("1 项", app.query_one("#status", Static).content)
            self.assertFalse(app.query_one("#rail").display)
            await pilot.click("#trace-button")
            self.assertTrue(app.query_one("#rail").display)
            self.assertIn("sim2real", " ".join(item.content.lower() for item in app.query(".step")))
            self.assertFalse(session.turns)

    async def test_compact_branding_and_billing(self):
        session = Session(Client("qwen", "qwen-long-model-identifier-for-compact-screens", "test", "sample-fake-key"), db=":memory:")
        self.addCleanup(session.close)
        app = PilotApp(session)
        async with app.run_test(size=(80, 24)) as pilot:
            for width, height in ((80, 24), (48, 17), (42, 14), (32, 13)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                with self.subTest(size=(width, height)):
                    self.assertIn("RoboPilot", app.query_one("#brand", Static).content)
                    self.assertIn("在线计费", app.query_one("#mode", Static).content)
                    screen = "\n".join(row.text for row in app.screen._compositor.render_strips())
                    for label in ("发送", "在线计费", "设置"):
                        self.assertIn(label, screen)
                    for control in ("#settings-button", "#models-button", "#send", "#prompt"):
                        b = app.query_one(control).region
                        self.assertTrue(0 <= b.x < b.right <= width and 0 <= b.y < b.bottom <= height, (control, b))
            self.assertTrue(await pilot.click("#models-button"))
            self.assertEqual(len(app.screen_stack), 2)
            await pilot.press("escape")
            self.assertFalse(session.turns)

    async def test_empty_desk_centers_prompt_and_shows_whole_send_button(self):
        async with self.app.run_test(size=(128, 36)) as pilot:
            for width, height in ((128, 36), (80, 24), (42, 14), (32, 13)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                screen = "\n".join(row.text for row in self.app.screen._compositor.render_strips())
                with self.subTest(width=width):
                    self.assertIn("发送", screen)
                    box = self.app.query_one("#composer").region
                    self.assertLessEqual(abs(box.x + box.right - width), 1)

    async def test_local_check_does_not_claim_online_model_replied(self):
        session = fixture_session(Client("qwen", "qwen-plus", "test", "sample-fake-key"))
        self.addCleanup(session.close)
        app = PilotApp(session)
        with patch("robopilot.providers.post_chat", side_effect=AssertionError("不应联网")):
            async with app.run_test() as pilot:
                await send(app, pilot, "不要联网，检查机器人状态")
                await completed(app, pilot)
                self.assertNotIn("接口返回", app.query_one(".role", Static).content)
                self.assertIn("本地", app.query_one("#status", Static).content)
                self.assertFalse(session.turns)

    async def test_live_model_label_and_switch_selector(self):
        session = Session(Client("qwen", "qwen-plus", "test", "sample-fake-key"), db=":memory:")
        self.addCleanup(session.close)
        app = PilotApp(session)
        payload = {"model": "qwen-plus-snapshot",
                   "choices": [{"message": {"role": "assistant", "content": "你好"}}]}
        with patch("robopilot.providers.post_chat", return_value=payload) as fake:
            async with app.run_test(size=(124, 36)) as pilot:
                self.assertIn("qwen-plus", app.query_one("#mode", Static).content)
                app.prompt.value = "你好"
                await pilot.press("enter")
                await completed(app, pilot)
                self.assertIn("接口返回 qwen-plus-snapshot", app.query_one(".role", Static).content)
                app.prompt.value = "/model qwen-flash"
                await pilot.press("enter")
                await completed(app, pilot)
                self.assertIn("qwen-flash", app.query_one("#mode", Static).content)
                await pilot.click("#models-button")
                self.assertTrue(app.is_running)
                await pilot.press("escape")
                self.assertEqual(len(app.screen_stack), 1)
                await pilot.click("#models-button")
                await pilot.press("q", "w", "e", "n", "-", "p", "l", "u", "s", "enter")
                await completed(app, pilot)
                self.assertEqual(session.model, "qwen-plus")
                self.assertEqual(len(session.turns), 1)
                await pilot.click("#models-button")
                await pilot.click("#manage")
                self.assertTrue(app.is_running)
                await pilot.press("escape")
            self.assertIsNone(app.return_value)
            fake.assert_called_once()

    async def test_live_only_submits_on_explicit_send(self):
        self.session.mode = "live"
        app = self.app
        async with app.run_test(size=(116, 30)) as pilot:
            self.assertIn("计费", app.query_one("#mode", Static).content)
            app.prompt.value = "检查训练摘要"
            await pilot.press("f2", "f3", "f5")
            self.assertEqual(app.prompt.value, "检查训练摘要")
            self.assertEqual(self.session.calls, [])
            await pilot.click("#send")
            await completed(app, pilot)
            self.assertEqual(self.session.calls, ["检查训练摘要"])
            self.assertEqual(app.steps, 2)
            self.assertFalse(app.query_one("#rail").display)
            await pilot.click("#trace-button")
            self.assertTrue(app.log_view.display)
            self.assertTrue(app.query_one("#rail").display)
            self.assertTrue(app.query("MarkdownTable"))
            self.assertTrue(app.query("MarkdownFence"))
            self.assertTrue(app.prompt.has_focus)

    async def test_scrolling_resize_and_trace(self):
        self.session.reply = "\n\n".join(f"结果 {n}" for n in range(30))
        app = self.app
        async with app.run_test(size=(120, 34)) as pilot:
            await send(app, pilot)
            await completed(app, pilot)
            screen = "\n".join(row.text for row in app.screen._compositor.render_strips())
            self.assertIn("机器人诊断", screen)
            self.assertIn("结果 0", screen)
            await pilot.resize_terminal(42, 14)
            await pilot.pause()
            self.assertFalse(app.query_one("#rail").display)
            self.assertTrue(await pilot.click("#trace-button"))
            self.assertFalse(app.log_view.display)
            self.assertTrue(app.query_one("#rail").display)
            self.assertTrue(await pilot.click("#trace-button"))
            app.log_view.scroll_page_down(animate=False)
            await pilot.pause()
            self.assertTrue(app.log_view.display)
            self.assertGreater(app.log_view.scroll_y, 0)

    async def test_worker_reports_progress_before_it_returns(self):
        self.session.release.clear()
        app = self.app
        async with app.run_test() as pilot:
            try:
                await send(app, pilot)
                for _ in range(50):
                    if app.steps == 2:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(app.steps, 2)
                self.assertTrue(app.busy)
                self.assertTrue(app.prompt.disabled)
                self.assertIn("检查关节和末端配置", app.query_one("#status", Static).content)
                self.assertIn("diagnose_robot()", " ".join(step.content for step in app.query(".step")))
                await pilot.press("enter")
            finally:
                self.session.release.set()
            await completed(app, pilot)
            self.assertEqual(len(self.session.calls), 1)
            self.assertFalse(app.busy)

    async def test_commands_and_draft(self):
        app = self.app
        async with app.run_test() as pilot:
            app.prompt.value = "我的草稿"
            await pilot.press("f1", "f2")
            self.assertEqual(app.prompt.value, "我的草稿")
            self.assertEqual(self.session.calls, [])
            self.assertFalse(app.query(Markdown))
            await pilot.press("enter")
            await completed(app, pilot)
            self.assertEqual(len(app.query(Markdown)), 1)
            for command in ("/clear", "/new"):
                if command == "/new":
                    app.prompt.value = "未发送的下一条"
                    self.assertTrue(await pilot.click("#new-chat"))
                else:
                    app.prompt.value = command
                    await pilot.press("enter")
                await completed(app, pilot)
                if command == "/new":
                    self.assertEqual(app.prompt.value, "未发送的下一条")
                    self.assertTrue(app.query_one("#home").display)
                    self.assertFalse(app.query(Markdown))
                else:
                    self.assertEqual(len(app.query(Markdown)), 1)
                self.assertEqual(len(app.query(".question")), 0)
                self.assertEqual(app.steps, 0)
            app.prompt.value = "/exit"
            await pilot.press("enter")
        self.assertEqual(self.session.calls, ["我的草稿", "/clear", "/new"])

    async def test_stop_button_interrupts_later_steps_and_exit_notifies_session(self):
        interrupts = []

        def cancel():
            interrupts.append(True)
            self.session.reply = ChatError("已取消后续调用。")
            self.session.release.set()

        self.session.cancel = cancel
        self.session.release.clear()
        app = self.app
        async with app.run_test() as pilot:
            await send(app, pilot)
            self.assertTrue(app.busy)
            self.assertTrue(await pilot.click("#stop"))
            await completed(app, pilot)
            self.assertEqual(interrupts, [True])
            self.assertTrue(app.prompt.has_focus)
            self.assertIn("已取消", app.query_one(".error", Static).content)
            app.prompt.value = "/exit"
            await pilot.press("enter")
        self.assertGreaterEqual(len(interrupts), 3)

    async def test_errors_do_not_print_raw_exceptions(self):
        app = self.app
        async with app.run_test() as pilot:
            for failure in (ValueError("不应显示"), ChatError("网络不可用")):
                self.session.reply = failure
                await send(app, pilot)
                await completed(app, pilot)
                self.assertTrue(app.prompt.has_focus)
            errors = [item.content for item in app.query(".error")]
            self.assertNotIn("不应显示", "".join(errors))
            self.assertIn("网络不可用", errors)
            self.session.reply = "已恢复"
            await send(app, pilot)
            await completed(app, pilot)
            self.assertEqual(app.query_one(Markdown).source, "已恢复")

    async def test_offline_graph_and_archive_switch(self):
        session = fixture_session(save_history=True)
        self.addCleanup(session.close)
        app = PilotApp(session)
        async with app.run_test(size=(120, 32)) as pilot:
            await send(app, pilot, "分析训练摘要，检查强化学习、模仿学习和策略部署。")
            await completed(app, pilot)
            self.assertIn("训练与部署", app.query_one(Markdown).source)
            self.assertIn("inspect_training_run", " ".join(session.events))
            self.assertFalse(session.memory.sessions())
            await send(app, pilot, "你好")
            await completed(app, pilot)
            self.assertEqual(len(session.memory.sessions()), 1)
            for command in ("/new", "/resume 1", "/delete 1"):
                app.prompt.value = command
                await pilot.press("enter")
                await completed(app, pilot)
                self.assertEqual(len(app.query(Markdown)), 0 if command == "/new" else 1)
                self.assertFalse(app.query(".error"))
            self.assertEqual(session.memory.sessions(), [])

    async def test_secret_and_markup_are_not_executed(self):
        app = self.app
        async with app.run_test() as pilot:
            app.prompt.post_message(Paste("sk-" + "x" * 20))
            await pilot.pause()
            self.assertEqual(app.prompt.value, "")
            self.assertEqual(app.query_one("#status", Static).content, BLOCKED)
            await pilot.press("enter")
            self.assertEqual(self.session.calls, [])
            app.prompt.value = "[bold]提问[/]"
            self.session.reply = "\x1b[31m[bold]回答[/] [链接](https://example.com) \u202e <https://example.com>"
            await pilot.press("enter")
            await completed(app, pilot)
            self.assertIn("[bold]提问[/]", app.query_one(".question", Static).visual.plain)
            source = app.query_one(Markdown).source
            self.assertNotIn("\x1b", source)
            self.assertNotIn("\u202e", source)
            tokens = parser().parse(source)
            self.assertNotIn("link_open", [t.type for block in tokens for t in (block.children or ())])
            self.session.reply = "sk-" + "x" * 20
            await send(app, pilot, "检查训练环境")
            await completed(app, pilot)
            self.assertEqual(app.query_one(".error", Static).content, BLOCKED)

    async def test_paste_keeps_traceback_tail_and_waits_for_send(self):
        app = self.app
        async with app.run_test() as pilot:
            app.prompt.value = "请分析 "
            app.prompt.cursor_position = len(app.prompt.value)
            app.prompt.post_message(Paste("Traceback:\r\n  robot.py\nValueError: bad value\n"))
            await pilot.pause()
            self.assertIn("ValueError: bad value", app.prompt.value)
            self.assertTrue(app.prompt.value.startswith("请分析 Traceback:"))
            self.assertFalse(self.session.calls)
            await pilot.click("#send")
            await completed(app, pilot)
            self.assertEqual(len(self.session.calls), 1)
            self.assertIn("robot.py", self.session.calls[0])
            self.assertIn("ValueError: bad value", self.session.calls[0])

    async def test_rejected_paste_preserves_draft(self):
        app = self.app
        async with app.run_test() as pilot:
            for content, notice in (("head\npassword=example", BLOCKED),
                                    ("head\nsk-abc\r\ndefghijk", BLOCKED), ("x" * 4000, "4000")):
                app.prompt.value = "保留的草稿"
                app.prompt.post_message(Paste(content))
                await pilot.pause()
                self.assertEqual(app.prompt.value, "保留的草稿")
                self.assertIn(notice, app.query_one("#status", Static).content)
            self.assertFalse(self.session.calls)
