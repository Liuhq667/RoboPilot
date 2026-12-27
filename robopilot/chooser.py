import asyncio
import sys
from urllib.parse import urlsplit

from textual import constants, events
from textual.app import ComposeResult
from textual.content import Content
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Select, Static

from . import providers
from .privacy import safe_text
from .transport import ChatError, ENDPOINTS


CAN_SAVE = sys.platform in ("win32", "linux")
ALIASES = {
    "auto": "自动 auto", "deepseek": "深度求索 deep seek", "qwen": "通义千问 百炼 阿里云 dashscope alibaba",
    "openai": "GPT ChatGPT", "tencent_plan": "腾讯云 混元 hunyuan tencent tokenplan token plan 个人",
    "tencent_sg": "腾讯云 新加坡 tencent tokenhub singapore sg",
    "tencent_cn": "腾讯云 广州 tencent tokenhub guangzhou cn",
    "zhipu": "智谱 清言 GLM Z.ai bigmodel", "glm": "智谱 zhipu bigmodel",
    "kimi": "月之暗面 moonshot", "moonshot": "月之暗面 kimi", "minimax": "海螺 MiniMax",
    "custom": "自定义 兼容",
}
BLOCKED = "此栏只能填写公开信息，密钥请放入 API Key 栏。"


class _Secret(str):
    def __repr__(self):
        return "<已隐藏>"


class ConnectionRequest(dict):

    def __repr__(self):
        return "ConnectionRequest(<已隐藏>)"

    __str__ = __repr__


class SecretInput(Input):

    _secret = _Secret("")

    def __init__(self):
        super().__init__(id="api-key", password=True, suggester=None, placeholder="在这里粘贴密钥")

    def validate_value(self, value):
        self._secret = _Secret(value) if not self.disabled else _Secret("")
        if self.is_mounted:
            self.call_later(self._preview)
        return "•" * len(self._secret)

    def _preview(self):
        if self.is_mounted and isinstance(self.screen, ConnectionPanel):
            self.screen.preview()

    def replace(self, text, start, end):
        start, end = sorted((max(0, start), min(len(self._secret), end)))
        self.value = self._secret[:start] + text + self._secret[end:]
        self.cursor_position = start + len(text)

    def _on_paste(self, event: events.Paste):
        event.prevent_default()
        event.stop()
        value, event.text = event.text.strip(), ""
        if value:
            self.replace(value, *self.selection)

    def action_copy(self):
        pass

    def action_cut(self):
        pass

    def action_paste(self):
        pass

    def clear_secret(self):
        self.value = ""
        self._secret = _Secret("")

    def on_unmount(self):
        self.clear_secret()


class PublicField(Input):

    blocked = False

    def _reject(self):
        self.blocked = True
        if self.is_mounted:
            self.screen.warn(BLOCKED)
        return ""

    def validate_value(self, value):
        secret = self.screen.key._secret if self.is_mounted and hasattr(self.screen, "key") else ""
        if value and (not value.isprintable() or not safe_text(value, secret)
                      or (self.id == "url" and any(c in value for c in "@?#"))):
            return self._reject()
        self.blocked = False
        return value

    def replace(self, text, start, end):
        if not safe_text(text):
            self.value = ""
            self._reject()
            return
        super().replace(text, start, end)


