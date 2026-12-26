import asyncio
import threading
import unittest
from unittest.mock import Mock, patch

from rich.pretty import pretty_repr
from textual.app import App
from textual.events import Paste
from textual.widgets import Input, Static

from robopilot import providers
from robopilot.chooser import BLOCKED, ConnectionPanel, ConnectionRequest
from robopilot.transport import ChatError, ENDPOINTS


KEY = "sk-proj-fictional-only"
PROFILES = [
    {"id": "p1", "name": "实验 [red]", "provider": "custom",
     "model": "org/vision", "base_url": "https://api.example.com/v1"},
    {"id": "p2", "name": "训练助手", "provider": "qwen",
     "model": "qwen-example", "base_url": None},
]


class Harness(App):
    def __init__(self, profiles=(), **opts):
        super().__init__()
        self.panel = ConnectionPanel(profiles, **opts)
        self.results = []
        self.leaked = []

    def on_mount(self):
        self.push_screen(self.panel, self.results.append)

    def view(self):
        return "\n".join(row.text for row in self.screen._compositor.render_strips())

    def messages(self, message):
        if isinstance(message, (Input.Changed, Input.Submitted, Input.Blurred)):
            if message.input.id == "api-key" and message.value.strip("•"):
                self.leaked.append(type(message))


class ChooserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.enterContext(patch("robopilot.chooser.CAN_SAVE", True))
        for name in ("_vault", "read_api_key", "post_chat", "resolve"):
            stub = self.enterContext(patch.object(providers, name))
            self.addCleanup(stub.assert_not_called)

    async def test_auto_detect_masks_events_copy_and_result_then_clears(self):
        app = Harness()
        async with app.run_test(message_hook=app.messages) as pilot:
            panel = app.panel
            field = panel.key
            self.assertTrue(field.password)
            self.assertIsNone(field.suggester)
            self.assertEqual(app.focused, field)
            field.post_message(Paste(KEY))
            await pilot.pause()
            self.assertIn("api.openai.com", app.view())
            self.assertNotIn(KEY, app.view())
            self.assertNotIn(KEY, field.value)
            self.assertFalse(panel.query_one("#custom-fields").display)
            with patch.object(app, "copy_to_clipboard") as copied:
                await pilot.press("ctrl+a", "ctrl+c", "ctrl+x", "enter")
                copied.assert_not_called()
            await pilot.click("#confirm")
            self.assertFalse(field.value)
            self.assertFalse(field._secret)
            self.assertFalse(app.leaked)
            result, = app.results
            self.assertIsInstance(result, ConnectionRequest)
            self.assertEqual(result["provider"], "openai")
            self.assertTrue(result["api_key"] == KEY)
            self.assertIsNone(result["model"])
            self.assertIsNone(result["base_url"])
            for text in (repr(result), str(result), pretty_repr(result), repr(result["api_key"])):
                self.assertNotIn(KEY, text)

    async def test_ambiguous_keys_must_be_selected_before_testing_or_saving(self):
        probe = Mock()
        app = Harness(PROFILES, add=True, probe=probe)
        async with app.run_test() as pilot:
            panel = app.panel
            panel.key.value = "sk-unassigned-example"
            await pilot.click("#test")
            await pilot.click("#confirm")
            self.assertIn("手动选择", app.view())
            self.assertFalse(app.results)
            probe.assert_not_called()
            panel.provider.value = "deepseek"
            panel.name_field.value = "实验室"
            await pilot.pause()
            self.assertIn(ENDPOINTS["deepseek"][0], app.view())
            panel.query_one("#confirm").focus()
            await pilot.pause(panel.query_one("#confirm").active_effect_duration + 0.05)
            await pilot.press("enter")
            self.assertEqual(app.results[0]["provider"], "deepseek")
            self.assertEqual(app.results[0]["name"], "实验室")

    async def test_custom_requires_https_model_optional_and_public_fields_block_keys(self):
        app = Harness()
        async with app.run_test(size=(90, 32)) as pilot:
            panel = app.panel
            panel.key.value = "fictional-only"
            panel.provider.value = "custom"
            await pilot.pause()
            self.assertTrue(panel.query_one("#custom-fields").display)
            for root in ("http://api.example.com", "https://name@api.example.com", "https://api.example.com/?k=x"):
                panel.url.value = root
                await pilot.pause()
                await pilot.click("#confirm")
                self.assertFalse(app.results)
            panel.url.value = "https://api.example.com/v1/"
            panel.model.value = "invalid model"
            await pilot.pause()
            self.assertIn("api.example.com", app.view())
            panel.query_one("#confirm").focus()
            await pilot.press("enter")
            self.assertFalse(app.results)
            panel.model.value = ""
            panel.name_field.post_message(Paste(KEY))
            await pilot.pause()
            self.assertFalse(panel.name_field.value)
            self.assertEqual(panel.query_one("#warning", Static).content, BLOCKED)
            panel.name_field.value = "新服务"
            await pilot.pause()
            await pilot.pause(0.3)
            await pilot.click("#confirm")
            self.assertEqual(app.results[0]["base_url"], "https://api.example.com/v1")
            self.assertIsNone(app.results[0]["model"])

    async def test_explicit_custom_model_and_switch_back_do_not_mix_targets(self):
        app = Harness()
        async with app.run_test() as pilot:
            panel = app.panel
            panel.key.value = "fictional-only"
            panel.provider.value = "custom"
            panel.url.value = "https://api.example.com/v1"
            panel.model.value = "org/model"
            await pilot.pause()
            self.assertEqual(panel._request()["model"], "org/model")
            panel.provider.value = "qwen"
            await pilot.pause()
            self.assertNotIn("api.example.com", app.view())
            await pilot.click("#confirm")
            self.assertIsNone(app.results[0]["base_url"])
            self.assertIsNone(app.results[0]["model"])

    async def test_search_chinese_and_english_and_preview_each_supported_host(self):
        app = Harness()
        async with app.run_test() as pilot:
            panel = app.panel
            for term, name in (("通义", "qwen"), ("dAsHsCoPe", "qwen"), ("GPT", "openai"), ("深度求索", "deepseek"),
                               ("月之暗面", "kimi"), ("海螺", "minimax"), ("GLM", "zhipu"),
                               ("tokenplan", "tencent_plan"), ("singapore", "tencent_sg"), ("广州", "tencent_cn")):
                panel.search.value = term
                await pilot.pause()
                self.assertIsNone(panel._provider())
                panel.provider.focus()
                await pilot.press("enter", "down", "enter")
                self.assertEqual(panel.provider.value, name)
                self.assertFalse(panel.search.value)
            for name in providers.PROVIDERS:
                panel.provider.value = name
                await pilot.pause()
                self.assertIn(ENDPOINTS[name][0], panel.query_one("#target", Static).content)
                if name == "tencent_plan":
                    self.assertIn("仅限套餐许可的交互式 AI 工具", app.view())
            panel.search.value = "no-such-service"
            await pilot.pause()
            self.assertTrue(panel.provider.disabled)
            self.assertIsNone(panel._provider())
            await pilot.press("escape")
            self.assertEqual(app.results, [None])

    async def test_tencent_plan_preview_matches_test_and_save(self):
        tested = []
        def probe(form):
            tested.append(form["provider"])
            form.pop("api_key")
            return "模型目录可访问"
        app = Harness(probe=probe)
        async with app.run_test() as pilot:
            panel = app.panel
            panel.key.value = KEY
            await pilot.pause()
            self.assertIn("api.openai.com", app.view())
            panel.key.value = "sk-tp-" + "x" * (len(KEY) - 6)
            await pilot.pause()
            self.assertIn(ENDPOINTS["tencent_plan"][0], app.view())
            self.assertIn("仅限套餐许可的交互式 AI 工具", app.view())
            await pilot.click("#test")
            await app.workers.wait_for_complete()
            await pilot.click("#confirm")
            self.assertEqual(tested, ["tencent_plan"])
            self.assertEqual(app.results[0]["provider"], tested[0])

    async def test_management_confirm_then_escape_cancel_or_delete(self):
        app = Harness(PROFILES)
        async with app.run_test(size=(36, 16)) as pilot:
            panel = app.panel
            self.assertIn("删除 API", app.view())
            await pilot.click("#delete-0")
            self.assertIn("实验 [red]", app.view())
            self.assertIn("api.example.com", panel.query_one("#delete-target", Static).content)
            self.assertEqual(app.focused.id, "back")
            await pilot.press("escape")
            self.assertEqual(panel.mode, "list")
            await pilot.click("#delete-1")
            await pilot.click("#back")
            self.assertFalse(app.results)
            await pilot.pause(0.3)
            await pilot.click("#delete-1")
            await pilot.click("#remove")
            self.assertEqual(app.results, [{"delete": "p2"}])

    async def test_add_from_management_and_cancel_clears_key(self):
        app = Harness(PROFILES)
        async with app.run_test() as pilot:
            await pilot.click("#new")
            app.panel.key.value = KEY
            await pilot.click("#cancel")
            self.assertFalse(app.panel.key._secret)
            self.assertEqual(app.panel.mode, "list")
            await pilot.press("escape")
            self.assertEqual(app.results, [None])

    async def test_probe_is_exclusive_no_save_and_does_not_consume_key(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        def probe(form):
            calls.append((form["provider"], form.pop("api_key") == KEY, threading.current_thread()))
            started.set()
            release.wait(3)
            return "连接成功，已列出 2 个模型。"
        app = Harness(probe=probe)
        async with app.run_test() as pilot:
            panel = app.panel
            panel.key.value = KEY
            await pilot.click("#test")
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                for name in ("provider", "api-key", "connection", "url", "test", "confirm"):
                    self.assertTrue(panel.query_one("#" + name).disabled)
                await pilot.click("#test")
                await pilot.click("#confirm")
                self.assertFalse(app.results)
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(calls[0][:2], ("openai", True))
            self.assertIsNot(calls[0][2], threading.current_thread())
            self.assertIn("连接成功", app.view())
            await pilot.click("#confirm")
            self.assertTrue(app.results[0]["api_key"] == KEY)

    async def test_probe_errors_never_echo_secrets(self):
        app = Harness(probe=Mock(side_effect=ChatError(KEY)))
        async with app.run_test() as pilot:
            app.panel.key.value = KEY
            await pilot.click("#test")
            await app.workers.wait_for_complete()
            self.assertNotIn(KEY, app.view())
            self.assertFalse(app.results)
            await pilot.press("escape")
            self.assertFalse(app.panel.key._secret)

    async def test_logging_or_unsupported_platform_disables_collection(self):
        with patch("robopilot.chooser.CAN_SAVE", False):
            app = Harness()
            async with app.run_test():
                self.assertEqual(app.panel.mode, "unavailable")
                self.assertTrue(app.panel.key.disabled)
                self.assertIn("环境变量", app.view())
        app = Harness()
        app.features = app.features | {"debug"}
        async with app.run_test():
            self.assertEqual(app.panel.mode, "unavailable")
            self.assertTrue(app.panel.key.disabled)
            self.assertIn("关闭 Textual 调试", app.view())

    async def test_narrow_keyboard_and_mouse_no_shortcut_labels(self):
        app = Harness()
        async with app.run_test() as pilot:
            for size in ((110, 38), (80, 24), (44, 15), (32, 12)):
                await pilot.resize_terminal(*size)
                await pilot.pause()
                screen = app.view()
                self.assertNotRegex(screen, r"F\d+|Esc|本页不联网|仅本次|临时使用|勾选")
                self.assertIn("保存", screen)
                self.assertIn("取消", screen)
                self.assertIn("测试连接", screen)
            await pilot.click("#cancel")
            self.assertEqual(app.results, [None])

    async def test_recipient_and_actions_stay_visible_on_small_terminal(self):
        app = Harness()
        async with app.run_test(size=(32, 12)) as pilot:
            panel = app.panel
            panel.key.value = KEY
            await pilot.pause()
            self.assertIn("api.openai.com", app.view())
            panel.provider.value = "custom"
            panel.url.value = "https://api.example.com/v1"
            panel.name_field.focus()
            await pilot.pause()
            self.assertIn("api.example.com", app.view())
            self.assertNotIn(KEY, app.view())
            panel.model.value = "invalid model"
            await pilot.click("#confirm")
            self.assertIn("api.example.com", app.view())
            self.assertIn("保存", app.view())
            await pilot.click("#cancel")
            self.assertEqual(app.results, [None])
            self.assertFalse(panel.key._secret)

    async def test_custom_api_warning_does_not_push_save_or_cancel_off_screen(self):
        app = Harness()
        async with app.run_test(size=(44, 20)) as pilot:
            panel = app.panel
            panel.key.value = KEY
            panel.provider.value = "custom"
            panel.url.value = "https://custom.example.com/v1"
            await pilot.pause()
            panel.warn("无法连接服务，请检查连接地址和代理设置后重试。")
            for width, height in ((44, 20), (68, 20), (55, 23), (80, 30)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                view = app.view()
                self.assertIn("custom.example.com", view)
                self.assertIn("取消", view)
                self.assertIn("保存", view)
                self.assertNotIn(KEY, view)
