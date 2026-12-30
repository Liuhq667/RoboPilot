import asyncio
import sqlite3
from time import monotonic
from unicodedata import category

from markdown_it import MarkdownIt
from rich.cells import cell_len, set_cell_size
from textual import events, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Markdown, Static

from .transport import ChatError
from .model_picker import ModelPicker
from .planning import LABELS
from .settings_panel import SettingsPanel


SOURCES = {
    "off": "本机只读", "file": "本地快照",
    "ros2": "ROS 2 只读", "socketcan": "CAN 只读",
}
BLOCKED = "疑似密钥或训练记录，内容已拦截。请勿在对话框输入私人数据。"


def plain(text: str) -> str:
    return "".join(c for c in text.expandtabs(4) if c == "\n" or category(c) not in ("Cc", "Cf", "Cs"))


def parser() -> MarkdownIt:
    return MarkdownIt("commonmark", {"html": False}).enable("table").disable(
        ["link", "image", "autolink", "entity"]
    )


class Prompt(Input):
    def _on_paste(self, event: events.Paste):
        event.stop()
        event.prevent_default()
        content, event.text = event.text, ""
        self.paste_text(content)

    def action_paste(self):
        self.paste_text(self.app.clipboard)

    def paste_text(self, content):
        if self.disabled or not content:
            return
        start, end = sorted(self.selection)
        before, after = self.value[:start], self.value[end:]
        lines = content.splitlines()
        joined = " ".join(lines)
        if len(before) + len(joined) + len(after) > 4000:
            self.app.status("问题最多 4000 字，请缩短后再粘贴。草稿已保留。", "alert")
            return
        compact = "".join((" " if part.lower().startswith("sk-") else "") + part
                          for part in map(str.strip, lines))
        for value in (content, joined, compact):
            if not self.app.session.safe(value) or not self.app.session.safe(before + value + after):
                self.app.status(BLOCKED, "alert")
                return
        if joined:
            self.replace(joined, start, end)

    def validate_value(self, value: str) -> str:
        clean = plain(value).replace("\n", " ")
        if value and (not self.app.session.safe(value) or (value != clean and not self.app.session.safe(clean))):
            self.app.status(BLOCKED, "alert")
            return ""
        return clean

    def on_unmount(self):
        self.clear()


class Progress(Message):
    def __init__(self, text: str):
        super().__init__()
        self.text = text


class Completed(Message):
    def __init__(self, text: str, error: bool = False):
        super().__init__()
        self.text = text
        self.error = error