class ConnectionPanel(ModalScreen[dict | None]):

    BINDINGS = [("escape", "cancel", "取消")]
    CSS = """
    ConnectionPanel { align: center middle; background: #03070c 72%; }
    ConnectionPanel #connection-box {
        height: auto; width: 70; max-width: 100%; max-height: 100%;
        border: round #405b74; background: #172331; padding: 1 2; color: #e0e9f3;
    }
    ConnectionPanel #connection-title { text-style: bold; color: #64e0cd; margin-bottom: 1; }
    ConnectionPanel #connection-scroll { height: auto; scrollbar-size: 1 1; }
    ConnectionPanel #connection-list, ConnectionPanel #connection-form,
    ConnectionPanel #connection-delete, ConnectionPanel #custom-fields { height: auto; }
    ConnectionPanel .caption { color: #97baff; }
    ConnectionPanel .muted { color: #afc5d9; }
    ConnectionPanel .inline { height: auto; align-vertical: middle; }
    ConnectionPanel #api-key, ConnectionPanel #provider, ConnectionPanel #provider-search { width: 1fr; }
    ConnectionPanel #test, ConnectionPanel #provider { margin-left: 1; }
    ConnectionPanel #test { padding: 0 1; color: #97d5ff; }
    ConnectionPanel #target { color: #64e0cd; margin-top: 1; max-height: 3; text-overflow: ellipsis; }
    ConnectionPanel Input, ConnectionPanel SelectCurrent {
        background: #101720; border: round #405b74; padding: 0 1;
    }
    ConnectionPanel Input:focus, ConnectionPanel Select:focus SelectCurrent { border: round #64e0cd; }
    ConnectionPanel Input>.input--placeholder { color: #8da9bf; }
    ConnectionPanel .api-row { height: auto; padding: 1; background: #1d2f42; margin-top: 1; align-vertical: middle; }
    ConnectionPanel .api-desc { height: auto; width: 1fr; }
    ConnectionPanel .api-name { text-style: bold; color: #e0e9f3; }
    ConnectionPanel Button {
        color: #e0e9f3; background: #283f55; text-style: bold;
        min-width: 0; border: none; padding: 0 2; height: 3;
    }
    ConnectionPanel Button:hover, ConnectionPanel Button:focus { background: #365472; }
    ConnectionPanel .delete { color: #ffbda9; margin-left: 1; padding: 0 1; }
    ConnectionPanel #delete-target { margin-bottom: 1; }
    ConnectionPanel #warning { color: #ffca76; height: auto; max-height: 3; text-overflow: ellipsis; }
    ConnectionPanel #connection-actions { height: auto; align: right middle; margin-top: 1; }
    ConnectionPanel #connection-actions Button { margin-left: 1; }
    ConnectionPanel #confirm, ConnectionPanel #new { color: #101720; background: #64e0cd; }
    ConnectionPanel #confirm:focus, ConnectionPanel #confirm:hover,
    ConnectionPanel #new:focus, ConnectionPanel #new:hover { background: #a7f4e7; }
    ConnectionPanel #remove { background: #b14846; }
    ConnectionPanel #remove:focus, ConnectionPanel #remove:hover { background: #d25550; }
    ConnectionPanel.compact #connection-box { padding: 0 1; }
    ConnectionPanel.compact #connection-title { margin-bottom: 0; }
    ConnectionPanel.compact #target { margin-top: 0; }
    ConnectionPanel.form #connection-box { height: 100%; max-height: 28; }
    ConnectionPanel.form.custom #connection-box { max-height: 36; }
    ConnectionPanel.form.compact #connection-box { max-height: 18; }
    ConnectionPanel.form.compact.custom #connection-box { max-height: 25; }
    ConnectionPanel.form #connection-scroll { height: 1fr; }
    ConnectionPanel.compact Input, ConnectionPanel.compact SelectCurrent, ConnectionPanel.compact Select {
        border: none !important; height: 1; background: #233547;
    }
    ConnectionPanel.compact Input:focus, ConnectionPanel.compact Select:focus SelectCurrent { background: #30556a; }
    ConnectionPanel.compact Input, ConnectionPanel.compact Select { margin-bottom: 1; }
    ConnectionPanel.compact #test { margin-bottom: 1; }
    ConnectionPanel.short-form #connection-actions { margin-top: 0; }
    ConnectionPanel.short-form #target, ConnectionPanel.short-form #warning { max-height: 2; }
    ConnectionPanel.short-form Input, ConnectionPanel.short-form Select, ConnectionPanel.short-form #test {
        margin-bottom: 0;
    }
    ConnectionPanel.narrow #provider-row { layout: vertical; }
    ConnectionPanel.narrow #provider { margin-left: 0; }
    ConnectionPanel.compact Button { height: 1; padding: 0 1; }
    ConnectionPanel.compact .api-row { padding: 0 1; }
    """

    def __init__(self, profiles, *, add=False, probe=None):
        super().__init__()
        self.probe = probe
        self.testing = False
        self.services = {"auto": "自动识别",
                         **{k: ("千问 · 北京" if k == "qwen" else row[0])
                            for k, row in providers.PROVIDERS.items()},
                         "custom": "自定义 · OpenAI 兼容"}
        self.profiles = list(profiles or ())
        self.start_in_form = add or not self.profiles
        self.mode = ""
        self.pending = None

    def compose(self) -> ComposeResult:
        with Vertical(id="connection-box"):
            yield Static("", id="connection-title")
            with VerticalScroll(id="connection-scroll"):
                with Vertical(id="connection-list"):
                    for index, profile in enumerate(self.profiles):
                        with Horizontal(classes="api-row"):
                            with Vertical(classes="api-desc"):
                                yield Static(profile["name"], markup=False, classes="api-name")
                                yield Static(self._description(profile), markup=False, classes="muted")
                            yield Button("删除 API", id=f"delete-{index}", classes="delete")
                with Vertical(id="connection-form"):
                    yield Static("API Key", classes="caption")
                    with Horizontal(classes="inline"):
                        yield SecretInput()
                        yield Button("测试连接", id="test", disabled=self.probe is None)
                    yield Static("服务商", classes="caption")
                    with Horizontal(id="provider-row", classes="inline"):
                        yield PublicField(id="provider-search", placeholder="搜索服务商")
                        yield Select([(label, key) for key, label in self.services.items()],
                                     value="auto", prompt="选择服务商", id="provider")
                    with Vertical(id="custom-fields"):
                        yield Static("HTTPS Base URL", classes="caption")
                        yield PublicField(id="url", placeholder="https://api.example.com/v1")
                        yield Static("模型 ID · 选填", classes="caption")
                        yield PublicField(id="model", placeholder="留空从模型清单中选择")
                    yield Static("连接名称 · 选填", classes="caption")
                    yield PublicField(id="connection", placeholder="留空使用服务商名称")
                    vault = "系统密钥环" if sys.platform == "linux" else "Windows 凭据管理器"
                    yield Static(f"点击保存后，密钥存入本机{vault}。\n测试和保存只查询所选服务的模型清单。",
                                 classes="muted", id="save-hint")
                with Vertical(id="connection-delete"):
                    yield Static("", id="delete-target", markup=False)
                    yield Static("将从本机移除这条连接和凭据，服务商的密钥仍有效。", classes="muted")
                yield Static("", id="unavailable", classes="muted")
            yield Static("", id="target", markup=False)
            yield Static("", id="warning", markup=False)
            with Horizontal(id="connection-actions"):
                yield Button("取消", id="cancel")
                yield Button("添加 API", id="new")
                yield Button("保存", id="confirm")
                yield Button("取消", id="back")
                yield Button("确认删除", id="remove")

    def _description(self, item):
        label = self.services[item["provider"]]
        if item["provider"] == "custom":
            label = urlsplit(item["base_url"]).netloc
        return f"{label} · {item['model']}"

    def on_mount(self):
        self.key = self.query_one(SecretInput)
        self.provider = self.query_one("#provider", Select)
        self.search = self.query_one("#provider-search", PublicField)
        self.url = self.query_one("#url", PublicField)
        self.model = self.query_one("#model", PublicField)
        self.name_field = self.query_one("#connection", PublicField)
        self.locked = not CAN_SAVE or bool(constants.LOG_FILE or self.app.debug or self.app.devtools)
        self.key.disabled = self.locked
        self.resize_panel(self.size)
        self._show("form" if self.start_in_form else "list")

    def on_resize(self, event):
        self.resize_panel(event.size)

    def resize_panel(self, size):
        compact = size.height < 30 or size.width < 60
        self.set_class(compact, "compact")
        self.set_class(size.width < 52, "narrow")
        for control in self.query("Input, Select"):
            control.compact = compact
        self.set_class(size.height < 18, "short-form")
        self.query_one("#connection-scroll").styles.max_height = max(2, size.height - (5 if compact else 10))

    def _show(self, mode):
        self.key.clear_secret()
        if mode == "form" and self.locked:
            mode = "unavailable"
            reason = ("此平台请通过环境变量或终端隐藏提示连接 API。"
                      if not CAN_SAVE else "请关闭 Textual 调试和日志后再输入密钥。")
            self.query_one("#unavailable", Static).update(reason)
        self.mode = mode
        self.set_class(mode == "form", "form")
        self.query_one("#target").display = mode == "form"
        self.warn("")
        self.query_one("#connection-title", Static).update(
            {"list": "管理 API", "form": "添加 API", "delete": "删除此 API？", "unavailable": "添加 API"}[mode])
        for name in ("list", "form", "delete"):
            self.query_one("#connection-" + name).display = name == mode
        self.query_one("#unavailable").display = mode == "unavailable"
        for name in ("cancel", "new", "confirm", "back", "remove"):
            self.query_one("#" + name).display = name in {
                "list": ("cancel", "new"), "form": ("cancel", "confirm"),
                "delete": ("back", "remove"), "unavailable": ("cancel",),
            }[mode]
        self.query_one("#connection-scroll").scroll_home(animate=False)
        if mode == "form":
            self.preview()
        control = {"form": "#api-key", "delete": "#back", "list": "#new", "unavailable": "#cancel"}[mode]
        self.query_one(control).focus()

    def warn(self, message):
        warning = self.query_one("#warning", Static)
        warning.display = bool(message)
        warning.tooltip = Content(message) if message else None
        warning.update(message)

    def _provider(self):
        selected = self.provider.value
        if selected == "auto":
            return providers.detect_provider(self.key._secret)
        return None if selected == Select.NULL else selected

    def _filter(self, text, selected=None):
        terms = text.casefold().split()
        choices = []
        for key, label in self.services.items():
            host = ENDPOINTS[key][0] if key in ENDPOINTS else ""
            words = f"{label} {key} {host} {ALIASES.get(key, '')}".casefold()
            if all(term in words for term in terms):
                choices.append((label, key))
        with self.provider.prevent(Select.Changed):
            self.provider.prompt = ("没有匹配的服务商" if not choices else
                                    f"选择服务商 · {len(choices)} 项" if terms else "选择服务商")
            self.provider.set_options(choices)
            if selected in self.services:
                self.provider.value = selected
        self.provider.disabled = not choices
        self.preview()

    def preview(self):
        if self.mode != "form":
            return
        custom = self.provider.value == "custom"
        self.set_class(custom, "custom")
        self.query_one("#custom-fields").display = custom
        provider = self._provider()
        if provider in ENDPOINTS:
            text = f"{self.services[provider]} · {ENDPOINTS[provider][0]}"
            if provider == "tencent_plan":
                text += "\n仅限套餐许可的交互式 AI 工具"
        elif custom:
            try:
                url = providers.validate_base_url(self.url.value.strip())
                text = "自定义 · " + urlsplit(url).netloc
            except ChatError:
                text = "请输入可信的 HTTPS 服务地址"
        else:
            text = "请手动选择服务商" if self.key._secret else "自动识别仅在本机进行"
        target = self.query_one("#target", Static)
        target.tooltip = Content(text)
        target.update(text)

    def on_select_changed(self, event: Select.Changed):
        event.stop()
        if event.select is self.provider and event.value == self.provider.value and not self.testing:
            self.warn("")
            if self.search.value and event.value in self.services:
                with self.search.prevent(Input.Changed):
                    self.search.value = ""
                self._filter("", event.value)
            self.preview()

    def on_input_changed(self, event: Input.Changed):
        event.stop()
        if self.testing or event.value != event.input.value:
            return
        if not any(control.blocked for control in self.query(PublicField)):
            self.warn("")
        if event.input is self.search:
            self._filter(event.value)
        elif event.input is self.url:
            self.preview()

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        if event.input is self.search or (event.input is self.key and self._provider() is None):
            self.provider.focus()
            if not self.provider.disabled:
                self.provider.action_show_overlay()
        elif event.input is self.url:
            self.model.focus()
        else:
            self.query_one("#confirm").focus()

    def _request(self):
        try:
            key = providers._validate(self.key._secret)
            provider = self._provider()
            if provider not in (*ENDPOINTS, "custom"):
                raise ChatError("无法唯一识别，请手动选择服务商。")
            fields = [self.name_field]
            if provider == "custom":
                fields.extend((self.url, self.model))
            if any(field.blocked or not safe_text(field.value, key) for field in fields):
                raise ChatError(BLOCKED)
            name = self.name_field.value.strip()
            if len(name) > 64:
                raise ChatError("连接名称最多填写 64 个字符。")
            root = model = None
            if provider == "custom":
                root = providers.validate_base_url(self.url.value.strip())
                if self.model.value.strip():
                    model = providers.validate_model(self.model.value.strip())
        except ChatError as error:
            self.warn(str(error))
            return
        return ConnectionRequest(provider=provider, base_url=root, model=model, name=name, api_key=key)

    def _lock_fields(self, busy):
        self.testing = busy
        for widget in self.query("Input, Select, #confirm, #test"):
            widget.disabled = busy
        self.query_one("#test", Button).label = "测试中…" if busy else "测试连接"

    async def _probe(self, form):
        try:
            message = await asyncio.to_thread(self.probe, form)
        except ChatError as error:
            message = str(error)
        except Exception:
            message = "连接测试未完成，请检查服务地址和密钥。"
        finally:
            form.clear()
        if self.is_mounted and self.mode == "form":
            self._lock_fields(False)
            self.warn(message if safe_text(message, self.key._secret) else "请核对服务商和密钥。")

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        name = event.button.id
        if name == "cancel":
            self.action_cancel()
        elif name == "new" and self.mode == "list":
            self._show("form")
        elif name in ("confirm", "test") and self.mode == "form" and not self.locked and not self.testing:
            if not (form := self._request()):
                return
            if name == "confirm":
                form["save"] = True
                self.dismiss(form)
            elif self.probe:
                self._lock_fields(True)
                self.warn("正在向所选服务查询模型清单…")
                self.run_worker(self._probe(form), name="测试连接")
        elif name.startswith("delete-") and self.mode == "list":
            profile = self.profiles[int(name.removeprefix("delete-"))]
            self.pending = profile["id"]
            self.query_one("#delete-target", Static).update(profile["name"] + "\n" + self._description(profile))
            self._show("delete")
        elif name == "remove" and self.mode == "delete" and self.pending:
            self.dismiss({"delete": self.pending})
        elif name == "back" and self.mode == "delete":
            self.action_cancel()

    def action_cancel(self):
        if self.testing:
            self.dismiss(None)
            return
        if self.mode == "delete" or (self.mode == "form" and not self.start_in_form):
            self.pending = None
            self._show("list")
        else:
            self.dismiss(None)

    def dismiss(self, result=None):
        self.key.clear_secret()
        return super().dismiss(result)
