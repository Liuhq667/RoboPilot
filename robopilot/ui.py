import asyncio
import sqlite3
from time import monotonic
from unicodedata import category

from markdown_it import MarkdownIt
from rich.cells import cell_len, set_cell_size
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Markdown, Static

from .transport import ChatError
from .model_picker import ModelPicker
from .operations import CHECK_PROMPT
from .settings_panel import SettingsPanel


SOURCES = {
    "demo": "模拟故障", "healthy": "模拟正常", "file": "本地快照",
    "ros2": "ROS 2 只读", "socketcan": "CAN 只读",
}
PROMPTS = {
    "robot": "请检查通用机器人状态，诊断故障并给出排查建议。",
    "yolo": "全面检查本机电脑配置，评估是否适合训练 YOLO。",
    "legs": "分析训练摘要，检查强化学习、模仿学习和策略部署。",
    "check": CHECK_PROMPT,
    "logs": "检查系统日志、报错和服务状态",
    "ros": "检查 ROS 2 节点、日志与话题频率",
    "balance": "/check 机器人突然失去平衡，请分析可能原因",
    "curves": "/check PPO 训练曲线",
    "transfer": "/check Sim2Real 检查",
}
BLOCKED = "疑似密钥，内容已拦截。请勿在对话框输入密钥。"


def plain(text: str) -> str:
    return "".join(c for c in text.expandtabs(4) if c == "\n" or category(c) not in ("Cc", "Cf", "Cs"))


def parser() -> MarkdownIt:
    return MarkdownIt("commonmark", {"html": False}).enable("table").disable(
        ["link", "image", "autolink", "entity"]
    )


