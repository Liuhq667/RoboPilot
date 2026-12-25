import re
import sqlite3

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, Switch

from .transport import ChatError
from .privacy import safe_text


LIMITS = {"rounds": "模型请求 / 题", "calls": "工具调用 / 题", "output": "输出 Token / 次"}
MONEY = {"budget": "本月预算", "price_in": "输入单价", "price_out": "输出单价"}


class Number(Input):
    def __init__(self, field, value):
        self.field = field
        self.pattern = r"[0-9]{0,12}(?:\.[0-9]{0,8})?" if field in MONEY else r"[0-9]{0,9}"
        super().__init__(value=str(value), id=field, restrict=self.pattern,
                         placeholder="自动" if field.startswith("price_") else "必填")

    def validate_value(self, value):
        return value if re.fullmatch(self.pattern, value) else ""

    def restricted(self):
        self.screen.warn("只接受数字。金额最多 12 位整数、8 位小数。" if self.field in MONEY
                         else "请输入 0 或正整数，最多 9 位。")


class SettingsPanel(ModalScreen[str | None]):
    BINDINGS = [
        Binding("escape", "close", "取消", priority=True),
        Binding("ctrl+s", "apply", "保存", priority=True),
    ]

    def __init__(self, view, save, *, online, model):
        super().__init__()
        self.view = view
        self.save = save
        self.online = online
        self.model = model

    def fields(self, labels):
        with Horizontal(classes="fields"):
            for key, label in labels.items():
                with Vertical(classes="field"):
                    yield Static(label)
                    yield Number(key, self.view[key])

    def compose(self) -> ComposeResult:
        with Vertical(id="settings-panel"):
            with Horizontal(id="settings-head"):
                yield Static("自定义设置", id="settings-title")
                yield Static(self.model if self.online else "离线", id="settings-model", markup=False)
            with VerticalScroll(id="settings-body"):
                yield Static("在线请求  ·  次数填 0 不限，单次输出上限 1 至 131072", classes="setting-section")
                yield from self.fields(LIMITS)
                if self.online:
                    with Horizontal(id="thinking-row"):
                        yield Static("深度思考", id="thinking-title")
                        yield Switch(value=self.view["thinking"], id="thinking", animate=False)
                        yield Static("", id="thinking-state")
                    yield Static(self.view["thinking_note"], id="thinking-note", classes="setting-tip", markup=False)
                    unit = self.view["currency"]
                    yield Static(f"当前 API 的本机月预算  ·  {unit}  ·  0 不限额", classes="setting-section")
                    yield Static(self.view["usage"], id="monthly-usage", markup=False)
                    yield from self.fields(MONEY)
                    yield Static(f"每百万 Token 单价（{unit}）。同时留空可恢复参考价。", classes="setting-tip")
                    yield Static(self.view["price_note"], id="price-note", markup=False, classes="setting-tip")
                    yield Static("预算仅按本机记录估算，实际费用以服务商账单为准。", classes="setting-tip")
                else:
                    yield Static("设置用于在线提问。离线演示不受次数限制，不产生 API 费用。",
                                 classes="setting-tip")
                    yield Static("按 F6 连接模型后，可设置深度思考、月预算和单价。", classes="setting-tip")
            yield Static("", id="settings-error", markup=False)
            with Horizontal(id="settings-actions"):
                if self.online:
                    yield Button("恢复自动单价", id="price-auto")
                yield Button("Esc 取消", id="settings-back")
                yield Button("Ctrl+S 保存", id="settings-save")

    def on_mount(self):
        self.rounds = self.query_one("#rounds", Number)
        self.layout_for(self.app.size)
        self.rounds.focus()
        if self.online:
            self.update_thinking()

    def on_resize(self, event):
        if hasattr(self, "rounds"):
            self.layout_for(event.size)

    def layout_for(self, size):
        narrow = size.width < 56
        compact = narrow or size.height < 31
        self.set_class(narrow, "vertical-fields")
        self.set_class(compact, "compact-form")
        self.set_class(not self.online, "offline-form")
        for number in self.query(Number):
            number.compact = compact
        for button in self.query(Button):
            button.styles.height = 1 if compact else 3
            button.styles.padding = (0, 0 if narrow else 1)
        self.query_one("#settings-save", Button).label = "保存" if narrow else "Ctrl+S 保存"
        self.query_one("#settings-back", Button).label = "取消" if narrow else "Esc 取消"
        if self.online:
            self.query_one("#price-auto", Button).label = "自动单价" if narrow else "恢复自动单价"

    def action_close(self):
        self.dismiss(None)

    def update_thinking(self):
        on = self.query_one("#thinking", Switch).value
        self.query_one("#thinking-state", Static).update("已开启" if on else "已关闭")

    def on_switch_changed(self, event: Switch.Changed):
        event.stop()
        self.update_thinking()

    def warn(self, message):
        self.query_one("#settings-error", Static).update(
            message if safe_text(message) and self.app.session.safe(message) else "请检查输入。")

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        if event.input.field == ("price_out" if self.online else "output"):
            self.query_one("#settings-save").focus()
        else:
            self.focus_next()

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if event.button.id == "settings-save":
            self.action_apply()
        elif event.button.id == "settings-back":
            self.action_close()
        elif event.button.id == "price-auto":
            for key in ("price_in", "price_out"):
                self.query_one("#" + key, Number).value = ""
            self.warn("已清空手动单价。保存后生效。")

    def action_apply(self):
        values = {}
        for field in self.query(Number):
            key, value = field.field, field.value
            if key in LIMITS:
                if not re.fullmatch(r"[0-9]{1,9}", value):
                    self.warn(f"请填写{LIMITS[key]}，只能用非负整数。")
                    field.focus()
                    return
                values[key] = int(value)
            else:
                if not value and key != "budget":
                    values[key] = ""
                elif re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", value):
                    values[key] = value
                else:
                    self.warn(f"请检查{MONEY[key]}，小数可写成 0.01。")
                    field.focus()
                    return
        if self.online:
            values["thinking"] = self.query_one("#thinking", Switch).value
            if bool(values["price_in"]) != bool(values["price_out"]):
                self.warn("请输入完整的输入和输出单价，或同时留空。")
                return
        try:
            confirmation = self.save(**values)
        except ChatError as exc:
            self.warn(str(exc))
        except (OSError, sqlite3.Error):
            self.warn("本机设置无法保存，请核对存储状态。")
        else:
            self.dismiss(confirmation)