class PilotApp(App):
    TITLE = "RoboPilot"
    CSS_PATH = "ui.tcss"
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, session, *, chat_first=False, changes=None):
        super().__init__()
        self.session = session
        self.chat_first = chat_first
        self.pending_changes = dict(changes or {})
        self._drafts: dict[str, str] = {}
        self.connecting = False
        self.busy = False
        self.steps = 0
        self.trace_open = False
        self.summary = None
        self.cancel_requested = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="header"):
            yield Static("◈  RoboPilot", id="brand")
            yield Static("", id="mode", markup=False)
            yield Button("新对话", id="new-chat")
            yield Button("管理 API", id="manage-button")
            yield Button("设置", id="settings-button")
        with Vertical(id="desk"):
            with Vertical(id="home"):
                yield Static("     ╷     \n╭────┴────╮\n│  ▰   ▰  │\n╰─────────╯", id="bot")
                yield Static("今天想排查什么？", id="welcome")
                yield Static("", id="hint", markup=False)
            with Horizontal(id="conversation"):
                yield VerticalScroll(id="log")
                with Vertical(id="rail"):
                    yield Static("本轮执行", id="trace-title")
                    yield VerticalScroll(id="trace")
            with Vertical(id="dock"):
                with Horizontal(id="status-row"):
                    yield Static("", id="status", markup=False)
                    yield Button("执行记录", id="trace-button")
                with Vertical(id="composer"):
                    yield Prompt(placeholder="描述问题，勿粘贴密钥", id="prompt", select_on_focus=False)
                    with Horizontal(id="model-row"):
                        yield Button("选择模型 ▾", id="models-button")
                        yield Button("＋ 添加 API", id="add-api")
                        yield Static("", id="space")
                        yield Button("发送", id="send")
                        yield Button("停止", id="stop")
                yield Static("", id="meter", markup=False)

    def on_mount(self) -> None:
        self.prompt = self.query_one(Prompt)
        self.log_view = self.query_one("#log", VerticalScroll)
        self.trace_view = self.query_one("#trace", VerticalScroll)
        for button in self.query(Button):
            button.active_effect_duration = 0
        self.timer = self.set_interval(0.25, self.tick, pause=True)
        self.reflow()
        client = getattr(self.session, "client", None)
        if client and self.session.mode == "live" and getattr(client, "profile_id", None):
            self.status("已恢复上次连接，提问可能包含对话和相关记忆。")
        self.catalog_notice()
        self.prompt.focus()
        if self.chat_first and not client:
            self.status("")
            try:
                profiles = self.session.store.profiles()
                if profiles:
                    last = profiles[0]
                    self.connect_action("restore", (last["id"], last["model"]))
            except ChatError as error:
                self.status(str(error), "alert")

    def on_resize(self, event) -> None:
        if hasattr(self, "prompt") and not isinstance(self.screen, ModalScreen):
            self.reflow(event.size)

    def on_unmount(self) -> None:
        self.cancel_requested = True
        self._drafts.clear()
        getattr(self.session, "cancel", lambda: None)()

    def reflow(self, size=None) -> None:
        width, height = size or self.size
        small = width < 72 or height < 22
        tiny = width < 48 or height < 17
        narrow = width < 108
        home = self.query_one("#home").display
        side = max(0, (width - (86 if home else 124)) // 2)
        self.query_one("#desk").styles.margin = (0, side)
        live = self.session.mode == "live"
        client = getattr(self.session, "client", None)
        waiting = self.chat_first and not client
        for name, flag in (("narrow", narrow), ("short", height < 25), ("small", small),
                           ("tiny", tiny), ("welcome", home)):
            self.screen.set_class(flag, name)
        self.query_one("#conversation").display = not home
        self.query_one("#new-chat").display = not home
        self.query_one("#new-chat", Button).label = "新建" if width < 48 else "新对话"
        self.query_one("#manage-button").display = width >= 56
        for control in ("#new-chat", "#manage-button", "#settings-button", "#models-button", "#add-api"):
            self.query_one(control).disabled = self.busy
        running = self.busy and not self.connecting
        self.query_one("#send").display = not running
        self.query_one("#stop").display = running
        self.query_one("#stop").disabled = self.cancel_requested
        self.query_one("#rail").display = rail = bool(self.steps and self.trace_open)
        self.log_view.display = not (rail and narrow)
        self.query_one("#trace-button").display = self.steps > 0
        self.query_one("#trace-button", Button).label = (
            "返回对话" if rail and narrow else "收起记录" if rail else "执行记录")
        self.query_one("#brand", Static).update("RoboPilot" if tiny else "◈  RoboPilot")
        self.query_one("#add-api", Button).label = "API" if width < 36 else "＋ API" if width < 54 else "＋ 添加 API"
        self.query_one("#add-api").display = not client
        self.prompt.placeholder = "输入问题，勿粘贴密钥" if tiny else "描述现象或粘贴报错信息，勿粘贴密钥"
        source = getattr(self.session, "source_label", SOURCES.get(self.session.source, "未知来源"))
        model_button = self.query_one("#models-button", Button)
        model = self.session.model if client else "选择模型"
        room = max(4, min(width - (20 if tiny else 24), 44))
        model_button.label = (model if cell_len(model) <= room else set_cell_size(model, room-1) + "…") + " ▾"
        model_button.tooltip = model
        state = "在线计费" if live else "未选模型" if waiting else "离线"
        mode = self.query_one("#mode", Static)
        mode.set_class(live, "live")
        if client and live:
            connection = getattr(client, "connection_name", "") or client.label
            choices = (f"{connection} · {model}  /  {source}", f"{connection} · {model}", connection)
            mode.tooltip = f"请求 {model} · 接口返回 {client.reported_model or '未确认'} · {source}"
        else:
            choices = (source,)
            mode.tooltip = source
        limit = width - 44 - (12 if width >= 56 else 0) - (0 if home else 9)
        detail = next((item for item in choices if cell_len(item) <= limit), "")
        mode.update(f"{detail}   ·   {state}" if detail else state)
        if waiting:
            hint = "添加 API 后可以在线问答。训练记录仅在本机分析。"
        elif live:
            hint = "提问会将上下文和工具结果发送给所选模型。"
        else:
            hint = "试着问我「最近的系统日志里有哪些错误？」"
        self.query_one("#hint", Static).update(hint)
        self.update_meter(width, height)
        if self.summary:
            self.render_summary(width)

    def current_usage(self):
        try:
            usage = getattr(self.session, "usage_line", lambda: "")()
        except (sqlite3.Error, OSError, ChatError):
            return "本机用量暂不可用"
        return plain(usage) if self.session.safe(usage) else BLOCKED

    def update_meter(self, width, height):
        meter = self.query_one("#meter", Static)
        meter.display = self.session.mode == "live" and height >= 18
        if not meter.display or self.busy:
            return
        usage = self.current_usage()
        thinking = "深度思考开" if getattr(getattr(self.session, "client", None), "thinking", False) else "深度思考关"
        parts = [thinking, usage]
        line = "   ·   ".join(filter(None, parts))
        if cell_len(line) > width - 4:
            line = f"{thinking}  {usage}"
        if cell_len(line) > width - 4:
            line = f"{thinking}  ·  详细用量见设置"
        meter.update(line)

    def catalog_notice(self):
        client = getattr(self.session, "client", None)
        notice = getattr(client, "catalog_notice", "")
        if notice and self.session.safe(notice):
            self.status(plain(notice), "alert")

    def status(self, text: str, style: str = "") -> None:
        self.summary = None
        line = self.query_one("#status", Static)
        line.set_classes(style)
        line.update(text)
        self.query_one("#status-row").display = bool(text or self.steps)

    def render_summary(self, width):
        label, rounds, count, elapsed = self.summary
        if width >= 68:
            text = f"{label}  ·  {rounds} 轮决策  ·  {count} 项独立调用  ·  {elapsed:.1f} s"
        elif width >= 42:
            text = f"{label} · {count} 项调用 · {elapsed:.1f} s"
        else:
            text = f"{label} · {count} 项"
        self.query_one("#status", Static).update(text)

    def tick(self) -> None:
        elapsed = monotonic() - self.started
        dot = "◐◓◑◒"[int(elapsed * 4) % 4]
        if self.cancel_requested:
            self.status(f"等待当前调用返回，已发出的请求无法撤回。   {elapsed:.1f} s", "alert")
        else:
            self.status(f"{dot}  {elapsed:.1f} s   {self.latest}", "busy")

    def action_cancel(self) -> None:
        if self.busy and not self.connecting and not self.cancel_requested:
            self.cancel_requested = True
            self.query_one("#stop").disabled = True
            getattr(self.session, "cancel", lambda: None)()
            self.tick()

    def action_switch(self) -> None:
        if self.busy:
            return
        try:
            items, current = self.session.model_choices()
        except ChatError as error:
            self.status(str(error), "alert")
            return
        favorite = getattr(getattr(self.session, "store", None), "toggle_favorite", None)
        self.push_screen(ModelPicker(items, current, favorite=favorite), self.picked_model)

    def action_preferences(self):
        if self.busy:
            return
        try:
            view = self.session.settings_view()
        except ChatError as error:
            self.status(str(error), "alert")
            return
        except (sqlite3.Error, OSError):
            self.status("无法读取本机设置。", "alert")
            return
        panel = SettingsPanel(view, self.session.configure, online=self.session.mode == "live",
                              model=self.session.model)
        self.push_screen(panel, self.preferences_done)

    def preferences_done(self, confirmation):
        self.reflow()
        self.prompt.focus()
        if confirmation:
            self.status(plain(confirmation) if self.session.safe(confirmation) else BLOCKED)

    async def picked_model(self, choice):
        self.reflow()
        self.prompt.focus()
        if choice in ("add", "manage"):
            self.open_connections(add=choice == "add")
        elif choice == "refresh":
            if self.session.mode == "live":
                await self.submit("/refresh-models")
            else:
                self.status("选择在线模型后可以刷新目录。")
        elif isinstance(choice, tuple):
            identifier, model = choice
            client = self.session.client
            if client and identifier == (client.profile_id or "temporary"):
                if self.session.model != model:
                    try:
                        self.session.ask("/model " + model)
                        self.reflow()
                        self.status(f"已切换至 {model}，对话已保留。")
                    except ChatError as error:
                        self.status(str(error), "alert")
            else:
                self.connect_action("select", choice)

    def open_connections(self, *, add=False):
        if self.busy:
            return
        from .chooser import ConnectionPanel
        store = getattr(self.session, "store", None)
        if store is None:
            from .profiles import ProfileStore
            store = self.session.store = ProfileStore()
        try:
            profiles = store.profiles()
        except ChatError as error:
            self.status(str(error), "alert")
            return
        panel = ConnectionPanel(profiles, add=add, probe=store.test_api)
        self.push_screen(panel, self.connection_choice)

    def connection_choice(self, choice):
        self.prompt.focus()
        if choice:
            self.connect_action("delete" if "delete" in choice else "add", choice)
        else:
            self.reflow()

    def _switch_connection(self, client):
        previous = self.session.client
        self.session.switch_client(client)
        if client is None:
            self.prompt.clear()
            return
        draft = self._drafts.pop(client.profile_id, "")
        if previous is None:
            draft = self.prompt.value or draft
        elif previous.profile_id and self.prompt.value:
            self._drafts[previous.profile_id] = self.prompt.value
        self.prompt.value = draft
        self.prompt.cursor_position = len(self.prompt.value)

    def connect_action(self, action, payload):
        if self.busy:
            return
        self.busy = self.connecting = True
        self.prompt.disabled = self.query_one("#send").disabled = True
        self.reflow()
        self.status("正在删除本机连接…" if action == "delete" else "正在载入连接和模型清单…")
        store = self.session.store

        async def apply():
            try:
                if action == "delete":
                    await asyncio.to_thread(store.delete, payload["delete"])
                    self._drafts.pop(payload["delete"], None)
                    if getattr(self.session.client, "profile_id", None) != payload["delete"]:
                        self.status("已删除所选 API 和本机凭据。")
                        return
                    client = None
                elif action == "add":
                    client = await asyncio.to_thread(store.add_api, payload)
                else:
                    client = await asyncio.to_thread(store.pick, *payload)
                if self.session.stopping.is_set():
                    return
                self._switch_connection(client)
                self.chat_first = True
                self.steps, self.trace_open = 0, False
                await self.trace_view.remove_children()
                await self.log_view.remove_children(".role, .question, .answer, .error")
                self.query_one("#home").display = True
                if client:
                    if self.pending_changes:
                        self.session.configure(**self.pending_changes)
                        self.pending_changes.clear()
                    if action == "restore":
                        self.status("")
                    elif action == "add":
                        self.status(("API 已保存，已选中 " if client.profile_id else "本次已连接，未保存 · ") + client.model)
                    else:
                        self.status("已切换连接，已开启新对话。")
                    self.catalog_notice()
                else:
                    self.status("已删除此 API 和本机凭据。请重新选择模型。")
            except ChatError as error:
                self.status(str(error) if self.session.safe(str(error)) else BLOCKED, "alert")
            except Exception:
                self.status("连接操作未完成，请检查本机存储和服务配置。", "alert")
            finally:
                if isinstance(payload, dict):
                    payload.clear()
                self.busy = self.connecting = False
                if self.is_running and not isinstance(self.screen, ModalScreen):
                    self.prompt.disabled = self.query_one("#send").disabled = False
                    self.reflow()
                    self.prompt.focus()

        self.run_worker(apply(), name="更新模型连接")

    def action_trace(self) -> None:
        if self.steps:
            self.trace_open = not self.trace_open
            self.reflow()
            if not self.busy:
                self.prompt.focus()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "send":
            await self.submit()
        elif event.button.id == "stop":
            self.action_cancel()
        elif event.button.id == "new-chat":
            await self.submit("/new")
        elif event.button.id == "models-button":
            self.action_switch()
        elif event.button.id in ("manage-button", "add-api"):
            self.open_connections(add=event.button.id == "add-api")
        elif event.button.id == "trace-button":
            self.action_trace()
        elif event.button.id == "settings-button":
            self.action_preferences()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input is self.prompt:
            await self.submit()

    async def submit(self, preset=None) -> None:
        text = preset or self.prompt.value.strip()
        if self.busy or not text:
            return
        if text == "/exit":
            getattr(self.session, "cancel", lambda: None)()
            self.exit()
            return
        if len(text) > 4000:
            self.status("问题最多 4000 字，请缩短后再发送。", "alert")
            return
        if self.chat_first and not self.session.client and not text.startswith("/"):
            self.status("草稿已保留。请先选择模型或添加 API，确认后再发送。")
            self.action_switch()
            return
        if not preset:
            self.prompt.value = ""
        if not self.session.safe(text):
            self.status(BLOCKED, "alert")
            return
        self.busy = True
        self.cancel_requested = False
        self.prompt.disabled = self.query_one("#send").disabled = True
        self.started = monotonic()
        self.operation = text.partition(" ")[0]
        self.previous_chat = getattr(self.session, "chat_id", None)
        self.steps = 0
        self.trace_open = False
        self.query_one("#home").display = False
        self.reflow()
        self.latest = "正在处理…"
        self.tick()
        self.timer.resume()
        await self.trace_view.remove_children()
        from .request_policy import has_path
        op, _, arg = text.partition(" ")
        content = arg if op.startswith("/") and "/" not in op[1:] else text
        visible = "本机路径已隐藏" if has_path(content) else text
        await self.log_view.mount(Static("你   " + visible, classes="question", markup=False))
        self.log_view.scroll_end(animate=False)
        self.run_session(text)

    @work(thread=True)
    def run_session(self, text: str) -> None:
        def emit(line):
            if self.cancel_requested:
                raise ChatError("已取消后续步骤。已发出的请求无法撤回。")
            if not self.post_message(Progress(line)):
                raise ChatError("界面已关闭，停止后续调用。")

        try:
            if self.cancel_requested:
                raise ChatError("已取消后续步骤。")
            answer = self.session.ask(text, emit)
            self.post_message(Completed(answer))
        except ChatError as error:
            self.post_message(Completed(str(error), error=True))
        except Exception:
            self.post_message(Completed("本轮未完成。可用 /help 查看用法，未自动重试。", error=True))

    async def on_progress(self, message: Progress) -> None:
        line = plain(message.text).replace("\n", " ")
        if not self.session.safe(line):
            line = BLOCKED
        self.steps += 1
        if self.steps == 1:
            self.reflow()
        self.query_one("#trace-title", Static).update(f"本轮执行  /  {self.steps:02d}")
        phase, _, detail = line.partition(" · ")
        kind = {"决策": "plan", "初始计划": "plan", "调整计划": "plan", "模型计划": "plan",
                "执行": "run", "缺少证据": "issue", "证据不足": "issue"}.get(phase, "")
        await self.trace_view.mount(Static(f"{self.steps:02d}  {line}", classes=f"step {kind}", markup=False))
        self.trace_view.scroll_end(animate=False)
        if phase == "执行":
            self.latest = "正在执行 · " + LABELS.get(detail.removesuffix("()"), detail)
        elif phase == "决策":
            self.latest = f"{detail} · 正在判断下一步"
        elif phase == "选择":
            self.latest = "准备调用 " + "、".join(LABELS.get(name, name) for name in detail.split(" + "))
        else:
            self.latest = line
        self.tick()

    async def show_answer(self, text: str, label: str = "RoboPilot") -> None:
        heading = Static(label, classes="role", markup=False)
        answer = Markdown(text, parser_factory=parser, open_links=False, classes="answer")
        await self.log_view.mount(heading, answer)
        questions = self.log_view.query(".question")
        anchor = heading
        if questions and questions.last().size.height <= max(1, self.log_view.size.height // 4):
            anchor = questions.last()
        self.call_after_refresh(anchor.scroll_visible, top=True, animate=False)

    async def on_completed(self, message: Completed) -> None:
        self.timer.pause()
        text = plain(message.text)
        if not self.session.safe(text):
            text, message.error = BLOCKED, True
        switched = self.previous_chat != getattr(self.session, "chat_id", None)
        if not message.error and (self.operation in ("/new", "/clear") or
                                  (switched and self.operation in ("/resume", "/delete"))):
            await self.log_view.remove_children(".role, .question, .answer, .error")
        if not self.log_view.display:
            self.trace_open = False
            self.log_view.display = True
        if message.error:
            await self.log_view.mount(Static(text, classes="error", markup=False))
            self.log_view.scroll_end(animate=False)
            self.status("本轮已停止，可以重新提问。", "alert")
        elif self.operation == "/new":
            self.query_one("#home").display = True
            self.status("")
        else:
            client = getattr(self.session, "client", None)
            result = getattr(self.session, "last", None) if self.steps else None
            online = result.get("online") if result else False
            heading = "RoboPilot"
            if client and online:
                reported = client.reported_model or "未确认"
                heading += f"   ·   {client.label}   ·   {self.session.model}"
                if reported != self.session.model:
                    heading += f"   ·   接口返回 {reported}"
            await self.show_answer(text, label=heading)
            elapsed = monotonic() - self.started
            self.status("已完成" if self.steps else "")
            if result and result["rounds"]:
                self.summary = ("已完成" if online else "本地检查", result["rounds"], len(result["evidence"]), elapsed)
            elif result and not result["rounds"]:
                self.status("未采集 · 没有可用数据源")
            if self.operation == "/refresh-models":
                self.catalog_notice()
        self.busy = False
        self.reflow()
        self.prompt.disabled = self.query_one("#send").disabled = False
        self.prompt.focus()