class Prompt(Input):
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
    BINDINGS = [
        ("f1", "help", "帮助"),
        ("f2", "draft('robot')", "机器人诊断"),
        ("f3", "draft('yolo')", "YOLO 评估"),
        ("f4", "trace", "执行记录"),
        ("f5", "draft('legs')", "训练分析"),
        ("f6", "switch", "切换连接"),
        ("f7", "draft('check')", "运维体检"),
        ("f8", "preferences", "参数与预算"),
        Binding("escape", "cancel", "停止后续调用", priority=True),
        Binding("pageup", "page(-1)", "上页", priority=True),
        Binding("pagedown", "page(1)", "下页", priority=True),
    ]

    def __init__(self, session, *, chat_first=False, changes=None):
        super().__init__()
        self.session = session
        self.chat_first = chat_first
        self.pending_changes = dict(changes or {})
        self._drafts: dict[str, str] = {}
        self.connecting = False
        self.busy = False
        self.steps = 0
        self.trace_open = None
        self.cancel_requested = False

    def compose(self) -> ComposeResult:
        live = self.session.mode == "live"
        with Horizontal(id="header"):
            yield Static("◈  RoboPilot", id="brand")
            yield Static("", id="mode", classes="live" if live else "", markup=False)
            yield Button("管理 API", id="manage-button")
            yield Button("设置", id="settings-button")
        yield Static("", id="meter", markup=False)
        with Horizontal():
            with VerticalScroll(id="log"):
                with Vertical(id="home"):
                    yield Static(" ▄█▄ \n ▄█████████▄ \n▐█  ▀   ▀  █▌\n ▀█████████▀ ", id="bot")
                    yield Static("今天想排查什么？", id="welcome")
                    yield Static("选择一项检查，核对问题后按回车发送。", id="hint")
                    with Horizontal(id="tasks"):
                        yield Button(id="check")
                        yield Button(id="logs")
                        yield Button(id="ros")
                    with Horizontal(id="start"):
                        yield Button(id="robot")
                        yield Button(id="yolo")
                        yield Button(id="legs")
                    with Horizontal(id="analysis"):
                        yield Button(id="balance")
                        yield Button(id="curves")
                        yield Button(id="transfer")
                    yield Static("只读诊断   ·   运行环境与数据来源可用 /sources 查看", id="shortcuts")
            with Vertical(id="rail"):
                yield Static("本轮执行", id="trace-title")
                yield VerticalScroll(id="trace")
        intro = "在线计费，模型接收上下文和读数" if live else "离线只读 · /sources 数据来源"
        yield Static(intro, id="status", markup=False)
        with Horizontal(id="compose"):
            yield Prompt(placeholder="输入问题或 /help，勿粘贴密钥", id="prompt", select_on_focus=False)
            yield Button("发送 ↵", id="send")
        with Horizontal(id="model-row"):
            yield Button("选择模型 ▾", id="models-button")
            yield Button("＋ 添加 API", id="add-api")
            yield Static("", id="keys")
            yield Button("执行记录", id="trace-button")

    def on_mount(self) -> None:
        self.prompt = self.query_one(Prompt)
        self.log_view = self.query_one("#log", VerticalScroll)
        self.trace_view = self.query_one("#trace", VerticalScroll)
        self.timer = self.set_interval(0.25, self.tick, pause=True)
        self.reflow()
        client = getattr(self.session, "client", None)
        if client and self.session.mode == "live" and getattr(client, "profile_id", None):
            self.status("已恢复连接。普通提问按量计费，可能包含已保存的相关记忆。")
        self.catalog_notice()
        self.prompt.focus()
        if self.chat_first and not client:
            self.status("可先用 /check 做本地诊断。")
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

    def check_action(self, action, parameters):
        if self.screen_stack and isinstance(self.screen, ModalScreen) and action in (
                "switch", "preferences", "cancel", "page", "help", "draft", "trace"):
            return False
        return super().check_action(action, parameters)

    def on_unmount(self) -> None:
        self.cancel_requested = True
        self._drafts.clear()
        getattr(self.session, "cancel", lambda: None)()

    def reflow(self, size=None) -> None:
        width, height = size or self.size
        narrow = width < 108
        small = width < 72 or height < 22
        tiny = width < 48 or height < 17
        self.screen.set_class(narrow, "narrow")
        self.screen.set_class(height < 32, "short")
        self.screen.set_class(small, "small")
        self.screen.set_class(tiny, "tiny")
        labels = ("机器人诊断", "YOLO 评估", "训练分析")
        tasks = ("运维体检", "日志排查", "ROS 2 检查")
        if small:
            labels = ("诊断", "YOLO", "训练")
            tasks = ("体检", "日志" if tiny else "日志排查", "ROS 2")
        for button, label in zip(self.query("#start Button"), labels):
            button.label = label
        for button, label in zip(self.query("#tasks Button"), tasks):
            button.label = label
        lab = ("失衡", "PPO", "Sim2Real") if tiny else ("失衡排查", "PPO 曲线", "Sim2Real")
        for button, label in zip(self.query("#analysis Button"), lab):
            button.label = label
            button.tooltip = "本地检查 · " + PROMPTS[button.id].removeprefix("/check ")
        self.prompt.placeholder = "输入问题，勿粘贴密钥" if tiny else "输入问题或 /help，勿粘贴密钥"
        rail = self.trace_open if self.trace_open is not None else self.steps > 0 and not narrow
        self.query_one("#rail").display = rail
        self.log_view.display = not (rail and narrow)
        self.query_one("#brand", Static).update("RoboPilot" if tiny else "◈  RoboPilot")
        self.query_one("#manage-button").display = width >= 56
        self.query_one("#trace-button").display = width >= 61 and self.steps > 0
        self.query_one("#trace-button", Button).label = "返回对话" if not self.log_view.display else "执行记录"
        self.query_one("#add-api", Button).label = "＋ API" if width < 45 else "＋ 添加 API"
        self.query_one("#mode").set_class(self.session.mode == "live", "live")
        self.query_one("#settings-button", Button).display = width >= 52
        self.query_one("#robot").tooltip = "机器人数据源 · " + SOURCES.get(self.session.source, "未知来源")
        source = getattr(self.session, "source_label", SOURCES.get(self.session.source, "未知来源"))
        mode = "在线计费" if self.session.mode == "live" else "离线"
        client = getattr(self.session, "client", None)
        waiting = self.chat_first and not client
        model_button = self.query_one("#models-button", Button)
        model_name = self.session.model if client else "选择模型"
        room = max(10, min(width - (20 if width < 61 else 32), 40))
        model_button.label = (model_name if cell_len(model_name) <= room else
                              set_cell_size(model_name, room-1) + "…") + " ▾"
        model_button.tooltip = model_name
        self.query_one("#hint", Static).update("点击下方「添加 API」，添加后可直接选择模型。" if waiting
                                               else "选择一项检查，或直接输入问题。")
        if waiting:
            mode = "未选模型"
            choices = ("",)
        elif client and self.session.mode == "live":
            model = self.session.model
            received = client.reported_model
            status = "未确认" if not received else ("已回报" if received == model else f"返回 {received}")
            connection = getattr(client, "connection_name", "") or client.label
            name = f"{connection} · {model}"
            choices = (f"{name} · {status}  /  {source}", f"{name} · {status}", name, connection, model)
            self.query_one("#mode", Static).tooltip = "输入 /model 查看完整请求和接口返回的型号"
        else:
            choices = (f"{self.session.model}   /   {source}", source, "/sources")
        reserved = 14 if tiny else (25 if small else 30)
        suffix = (" · " if tiny else " ● " if width < 90 else "   ● ") + mode
        limit = width - reserved - (12 if width >= 52 else 0) - cell_len(suffix)
        detail = next((s for s in choices if cell_len(s) <= limit), "")
        if not detail and client and limit >= 5:
            detail = set_cell_size(choices[-1], limit - 1) + "…"
        title = detail + suffix if detail else mode
        self.query_one("#mode", Static).update(title)
        self.update_meter(width, height)
        self.query_one("#keys", Static).update("Esc 停止" if self.busy else "")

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
        parts = [thinking, usage, "/usage 用量明细"]
        line = "   ·   ".join(filter(None, parts))
        if cell_len(line) > width - 4:
            line = f"{thinking}  {usage}"
        if cell_len(line) > width - 4:
            line = f"{thinking}  /usage 明细"
        meter.update(line)

    def catalog_notice(self):
        client = getattr(self.session, "client", None)
        notice = getattr(client, "catalog_notice", "")
        if notice and self.session.safe(notice):
            self.status(plain(notice), "alert")

    def status(self, text: str, style: str = "") -> None:
        line = self.query_one("#status", Static)
        line.set_classes(style)
        line.update(text)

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
                self.steps, self.trace_open = 0, None
                await self.trace_view.remove_children()
                await self.log_view.remove_children(".role, .question, .answer, .error")
                self.query_one("#home").display = True
                if client:
                    if self.pending_changes:
                        self.session.configure(**self.pending_changes)
                        self.pending_changes.clear()
                    saved = "API 已保存" if client.profile_id else "已连接"
                    self.status(f"{saved} · {client.connection_name} · {client.model}　点下方模型名可切换，发送问题按量计费。")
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
        if not self.steps:
            self.status("尚无执行记录。提交问题后按 F4 查看。")
            return
        self.trace_open = not self.query_one("#rail").display
        self.reflow()

    def action_page(self, direction: int) -> None:
        view = self.log_view if self.log_view.display else self.trace_view
        view.scroll_relative(y=direction * max(1, view.size.height - 2), animate=False)

    def action_draft(self, name: str) -> None:
        if self.busy:
            return
        self.prompt.focus()
        if self.prompt.value.strip() and self.prompt.value not in PROMPTS.values():
            self.status("保留了当前草稿。清空输入框后即可填入示例。")
            return
        self.prompt.value = PROMPTS[name]
        self.prompt.cursor_position = len(self.prompt.value)
        self.status("本地检查，不调用云模型。按回车运行。" if self.prompt.value.startswith("/check ")
                    else "任务已填入，可编辑后按回车发送。")

    async def action_help(self) -> None:
        if not self.busy:
            self.query_one("#home").display = False
            if not self.log_view.display:
                self.action_trace()
            await self.show_answer(self.session.commands(), label="使用帮助")
            self.prompt.focus()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "send":
            await self.submit()
        elif event.button.id == "models-button":
            self.action_switch()
        elif event.button.id in ("manage-button", "add-api"):
            self.open_connections(add=event.button.id == "add-api")
        elif event.button.id == "trace-button":
            self.action_trace()
        elif event.button.id == "settings-button":
            self.action_preferences()
        else:
            self.action_draft(event.button.id)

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
        self.trace_open = None
        self.reflow()
        self.latest = "正在处理…"
        self.tick()
        self.timer.resume()
        self.query_one("#home").display = False
        await self.trace_view.remove_children()
        await self.log_view.mount(Static("你   " + text, classes="question", markup=False))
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
        kind = {"决策": "plan", "初始计划": "plan", "调整计划": "plan", "模型计划": "plan",
                "执行": "run", "缺少证据": "issue", "证据不足": "issue"}.get(line.partition(" · ")[0], "")
        await self.trace_view.mount(Static(f"{self.steps:02d}  {line}", classes=f"step {kind}", markup=False))
        self.trace_view.scroll_end(animate=False)
        self.latest = line
        self.tick()

    async def show_answer(self, text: str, label: str = "RoboPilot") -> None:
        heading = Static(label, classes="role", markup=False)
        answer = Markdown(text, parser_factory=parser, open_links=False, classes="answer")
        await self.log_view.mount(heading, answer)
        self.call_after_refresh(heading.scroll_visible, top=True, animate=False)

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
            self.action_trace()
        if message.error:
            await self.log_view.mount(Static(text, classes="error", markup=False))
            self.log_view.scroll_end(animate=False)
            self.status("本轮已停止，可以重新提问。", "alert")
        else:
            client = getattr(self.session, "client", None)
            heading = "RoboPilot"
            if client and not self.operation.startswith("/"):
                reported = client.reported_model or "未确认"
                heading = f"{client.label}  ·  请求 {self.session.model}  ·  接口返回 {reported}"
            await self.show_answer(text, label=heading)
            elapsed = monotonic() - self.started
            detail = "   ·   /plan 查看计划　/evidence 查看证据" if self.steps else ""
            self.status(f"已完成   {elapsed:.1f} s{detail}")
            if client and not self.operation.startswith("/") and not self.query_one("#meter").display:
                usage = self.current_usage()
                self.status(usage if 0 < cell_len(usage) <= self.size.width - 2 else "/usage 查看用量")
            if self.operation == "/refresh-models":
                self.catalog_notice()
        self.busy = False
        self.reflow()
        self.prompt.disabled = self.query_one("#send").disabled = False
        self.prompt.focus()
