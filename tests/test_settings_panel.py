import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from textual.events import Paste
from textual.widgets import Input, Static, Switch

from robopilot.transport import ChatError
from robopilot.privacy import safe_text
from robopilot.providers import Client
from robopilot.session import Session
from robopilot.settings_panel import SettingsPanel
from robopilot.ui import PilotApp


def app_preview(online=True):
    client = SimpleNamespace(
        label="测试服务", reported_model=None, thinking=False, catalog_notice="清单获取失败，仍使用缓存。",
    ) if online else None
    view = dict(rounds=0, calls=0, output=4096)
    if online:
        view.update(thinking=False, thinking_note="深度思考可能使用更多 Token。",
                    budget="10.00", currency="CNY", price_in="", price_out="",
                    price_note="测试用单价", usage="本月 300 Token · 预估 ¥0.001")
    session = SimpleNamespace(
        mode="live" if online else "offline", source="demo", model="test-model",
        safe=safe_text, client=client, configure=Mock(return_value="已保存。"),
        settings_view=lambda: view, usage_line=lambda: "本题 250 Token · ≈ ¥0.001", ask=Mock(),
    )
    return PilotApp(session)


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)

    async def test_settings_reach_request_and_usage(self):
        session = Session(Client("deepseek", "deepseek-flash", "test", "sample-fake-key"),
                          db=":memory:")
        self.addCleanup(session.close)
        app = PilotApp(session)
        response = {"model": session.model, "usage": {"prompt_tokens": 220, "completion_tokens": 30,
                                                       "total_tokens": 250},
                    "choices": [{"message": {"role": "assistant", "content": "你好"}}]}
        with patch("robopilot.providers.post_chat", return_value=response) as post:
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.click("#settings-button")
                await pilot.click("#thinking")
                for option, value in (("output", "2048"), ("budget", "10"),
                                      ("price_in", "1"), ("price_out", "2")):
                    app.screen.query_one("#" + option, Input).value = value
                await pilot.click("#settings-save")
                await pilot.pause()
                post.assert_not_called()
                self.assertIn("深度思考开", app.query_one("#meter", Static).content)
                app.prompt.value = "你好"
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
                post.assert_called_once()
                self.assertEqual(post.call_args.args[0]["thinking"]["type"], "enabled")
                self.assertEqual(post.call_args.args[0]["max_tokens"], 2048)
                self.assertIn("250 Token", app.query_one("#meter", Static).content)
                await pilot.click("#settings-button")
                self.assertEqual(app.screen.query_one("#budget", Input).value, "10")
                self.assertIn("250 Token", app.screen.query_one("#monthly-usage", Static).content)

    async def test_save_with_click_no_submission(self):
        app = app_preview()
        async with app.run_test(size=(80, 24)) as pilot:
            self.assertIn("缓存", app.query_one("#status", Static).content)
            self.assertIn("250 Token", app.query_one("#meter", Static).content)
            app.prompt.value = "保留这段草稿"
            await pilot.click("#settings-button")
            self.assertIsInstance(app.screen, SettingsPanel)
            self.assertIn("本月", app.screen.query_one("#monthly-usage", Static).content)
            await pilot.press("9", "enter", "3", "2", "tab", "8", "0", "0", "0")
            await pilot.click("#thinking")
            self.assertTrue(app.screen.query_one("#thinking", Switch).value)
            app.screen.query_one("#budget", Input).value = "0.05"
            app.screen.query_one("#price_in", Input).value = "0.00000001"
            app.screen.query_one("#price_out", Input).value = "8"
            await pilot.press("ctrl+s")
            app.session.configure.assert_not_called()
            await pilot.click("#settings-save")
            await pilot.pause()
            app.session.configure.assert_called_once_with(rounds=9, calls=32, output=8000,
                                                         thinking=True, budget="0.05",
                                                         price_in="0.00000001", price_out="8")
            app.session.ask.assert_not_called()
            self.assertEqual(app.prompt.value, "保留这段草稿")
            self.assertTrue(app.prompt.has_focus)

    async def test_cancel_and_settings_actions_visible_without_shortcuts(self):
        app = app_preview()
        async with app.run_test(size=(125, 35)) as pilot:
            self.assertTrue(await pilot.click("#settings-button"))
            await pilot.press("f2", "f7", "f6", "f8")
            self.assertEqual(len(app.screen_stack), 2)
            for w, h in ((125, 35), (80, 24), (48, 17), (32, 13)):
                await pilot.resize_terminal(w, h)
                await pilot.pause()
                view = "\n".join(row.text for row in app.screen._compositor.render_strips())
                self.assertNotRegex(view, r"Ctrl\+|Esc|F[1-9]")
                btn = app.screen.query_one("#settings-save").region
                self.assertTrue(0 <= btn.x < btn.right <= w and 0 <= btn.y < btn.bottom <= h)
            await pilot.click("#settings-back")
            self.assertEqual(app.prompt.value, "")
            app.session.configure.assert_not_called()
            app.session.ask.assert_not_called()

    async def test_secret_paste_invalid_values_and_auto_price(self):
        app = app_preview()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.click("#settings-button")
            secret = "sk-" + "x" * 26
            app.screen.query_one("#rounds", Input).post_message(Paste(secret))
            await pilot.pause()
            self.assertEqual(app.screen.query_one("#rounds", Input).value, "0")
            self.assertNotIn(secret, app.screen.query_one("#settings-error", Static).content)
            app.screen.query_one("#price_in", Input).value = "3"
            self.assertTrue(await pilot.click("#settings-save"))
            self.assertIn("完整", app.screen.query_one("#settings-error", Static).content)
            app.session.configure.assert_not_called()
            self.assertTrue(await pilot.click("#price-auto"))
            self.assertIn("已清空手动单价", app.screen.query_one("#settings-error", Static).content)
            app.session.configure.assert_not_called()
            app.session.configure.side_effect = ChatError("预算有误")
            self.assertTrue(await pilot.click("#settings-save"))
            app.session.configure.assert_called_once()
            self.assertIn("预算有误", app.screen.query_one("#settings-error", Static).content)
            self.assertEqual(app.session.configure.call_args.kwargs["price_in"], "")
            self.assertEqual(app.session.configure.call_args.kwargs["price_out"], "")
            app.session.ask.assert_not_called()

    async def test_offline_panel_has_only_general_limits(self):
        app = app_preview(False)
        async with app.run_test(size=(80, 24)) as pilot:
            self.assertFalse(app.query_one("#meter").display)
            await pilot.click("#settings-button")
            view = "\n".join(row.text for row in app.screen._compositor.render_strips())
            self.assertNotRegex(view, r"Ctrl\+|Esc|F[1-9]")
            self.assertEqual({w.id for w in app.screen.query(Input)}, {"rounds", "calls", "output"})
            self.assertFalse(app.screen.query(Switch))
            await pilot.click("#settings-save")
            app.session.configure.assert_called_once_with(rounds=0, calls=0, output=4096)
            app.session.ask.assert_not_called()
