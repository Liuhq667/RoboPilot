from contextlib import suppress
import sqlite3
from threading import Event, RLock

from . import agent_runtime, autonomy, commands, planning, project_commands
from .adapters import register
from .integrations import BUILTINS
from .mcp_bridge import load_mcp_tools
from .memory import DEFAULT_DB, Memory
from .meter import Meter
from .operations import Sources
from .privacy import safe_text, training_record
from .profiles import model_choices
from .request_policy import _recent, protected_input, route
from .robot import Robot
from .tools import registry
from .transport import ChatError


class Session:
    def __init__(self, client=None, *, source="off", path=None, training=None,
                 db=DEFAULT_DB, save_history=False, store=None, sources=None,
                 metrics=None, sim2real=None, mcp=None, project_root=None,
                 adapters=BUILTINS, **adapter_roots):
        self.client = client
        self.store = store
        self.mode = "live" if client else "offline"
        self.model = client.model if client else "本地规则"
        self.source, self.path, self.training = source, path, training
        self.sources = sources or Sources()
        self.metrics, self.sim2real = metrics, sim2real
        self.adapters = register(self, adapters, adapter_roots)
        self.project_root = project_root
        self.project_cache = {}
        self.lesson = 0
        self.mcp_tools = load_mcp_tools(mcp, self.safe)
        self.archive = save_history
        self.temporary = db == ":memory:"
        self.lock = RLock()
        self.stopping = Event()
        self.cancelled = Event()
        self.memory = Memory(getattr(client, "scope", client.provider) if client else "offline", db)
        self.meter = Meter(self.memory, client)
        self._reset()

    def _reset(self):
        self.chat_id, self.turns, self.events, self.last = None, [], [], None
        self.agent_history = []
        self.project_cache.clear()

    def switch_client(self, client):
        with self.lock:
            old_scope = self.memory.scope
            self.memory.scope = client.scope if client else "offline"
            try:
                meter = Meter(self.memory, client)
            except Exception:
                self.memory.scope = old_scope
                raise
            if self.client:
                self.client.clear_reasoning()
            self.client = client
            self.meter = meter
            self.mode = "live" if client else "offline"
            self.model = client.model if client else "本地规则"
            self._reset()

    def close(self):
        self.stopping.set()
        self.cancel()
        with self.lock, suppress(sqlite3.Error):
            self.project_cache.clear()
            self.memory.db.close()

    def cancel(self):
        self.cancelled.set()

    def _check_cancel(self):
        if self.cancelled.is_set() or self.stopping.is_set():
            raise ChatError("已取消后续步骤。已发出的请求无法撤回。")

    def safe(self, text):
        return safe_text(text, self.client.key if self.client else "") and not training_record(text)

    def commands(self):
        return commands.commands(self)

    @property
    def source_label(self):
        return self.sources.label

    def _tools(self, question=""):
        allowed, _ = planning.scope(question, fold=False)
        return registry(Robot(self.source, path=self.path), self.training, sources=self.sources.for_question(allowed),
                        metrics=self.metrics, sim2real=self.sim2real) | self.mcp_tools

    def model_choices(self):
        return model_choices(self.store, self.client)

    def _remember_model(self, success=False):
        if not self.store or not hasattr(self.store, "remember"):
            return True
        try:
            self.store.remember(self.client, success=success)
            return True
        except (ChatError, sqlite3.Error, OSError):
            return False

    def settings_view(self):
        with self.lock:
            self.meter.reload()
            view = self.meter.view()
            if autonomy.enabled(self.client):
                view["agent_limits"] = autonomy.LIMIT_NOTE
            return view

    def configure(self, **changes):
        with self.lock:
            self.meter.reload()
            self.meter.configure(**changes)
            where = "本次连接" if self.temporary else "本机"
            return f"设置已保存到{where}，下一题生效。"

    def usage_line(self):
        if not self.client:
            return ""
        if self.last and self.last.get("local_assessment"):
            return "仅本地评估，未调用在线模型"
        if self.last and not self.last.get("online") and (
                planning.PRIVATE_TOOLS | {"inspect_project"} | {a.tool for a in self.adapters}
        ).intersection(self.last.get("checklist", {})):
            return "仅本地分析，未调用在线模型"
        return "本题 " + self.meter.turn.short(self.meter.sign) if self.meter.turn.count else "尚无在线用量"

    def ask(self, text, emit=lambda line: None):
        with self.lock:
            self.cancelled.clear()
            self._check_cancel()
            try:
                return self._ask(text.strip(), emit)
            except sqlite3.Error:
                raise ChatError("本地数据库不可用。若本轮已发出请求，请先核对用量。") from None

    def review_modules(self, question, tools, trace):
        return agent_runtime.review_modules(self, question, tools, trace)

    def _ask(self, text, emit):
        if not self.safe(text) or not 1 <= len(text) <= 4000:
            raise ChatError("内容为空、超过 4000 字或疑似包含密钥、训练记录，已拦截。")
        autonomous = autonomy.enabled(self.client) and not text.startswith("/")
        if autonomous and not protected_input(text, self.adapters):
            return agent_runtime.autonomous(self, text, emit)
        if autonomous or not autonomy.enabled(self.client):
            self.agent_history.clear()
        request, selector = route(self, text)
        if request is not None:
            return project_commands.execute(self, request, emit)
        if selector is not None:
            return selector.execute(self, emit)
        local_check = text.partition(" ")[0] == "/check"
        if text.startswith("/") and not local_check:
            answer = commands.execute(self, text)
            if not self.safe(answer):
                raise ChatError("本地结果包含敏感或异常内容，已拦截。")
            return answer

        return agent_runtime.diagnose(self, text, local_check, emit, _recent, protected=autonomous)
