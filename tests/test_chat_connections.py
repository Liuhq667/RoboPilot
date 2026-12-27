import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from textual.events import Paste
from textual.widgets import Static

from robopilot.chooser import ConnectionPanel
from robopilot.model_picker import ModelPicker
from robopilot.profiles import ProfileStore
from robopilot.session import Session
from robopilot.ui import PilotApp
from tests.test_ui import completed


class ChatConnections(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.vault = {}
        def vault(target, action="read", key=None):
            if action == "set":
                self.vault[target] = key
            elif action == "delete":
                self.vault.pop(target)
            else:
                return self.vault.get(target)
        self.enterContext(patch("robopilot.providers._vault", side_effect=vault))
        self.enterContext(patch("robopilot.providers.read_api_key", side_effect=AssertionError))
        self.enterContext(patch("robopilot.chooser.CAN_SAVE", True))
        self.enterContext(patch("robopilot.profiles.sys.platform", "win32"))
        self.https = self.enterContext(patch("robopilot.transport.http.client.HTTPSConnection"))
        self.conn = self.https.return_value
        reply = self.conn.getresponse.return_value
        reply.status = 200
        reply.read.return_value = json.dumps(
            {"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]}).encode()
        self.key = "sk-pretend-only-12345"

    def app(self):
        self.store = ProfileStore(self.dir/"profiles.db")
        s = Session(store=self.store, db=self.dir/"memory.db")
        self.addCleanup(s.close)
        return PilotApp(s, chat_first=True)

    async def test_first_add_probe_reopen_delete(self):
        app = self.app()
        async with app.run_test(size=(100, 32)) as pilot:
            self.assertIsNone(app.session.client)
            self.assertEqual(len(app.screen_stack), 1)
            self.https.assert_not_called()
            app.prompt.value = "待确认的问题"
            await pilot.press("enter")
            self.assertIsInstance(app.screen, ModelPicker)
            self.assertFalse(app.session.turns)
            await pilot.click("#add")
            self.assertIsInstance(app.screen, ConnectionPanel)
            app.screen.key.post_message(Paste(self.key))
            app.screen.provider.value = "deepseek"
            await pilot.pause()
            await pilot.click("#test")
            await completed(app, pilot)
            self.assertIn("目录连接成功", app.screen.query_one("#warning", Static).content)
            self.assertFalse(self.store.profiles())
            self.assertFalse(self.vault)
            await pilot.click("#confirm")
            await completed(app, pilot)
            self.assertEqual(app.session.model, "deepseek-flash")
            self.assertEqual(app.prompt.value, "待确认的问题")
            self.assertEqual(len(self.vault), 1)
            self.assertEqual(len(self.store.profiles()), 1)
            self.assertFalse(app.session.turns)
            self.assertIn("已保存", app.query_one("#status", Static).content)
            await pilot.click("#models-button")
            await pilot.press("p", "r", "o", "enter")
            await completed(app, pilot)
            self.assertEqual(app.session.model, "deepseek-v4-pro")
            self.assertEqual(app.prompt.value, "待确认的问题")
            self.assertFalse(app.query(".question"))
            self.assertNotIn(self.key, str(app.session.events))
        self.assertEqual(app.prompt.value, "")
        before = self.https.call_count
        app = self.app()
        async with app.run_test(size=(80,24)) as pilot:
            await completed(app, pilot)
            self.assertEqual(app.session.model, "deepseek-v4-pro")
            self.assertEqual(app.prompt.value, "")
            self.assertEqual(len(app.screen_stack), 1)
            self.assertEqual(self.https.call_count, before)
            app.prompt.value = "待删除连接的草稿"
            await pilot.click("#manage-button")
            await pilot.click("#delete-0")
            await pilot.click("#back")
            self.assertEqual(len(self.vault), 1)
            await pilot.click("#delete-0")
            await pilot.click("#remove")
            await completed(app, pilot)
            self.assertIsNone(app.session.client)
            self.assertEqual(app.prompt.value, "")
            self.assertFalse(self.store.profiles())
            self.assertFalse(self.vault)
        for call in self.conn.request.call_args_list:
            self.assertEqual(call.args, ("GET", "/models"))
        for path in self.dir.glob("*.db"):
            self.assertNotIn(self.key.encode(), path.read_bytes())
            self.assertNotIn("待确认的问题".encode(), path.read_bytes())

    async def test_linux_confirm_saves_and_reopens_online(self):
        with patch("robopilot.profiles.sys.platform", "linux"):
            app = self.app()
            async with app.run_test(size=(90, 32)) as pilot:
                await pilot.click("#manage-button")
                self.assertIsInstance(app.screen, ConnectionPanel)
                self.assertIn("密钥环", str(app.screen.query_one("#save-hint", Static).content))
                app.screen.key.post_message(Paste(self.key))
                app.screen.provider.value = "deepseek"
                await pilot.pause()
                await pilot.click("#confirm")
                await completed(app, pilot)
                self.assertEqual(len(self.vault), 1)
                self.assertTrue(app.session.client.profile_id)
            previous = self.https.call_count
            app = self.app()
            async with app.run_test(size=(90, 32)) as pilot:
                await completed(app, pilot)
                self.assertEqual(app.session.mode, "live")
                self.assertEqual(app.session.client.key, self.key)
                self.assertEqual(self.https.call_count, previous)
                self.assertEqual(app.session.turns, [])

    async def test_drafts_are_private_to_each_connection_and_cleared_on_exit(self):
        app = self.app()
        first = self.store.add_api({"provider": "deepseek", "api_key": self.key})
        async with app.run_test(size=(90, 26)) as pilot:
            await completed(app, pilot)
            app.prompt.value = "连接一的草稿"
            app.connect_action("add", {"provider": "deepseek", "api_key": "another-placeholder"})
            await completed(app, pilot)
            second = app.session.client
            self.assertNotEqual(first.profile_id, second.profile_id)
            self.assertIn("DeepSeek 2", app.query_one("#mode", Static).content)
            self.assertIn("DeepSeek 2", app.session.ask("/model"))
            self.assertEqual(app.prompt.value, "")
            app.prompt.value = "连接二的草稿"
            await app.picked_model(("removed", first.model))
            await completed(app, pilot)
            self.assertEqual(app.session.client.profile_id, second.profile_id)
            self.assertEqual(app.prompt.value, "连接二的草稿")
            for client, draft in ((first, "连接一的草稿"), (second, "连接二的草稿")):
                await app.picked_model((client.profile_id, client.model))
                await completed(app, pilot)
                self.assertEqual(app.prompt.value, draft)
                self.assertEqual(app.prompt.cursor_position, len(draft))
            app.prompt.clear()
            await app.picked_model((first.profile_id, first.model))
            await completed(app, pilot)
            await app.picked_model((second.profile_id, second.model))
            await completed(app, pilot)
            self.assertEqual(app.prompt.value, "")
            self.assertFalse(app.session.turns)
            self.assertFalse(app.query(".question"))
        self.assertFalse(app._drafts)
        for call in self.conn.request.call_args_list:
            self.assertEqual(call.args, ("GET", "/models"))

    async def test_deleting_an_inactive_api_discards_only_its_draft(self):
        app = self.app()
        first = self.store.add_api({"provider": "deepseek", "api_key": self.key})
        second = self.store.add_api({"provider": "deepseek", "api_key": "another-placeholder"})
        async with app.run_test(size=(90, 26)) as pilot:
            await completed(app, pilot)
            app.prompt.value = "待删除草稿"
            await app.picked_model((first.profile_id, first.model))
            await completed(app, pilot)
            app.prompt.value = "保留这条"
            app.connect_action("delete", {"delete": second.profile_id})
            await completed(app, pilot)
            self.assertEqual(app.prompt.value, "保留这条")
            self.assertNotIn(second.profile_id, app._drafts)

    async def test_failed_key_or_catalog_never_auto_sends_draft(self):
        app = self.app()
        self.conn.getresponse.return_value.status = 401
        async with app.run_test(size=(80,24)) as pilot:
            app.prompt.value = "保留草稿"
            await pilot.click("#add-api")
            app.screen.key.value = self.key
            app.screen.provider.value = "deepseek"
            await pilot.pause()
            await pilot.click("#confirm")
            await completed(app, pilot)
            self.assertIsNone(app.session.client)
            self.assertEqual(app.prompt.value, "保留草稿")
            self.assertFalse(self.store.profiles())
            self.assertFalse(self.vault)
            self.assertIn("未通过认证", app.query_one("#status", Static).content)

    async def test_switch_preserves_only_scope_specific_memory(self):
        app = self.app()
        one = self.store.add_api({"provider":"deepseek", "api_key":self.key})
        self.store.add_api({"provider":"deepseek", "api_key":"another-placeholder"})
        async with app.run_test(size=(90, 26)) as pilot:
            await completed(app, pilot)
            self.assertNotEqual(app.session.client.profile_id, one.profile_id)
            app.session.ask("/remember 连接二")
            app.session.turns.append(("不能带过去", "旧回复"))
            app.session.configure(budget="5")
            await app.picked_model((one.profile_id, one.model))
            await completed(app, pilot)
            self.assertEqual(app.session.client.profile_id, one.profile_id)
            self.assertFalse(app.session.turns)
            self.assertNotIn("连接二", app.session.ask("/memory"))
            self.assertEqual(app.session.settings_view()["budget"], "0")
