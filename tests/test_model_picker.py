import asyncio
import unittest
from unittest.mock import Mock
from textual.app import App

from robopilot.transport import ChatError
from robopilot.model_picker import ModelPicker
from robopilot.profiles import model_choices


ITEMS = [
    {"id": "a", "name": "个人", "provider": "qwen", "verified": True,
     "models": ["shared", "model-b", "model-b"]},
    {"id": "b", "name": "实验室", "provider": "custom", "verified": False,
     "models": ["shared", "model-c"]},
]


class Host(App):
    CSS = "Button { height: 3; padding: 0 2; }"

    def __init__(self, items=ITEMS, current=None, favorite=None):
        super().__init__()
        self.picker = ModelPicker(items, current, favorite=favorite)
        self.results = []
        self.bubbled = False

    def on_mount(self):
        self.push_screen(self.picker, self.results.append)

    def on_input_submitted(self):
        self.bubbled = True

    def on_button_pressed(self):
        self.bubbled = True


class PickerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)

    async def test_grouped_current_and_keyboard(self):
        app = Host(current=("a", "model-b"))
        async with app.run_test(size=(100, 33)) as pilot:
            picker = app.picker
            labels = [str(o.prompt) for o in picker.listing.options]
            self.assertIn("已获取清单", labels[0])
            self.assertIn("内置或手填", labels[3])
            self.assertIn("✓", labels[2])
            self.assertEqual(len(picker.choices), 4)
            await pilot.press("down", "enter")
            self.assertEqual(app.results, [("b", "shared")])
            self.assertFalse(app.bubbled)

    async def test_search_can_match_provider_and_model(self):
        app = Host()
        async with app.run_test() as pilot:
            app.picker.search.value = "CUSTOM shAred"
            await pilot.pause()
            self.assertEqual(list(app.picker.choices.values()), [("b", "shared")])
            app.picker.search.value = "不存在的关键词"
            await pilot.press("enter")
            self.assertEqual(app.results, [])
            app.picker.search.value = "个人"
            await pilot.press("down", "enter")
            self.assertEqual(app.results, [("a", "model-b")])

    async def test_favorites_stay_with_api_and_keep_selection_after_sort(self):
        items = [dict(item, favorites=[]) for item in ITEMS]
        callback = Mock(side_effect=[True, False])
        app = Host(items, ("a", "model-b"), callback)
        async with app.run_test(size=(44, 15)) as pilot:
            picker = app.picker
            await pilot.press("ctrl+s")
            callback.assert_not_called()
            await pilot.click("#picker-list", offset=(0, 2))
            callback.assert_called_once_with("a", "model-b")
            self.assertEqual(picker.choices[1], ("a", "model-b"))
            self.assertEqual(picker.listing.highlighted, 1)
            self.assertIn("★", str(picker.listing.options[1].prompt))
            self.assertNotIn("Ctrl+", picker.query_one("#picker-tip").content)
            await pilot.click("#starred")
            self.assertEqual(list(picker.choices.values()), [("a", "model-b")])
            await pilot.click("#picker-list", offset=(0, 1))
            self.assertEqual(callback.call_count, 2)
            self.assertEqual(picker.choices, {})
            await pilot.click("#starred")
            self.assertEqual(len(picker.choices), 4)
            self.assertFalse(app.bubbled)
            self.assertEqual(app.results, [])

    async def test_status_grouping_and_search_by_provider_alias(self):
        items = [dict(ITEMS[0], listed=["shared"], successful=["model-b"]), ITEMS[1],
                 dict(ITEMS[0], id="c", name="公司", favorites=["shared"])]
        app = Host(items)
        async with app.run_test() as pilot:
            picker = app.picker
            labels = [str(o.prompt) for o in picker.listing.options]
            self.assertIn("接口列出", labels[1])
            self.assertIn("曾成功调用", labels[2])
            self.assertIn("公司", labels[3])
            self.assertIn("未验证", labels[4])
            self.assertIn("实验室", labels[6])
            picker.search.value = "千问 ★ sh"
            await pilot.pause()
            self.assertEqual(list(picker.choices.values()), [("c", "shared")])
            await pilot.click("#starred")
            self.assertEqual(list(picker.choices.values()), [("a", "shared"), ("c", "shared")])

    async def test_partial_account_search_includes_unverified_official_candidates(self):
        store = Mock()
        store.profiles.return_value = [dict(ITEMS[0], provider="openai", models=["gpt-4.1-mini"],
                                            listed=["gpt-4.1-mini"], favorites=["gpt-6.2-sol"])]
        app = Host(*model_choices(store, None))
        async with app.run_test(size=(80, 24)) as pilot:
            picker = app.picker
            labels = [str(o.prompt) for o in picker.listing.options]
            self.assertIn("旗舰", labels[0])
            self.assertIn("gpt-6.3-astra", labels[1])
            self.assertIn("未验证", labels[1])
            self.assertIn("已获取清单 1 个", labels[2])
            self.assertIn("gpt-4.1-mini", labels[3])
            self.assertIn("接口列出", labels[3])
            self.assertIn("gpt-6.2-sol", labels[4])
            self.assertIn("未验证", labels[4])
            picker.search.value = "6.2sol"
            await pilot.pause()
            self.assertEqual(list(picker.choices.values()), [("a", "gpt-6.2-sol")])
            picker.search.value = "OpenAI 6.3Astra"
            await pilot.pause()
            self.assertIn("未验证", str(picker.listing.options[1].prompt))
            await pilot.press("enter")
            self.assertEqual(app.results, [("a", "gpt-6.3-astra")])

    async def test_button_row_fits_at_compact_and_standard_widths(self):
        app = Host()
        async with app.run_test() as pilot:
            for width in (32, 34, 39, 42, 44, 48, 52, 55, 58, 60, 64, 78, 80):
                await pilot.resize_terminal(width, 24)
                strips = app.screen._compositor.render_strips()
                self.assertTrue(app.picker.query_one("#dismiss").display)
                for button in app.picker.query("Button"):
                    if button.display:
                        rendered = strips[button.region.y].text
                        self.assertLessEqual(button.region.right, button.parent.region.right, (width, button.id))
                        self.assertIn(str(button.label), rendered, (width, button.id))

    async def test_star_on_another_model_does_not_switch_and_small_picker_can_close(self):
        items = [dict(item, favorites=[]) for item in ITEMS]
        app = Host(items, current=("a", "shared"))
        async with app.run_test(size=(80, 24)) as pilot:
            screen = "\n".join(row.text for row in app.screen._compositor.render_strips())
            self.assertNotRegex(screen, r"回车|Ctrl\+|↑|↓")
            self.assertIn("☆", screen)
            await pilot.click("#picker-list", offset=(1, 5))
            self.assertEqual(items[0]["favorites"], [])
            self.assertEqual(items[1]["favorites"], ["model-c"])
            self.assertFalse(app.results)
            await pilot.resize_terminal(32, 12)
            await pilot.pause()
            await pilot.click("#dismiss")
            self.assertEqual(app.results, [None])

    async def test_no_false_success_on_missing_profile_or_temporary_favorites_write(self):
        callback = Mock(side_effect=ChatError("连接已删除"))
        items = [dict(ITEMS[0], favorites=[]), dict(ITEMS[1], temporary=True, favorites=[])]
        app = Host(items, favorite=callback)
        async with app.run_test(size=(32, 14)) as pilot:
            await pilot.click("#picker-list", offset=(0, 1))
            self.assertEqual(items[0]["favorites"], [])
            self.assertIn("连接已删除", app.picker.query_one("#picker-tip").content)
            self.assertLessEqual(app.picker.query_one("#refresh").region.right, 32)
            app.picker.search.value = "custom"
            await pilot.pause()
            await pilot.click("#picker-list", offset=(0, 1))
            callback.assert_called_once_with("a", "shared")
            self.assertEqual(items[1]["favorites"], ["shared"])
            self.assertIn("仅本次", app.picker.query_one("#picker-tip").content)

    async def test_mouse_selection(self):
        app = Host()
        async with app.run_test(size=(100, 34)) as pilot:
            await pilot.click("#picker-list", offset=(4, 2))
            self.assertEqual(app.results, [("a", "model-b")])

    async def test_long_lists_resize_and_scroll(self):
        models = [f"model-{i}" for i in range(150)]
        app = Host([dict(ITEMS[0], models=models)])
        async with app.run_test() as pilot:
            await pilot.resize_terminal(44, 15)
            await pilot.press("pagedown", "pagedown", "down")
            await pilot.pause()
            self.assertGreater(app.picker.listing.scroll_y, 0)
            self.assertEqual(app.picker.query_one("#refresh").region.height, 1)
            before = app.picker.search.region
            app.picker.search.value = "model-149"
            await pilot.pause()
            self.assertEqual(app.picker.search.region, before)
            await pilot.press("enter")
            self.assertEqual(app.results, [("a", "model-149")])

    async def test_empty_cache_can_only_add_or_dismiss(self):
        for button, expected in (("add", "add"), ("dismiss", None)):
            app = Host([])
            async with app.run_test(size=(50, 17)) as pilot:
                self.assertEqual(len(app.picker.query("#manage")), 0)
                self.assertEqual(len(app.picker.query("#refresh")), 0)
                self.assertIn("尚未添加 API", app.picker.listing.options[0].prompt)
                await pilot.click("#" + button)
                self.assertEqual(app.results, [expected])
                self.assertFalse(app.bubbled)

    async def test_actions_and_outside_click(self):
        for action in ("add", "manage", "refresh", None):
            app = Host()
            async with app.run_test(size=(80, 24)) as pilot:
                if action:
                    await pilot.click("#" + action)
                else:
                    await pilot.click(offset=(79, 0))
                self.assertEqual(app.results, [action])
                self.assertFalse(app.bubbled)

    async def test_all_flagships_visible_before_long_directories(self):
        items = []
        for provider, model in (("deepseek", "deepseek-v4-pro"), ("qwen", "qwen4-max"),
                                ("openai", "gpt-6.3-astra")):
            models = [f"model-{i}" for i in range(90)] + [model]
            items.append(dict(id=provider, name=provider, provider=provider, verified=True,
                              models=models, listed=models[:-1] if provider == "qwen" else models,
                              successful=[model] if provider == "openai" else []))
        app = Host(items, ("deepseek", "model-89"))
        async with app.run_test(size=(80, 24)) as pilot:
            picker = app.picker
            self.assertEqual(len(set(picker.choices.values())), 273)
            self.assertEqual(len(picker.choices), 273)
            self.assertEqual(picker.listing.highlighted, 4)
            self.assertEqual(picker.listing.scroll_y, 0)
            for index, status in enumerate(("接口列出", "未验证", "曾成功调用"), 1):
                self.assertIn(status, str(picker.listing.options[index].prompt))
            for width, height in ((80, 24), (44, 15), (32, 14)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                screen = "\n".join(strip.text for strip in app.screen._compositor.render_strips())
                for model in ("deepseek-v4-pro", "qwen4-max", "gpt-6.3-astra"):
                    self.assertIn(model, screen)
                self.assertNotIn("F6", screen)
            await pilot.click("#picker-list", offset=(4, 2))
            self.assertEqual(app.results, [("qwen", "qwen4-max")])

    async def test_quick_pick_is_bound_to_current_account_and_its_favorites(self):
        model = "deepseek-v4-pro"
        items = [dict(id=key, provider="deepseek", models=[model, "deepseek-flash"],
                      name=key, verified=True, listed=[model], favorites=[]) for key in ("work", "home")]
        save = Mock(return_value=True)
        app = Host(items, ("home", model), save)
        async with app.run_test(size=(80, 24)) as pilot:
            picker = app.picker
            self.assertEqual(picker.choices[1], ("home", model))
            self.assertIn("home", str(picker.listing.options[1].prompt))
            self.assertEqual(len(picker.choices), 4)
            self.assertNotIn("gpt-6.3-astra", {m for _, m in picker.choices.values()})
            await pilot.click("#picker-list", offset=(0, 1))
            save.assert_called_once_with("home", model)
            await pilot.click("#starred")
            self.assertEqual(list(picker.choices.values()), [("home", model)])

    async def test_escape(self):
        app = Host()
        async with app.run_test() as pilot:
            await pilot.press("escape")
            self.assertEqual(app.results, [None])
