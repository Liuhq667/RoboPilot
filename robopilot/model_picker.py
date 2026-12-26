from rich.cells import cell_len
from textual.app import ComposeResult
from textual.binding import Binding
from textual.content import Content
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.style import Style
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from .transport import ChatError
from .privacy import safe_text
from .profiles import model_status, order_models
from .providers import FLAGSHIPS, PROVIDERS


def _search_key(text):
    return "".join(c for c in text.casefold() if c.isalnum())


class SearchField(Input):
    def validate_value(self, value: str) -> str:
        return value if safe_text(value) and value.isprintable() else ""


class ModelList(OptionList):
    def on_click(self, event):
        meta = event.style.meta
        if meta.get("favorite"):
            event.prevent_default()
            event.stop()
            self.screen.toggle_favorite_at(meta.get("option"))


class ModelPicker(ModalScreen[tuple[str, str] | str | None]):
    BINDINGS = [
        Binding("escape", "close", "取消", priority=True),
        Binding("up", "move('up')", "上一个", priority=True),
        Binding("down", "move('down')", "下一个", priority=True),
        Binding("pageup", "move('pageup')", "上页", priority=True),
        Binding("pagedown", "move('pagedown')", "下页", priority=True),
    ]
    DEFAULT_CSS = """
    ModelPicker {
        align: left bottom;
        background: #03070c 36%;
        color: #e0e9f3;
    }
    ModelPicker #picker-panel {
        width: 68; max-width: 100%; height: 21; margin: 0 0 2 2;
        padding: 0 1; background: #172331; border: round #47627b;
    }
    ModelPicker #picker-head { height: 1; }
    ModelPicker #picker-title { width: auto; color: #64e0cd; text-style: bold; }
    ModelPicker #picker-count { width: 1fr; text-align: right; color: #97baff; margin-right: 1; }
    ModelPicker #dismiss { background: #293c4e; color: #e0e9f3; min-width: 0; border: none; }
    ModelPicker #picker-filter {
        background: #101720; border: none; padding: 0 1; height: 1;
    }
    ModelPicker #picker-filter:focus { background: #233749; }
    ModelPicker #picker-filter > .input--placeholder { color: #a5b9cd; }
    ModelPicker #picker-list {
        height: 1fr; background: #131e2a; border: none; color: #e0e9f3; padding: 0;
        scrollbar-size: 1 1; scrollbar-color: #547792; scrollbar-background: #172331;
    }
    ModelPicker #picker-list > .option-list--option-disabled {
        color: #97baff; background: #203041; text-style: bold;
    }
    ModelPicker #picker-list > .option-list--option-highlighted {
        color: #64e0cd; background: #1d4148; text-style: bold;
    }
    ModelPicker #picker-list > .option-list--option-hover { background: #30556a; }
    ModelPicker #picker-tip { color: #b2c5d8; height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    ModelPicker #picker-buttons { height: 1; align: left middle; }
    ModelPicker #picker-buttons Button {
        width: auto; min-width: 0; height: 1; padding: 0 1; margin-right: 1;
        border: none; color: #e0e9f3; background: #293c4e;
    }
    ModelPicker #picker-buttons #starred { color: #f5c674; }
    ModelPicker #picker-buttons #add { color: #64e0cd; background: #1d4148; text-style: bold; }
    ModelPicker #picker-buttons Button:hover, ModelPicker #picker-buttons Button:focus,
    ModelPicker #dismiss:hover, ModelPicker #dismiss:focus {
        color: #ffffff; background: #38506a;
    }
    ModelPicker.tight #picker-panel { margin: 0 0 2 0; }
    ModelPicker.tiny #picker-panel { margin: 0; }
    """

    def __init__(self, items, current=None, *, favorite=None):
        super().__init__()
        groups = {}
        for item in items:
            groups.setdefault(item["provider"], []).append(item)
        self.items = [item for group in groups.values() for item in group]
        self.current = current
        self.toggle = favorite
        self.only_favorites = False
        self.choices: dict[int, tuple[str, str]] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-panel"):
            with Horizontal(id="picker-head"):
                yield Static("选择模型", id="picker-title")
                yield Static("", id="picker-count")
                yield Button("关闭", id="dismiss")
            yield SearchField(placeholder="搜索模型、服务商或连接", id="picker-filter")
            yield ModelList(id="picker-list", markup=False)
            yield Static("", id="picker-tip")
            with Horizontal(id="picker-buttons"):
                yield Button("添加 API", id="add")
                if self.items:
                    yield Button("管理 API", id="manage")
                    yield Button("只看收藏", id="starred", tooltip="切换全部型号和已收藏型号")
                    yield Button("刷新", id="refresh", tooltip="刷新当前 API 的模型清单")

    def on_mount(self):
        self.search = self.query_one(SearchField)
        self.listing = self.query_one(OptionList)
        self.panel = self.query_one("#picker-panel")
        self.search.display = bool(self.items)
        self.layout_for(self.app.size)
        self.populate("")
        if self.items:
            self.search.focus()
        else:
            self.query_one("#add").focus()

    def on_resize(self, event):
        if hasattr(self, "listing"):
            keep = self.choices.get(self.listing.highlighted)
            self.layout_for(event.size)
            self.populate(self.search.value, keep=keep)

    def layout_for(self, size):
        self.set_class(size.width < 70, "tight")
        self.set_class(size.height < 13, "tiny")
        self.width_available = min(size.width, 68) - 5
        self.search.compact = True
        self.panel.styles.max_height = max(6, size.height - (2 if size.height >= 13 else 0))
        for button in self.query(Button):
            button.styles.height = 1
            button.styles.padding = 0
            button.styles.margin = (0, 1 if size.width >= 60 else 0, 0, 0)
            if button.id == "starred":
                button.active_effect_duration = 0
        if not self.items:
            self.query_one("#picker-tip", Static).update("添加后即可查看该服务的模型。")
            return
        self.query_one("#add", Button).label = "添加" if size.width < 42 else "添加 API"
        self.query_one("#manage", Button).label = "管理" if size.width < 42 else "管理 API"
        self.filter_label = "收藏夹" if size.width < 48 else "只看收藏"
        self.update_filter_button()
        self.tip = ("换 API 会新开对话" if size.width < 42 else
                    "点 ☆ 收藏模型  ·  切换 API 会新开对话")
        self.query_one("#picker-tip", Static).update(self.tip)

    def update_filter_button(self):
        if not self.items:
            return False
        active = self.only_favorites or any(w in ("★", "收藏") for w in self.search.value.split())
        self.query_one("#starred", Button).label = "全部" if active else self.filter_label
        return active

    def _featured(self):
        featured = {}
        for item in self.items:
            provider = item["provider"]
            model = FLAGSHIPS.get(provider)
            if model and model in item["models"]:
                if provider not in featured or (self.current and item["id"] == self.current[0]):
                    featured[provider] = (item, model)
        rows = list(featured.values())
        if rows and self.current:
            for item in self.items:
                if (item["id"] == self.current[0] and self.current[1] in item["models"]
                        and (item, self.current[1]) not in rows):
                    rows.append((item, self.current[1]))
        return rows

    def _row(self, item, model, *, featured=False, states=None):
        current = (item["id"], model) == self.current
        states = states or item
        star = "★" if model in states.get("favorites", ()) else "☆"
        name = f"{star} {'✓' if current else ' '}{model}"
        state = model_status(states, model)
        if featured:
            account = item["name"]
            if FLAGSHIPS.get(item["provider"]) == model:
                account = "旗舰 · " + account
            left = self.width_available - cell_len(name) - cell_len(state) - 4
            if cell_len(account) <= left:
                padding = min(max(2, 26 - cell_len(name)), left - cell_len(account) + 2)
                name += " " * padding + account
            elif left >= 4 and FLAGSHIPS.get(item["provider"]) == model:
                name += "  旗舰"
        gap = max(1, self.width_available - cell_len(name) - cell_len(state) - 1)
        row = Content(name + " " * gap + state)
        row = row.stylize("#f5c674" if star == "★" else "#97baff", 0, 1)
        return Option(row.stylize(Style.from_meta({"favorite": True}), 0, 2))

    def populate(self, query, keep=None):
        starred = self.update_filter_button()
        terms = [_search_key(word) or word for word in query.split() if word not in ("★", "收藏")]
        self.choices.clear()
        rows = []
        selected = None
        featured = self._featured() if not terms and not starred else []
        pinned = {(i["id"], model) for i, model in featured}
        if featured:
            rows.append(Option(" ◆ 旗舰与当前模型", disabled=True))
            for item, model in featured:
                index = len(rows)
                self.choices[index] = (item["id"], model)
                if self.choices[index] == (keep or self.current):
                    selected = index
                rows.append(self._row(item, model, featured=True))

        for item in self.items:
            name = item["name"]
            provider = item["provider"]
            label = PROVIDERS[provider][0] if provider in PROVIDERS else "自定义 API"
            service = name if name == label else f"{label} · {name}"
            alias = {"qwen": "千问 通义", "openai": "chatgpt", "deepseek": "深度求索"}.get(provider, "")
            haystack = _search_key(f"{provider} {service} {alias}")
            favorites = set(item.get("favorites", ()))
            model_terms = [word for word in terms if word not in haystack]
            models = [model for model in dict.fromkeys(item["models"])
                      if (item["id"], model) not in pinned and (not starred or model in favorites)
                      and all(word in _search_key(model) or word in model for word in model_terms)]
            if not models and (terms or starred or item["models"]):
                continue
            origin = "已获取清单" if item["verified"] else "内置或手填"
            if item.get("listed"):
                origin += f" {len(item['listed'])} 个"
            if item.get("temporary"):
                origin += " · 临时"
            heading = f" {service}   /   {origin}"
            rows.append(Option(heading if cell_len(heading) <= self.width_available else " " + service,
                               disabled=True))
            states = {k: set(item.get(k, ())) for k in ("listed", "successful")}
            states["favorites"] = favorites
            for model in order_models(models, item):
                index = len(rows)
                self.choices[index] = (item["id"], model)
                if self.choices[index] == (keep or self.current):
                    selected = index
                rows.append(self._row(item, model, states=states))
            if not models:
                rows.append(Option("    暂无模型，可在管理 API 中添加。", disabled=True))
        if not rows:
            message = ("没有匹配的模型。" if terms else "暂无收藏，点击 ☆ 收藏模型。" if starred else
                       "尚未添加 API")
            rows.append(Option(message, disabled=True))
        if not terms and not starred:
            self.panel.styles.height = min(22, len(rows) + (6 if self.items else 5))
        self.listing.clear_options().add_options(rows)
        self.listing.highlighted = selected if selected is not None else next(iter(self.choices), None)
        self.query_one("#picker-count", Static).update(f"{len(self.choices)} 个模型")
        if self.items:
            self.query_one("#picker-tip", Static).update(self.tip)

    def on_click(self, event):
        if not self.panel.region.contains(event.screen_x, event.screen_y):
            event.stop()
            self.dismiss(None)

    def toggle_favorite_at(self, index):
        chosen = self.choices.get(index)
        if not chosen:
            return
        identifier, model = chosen
        item = next(i for i in self.items if i["id"] == identifier)
        favorites = item.setdefault("favorites", [])
        temporary = item.get("temporary") or identifier == "temporary" or not self.toggle
        try:
            saved = model not in favorites if temporary else self.toggle(identifier, model)
        except ChatError as exc:
            self.query_one("#picker-tip", Static).update(str(exc))
            return
        if saved and model not in favorites:
            favorites.append(model)
        elif not saved and model in favorites:
            favorites.remove(model)
        self.populate(self.search.value, keep=chosen)
        action = "已收藏" if saved else "已取消收藏"
        scope = "仅本次会话" if temporary else "已保存到本机"
        self.query_one("#picker-tip", Static).update(f"{action} · {scope}")
        self.search.focus()

    def on_input_changed(self, event: Input.Changed):
        event.stop()
        self.populate(event.value)

    def action_move(self, direction):
        actions = {
            "up": self.listing.action_cursor_up, "down": self.listing.action_cursor_down,
            "pageup": self.listing.action_page_up, "pagedown": self.listing.action_page_down,
        }
        if self.choices:
            actions[direction]()

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        self.listing.action_select()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        if event.option_index in self.choices:
            self.dismiss(self.choices[event.option_index])

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if event.button.id == "starred":
            self.only_favorites = not self.update_filter_button()
            if not self.only_favorites:
                self.search.value = " ".join(w for w in self.search.value.split() if w not in ("★", "收藏"))
            self.populate(self.search.value)
            self.search.focus()
        else:
            self.dismiss(None if event.button.id == "dismiss" else event.button.id)

    def action_close(self):
        self.dismiss(None)
