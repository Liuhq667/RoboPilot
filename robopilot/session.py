from contextlib import suppress
from functools import partial
import json
import re
import sqlite3
from threading import Event, RLock

from .transport import ChatError
from . import h10, knowledge, project_commands
from .graph import run_turn
from .memory import DEFAULT_DB, FACT_KINDS, Memory
from .meter import Meter, Totals
from .profiles import model_choices, model_status
from .privacy import safe_text, training_record
from .operations import CHECK_PROMPT, Sources
from .robot import Robot, SOURCES
from .tools import Tool, registry, run
from .mcp_bridge import load_mcp_tools
from . import planning


HELP = """### 排查问题

直接描述遇到的故障，或发送 `/check 系统日志` 做本地检查。用 `/sources` 核对数据来源。

- 提问示例 `/examples`　体检 `/check`　日志 `/check 错误日志`
- 源码课　`/learn` 目录　`/learn 1` 第一章　`/learn next` 下一章
- 预览计划 `/plan 机器人失去平衡`　查看上次计划 `/plan`
- 查看“执行记录”或输入 `/trace`，用 `/evidence` 核对读数
- 训练与迁移（仅本机，不归档）　`/check PPO 训练曲线`　`/check Sim2Real 检查`
- 项目源码　`/project 目录` 选择并分析，`/project` 重查，`/project env` 核对运行环境
- 复核预览　`/project preview` 在本机查看可发送的项目特征
- 在线复核　`/project ai` 仅发送匿名模块关系和技术标签，可能计费
- H10 实验记录　`/h10`　`/h10 list`　`/h10 编号`，仅在本地检查
- 工具与技能　`/tools`　`/skills`　`/skill locomotion`　`/search 关节离线`
- 本机 MCP　列表 `/mcp`　运行 `/mcp 工具名`

### 模型与费用

点输入框下方的模型名切换型号。同一 API 保留对话、共享月预算，切换 API 会新开对话。
在线提问可能计费。点“停止”可取消后续步骤，已发出的请求无法撤回。请勿在对话中输入密钥。

- 当前型号 `/model`　清单 `/models`　切换 `/model 模型ID`
- 向服务商更新清单 `/refresh-models`
- 设置 `/settings`　限制 `/limits 0 0 4096`　深度思考 `/thinking on` 或 `/thinking off`
- 用量 `/usage`　月预算 `/budget 金额`（0 关闭）
- 每百万 Token 单价　`/price 输入单价 输出单价`　`/price auto`

### 对话与记忆

归档默认关闭，加 `--save-history` 开启。仅 `/remember` 写入长期记忆，在线提问会携带当前连接的偏好及最多三条相关分类记忆。

- 查看 `/history`　新建 `/new`　清空并删除本次归档 `/clear`
- 归档　`/sessions`　`/resume 编号`　`/delete 编号`
- 偏好　`/remember 优先列出异常项`　`/memory`　`/forget 编号`
- 分类记忆　`/remember 设备 训练机 = RTX 4060`　`/recall 训练机`　`/forget F1`
- 帮助 `/help`　退出 `/exit`"""

EXAMPLES = """### 复制一条问题试试

- 机器人诊断
- 运维体检
- 检查主机 CPU、内存和温度
- 检查系统日志、报错和服务状态
- 检查 ROS 2 节点、日志与话题频率
- 检查 USB 串口、电机、IMU 和 CAN
- 检查训练摘要和策略部署
- 只看我的显卡和显存
- 全面检查本机电脑配置，评估是否适合训练 YOLO。

离线模式按关键词检查已接入的数据。开启 --live 后，由模型自主选择工具。"""


def numbered(text):
    if not text.isascii() or not text.isdecimal() or not 1 <= len(text) <= 12:
        raise ChatError("请输入有效的数字编号。")
    return int(text)


def _list(rows):
    return "\n".join(f"- {name}　{body}" for name, body in rows) or "暂无记录。"


LOCAL_ONLY = re.compile(r"只在本地|仅在本地|(?:不(?:要|用|需要)?|别|禁止|无需)(?:再|去|帮我|自动|直接|擅自)*联网")
NO_UPLOAD = re.compile(r"(?:不要|禁止|别|无需|不用|不允许|不能|不得).{0,32}(?:上传|分享|发送|外发|上云)")
TRAINING_DATA = re.compile(r"训练(?:的)?(?:日志|摘要|数据|情况|记录|结果|表现)|"
                           r"\btraining (?:summary|records?|results?|data)\b", re.I)


def _private(text, intent, denied):
    return (not planning.PRIVATE_TOOLS.isdisjoint((*intent.names, *denied))
            or intent.kind != "concept" and TRAINING_DATA.search(text))


def _local_history(text):
    return (text.startswith("/") or LOCAL_ONLY.search(text) or NO_UPLOAD.search(text)
            or project_commands.query(text) or h10.query(text) is not None
            or _private(text, planning.analyze(text), planning.excluded(text)))


def _recent(turns):
    pairs = []
    total = 0
    for q, a in reversed(turns[-6:]):
        if _local_history(q):
            continue
        total += len(q) + len(a)
        if total > 12000:
            break
        pairs.append([{"role": "user", "content": q}, {"role": "assistant", "content": a}])
    return [m for pair in reversed(pairs) for m in pair]


class Session:
    def __init__(self, client=None, *, source="off", path=None, training=None,
                 db=DEFAULT_DB, save_history=False, store=None, sources=None,
                 metrics=None, sim2real=None, mcp=None, h10_root=None, project_root=None):
        self.client = client
        self.store = store
        self.mode = "live" if client else "offline"
        self.model = client.model if client else "本地规则"
        self.source, self.path, self.training = source, path, training
        self.sources = sources or Sources()
        self.metrics, self.sim2real = metrics, sim2real
        self.h10_root = h10_root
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
        scope = "仅本次进程" if self.temporary else "本地 SQLite"
        archive = "开启" if self.archive else "关闭"
        return HELP + f"\n\n当前偏好存储 · {scope}。问答归档 · {archive}。"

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
            return self.meter.view()

    def configure(self, **changes):
        with self.lock:
            self.meter.reload()
            self.meter.configure(**changes)
            where = "本次连接" if self.temporary else "本机"
            return f"设置已保存到{where}，下一题生效。"

    def usage_line(self):
        if not self.client:
            return ""
        if self.last and not self.last.get("online") and (
                planning.PRIVATE_TOOLS | {"inspect_h10", "inspect_project"}).intersection(self.last.get("checklist", {})):
            return "仅本地分析，未调用在线模型"
        return "本题 " + self.meter.turn.short(self.meter.sign) if self.meter.turn.count else "尚无在线用量"

    def _settings_command(self, op, value):
        self.meter.reload()
        if op == "/settings":
            return (self.meter.summary() + "\n\n/limits 模型请求次数 工具次数 [每次输出上限]，前两项 0 不限。"
                    "\n\n/thinking on 或 off　/usage　/budget 金额　/price 输入单价 输出单价　/price auto")
        if op == "/usage":
            note = "临时模式，仅统计本次连接，不读取之前的预算和用量。\n\n" if self.temporary and self.client else ""
            return note + self.meter.report()
        args = value.split()
        if op == "/limits" and len(args) in (2, 3):
            changes = dict(zip(("rounds", "calls", "output"), args))
        elif op == "/thinking" and value in ("on", "off"):
            changes = {"thinking": value == "on"}
        elif op == "/budget" and len(args) == 1:
            changes = {"budget": value}
        elif op == "/price" and (len(args) == 2 or value == "auto"):
            first, second = ("", "") if value == "auto" else args
            changes = {"price_in": first, "price_out": second}
        else:
            raise ChatError("设置格式有误。点击“设置”或输入 /settings 查看示例。")
        return self.configure(**changes) + "\n\n" + self.meter.summary()

    def _model_command(self, op, value):
        if not self.client:
            if op == "/models" and self.store and self.store.profiles():
                return "\n".join(f"- {item['name']} · {item['model']}" for item in self.store.profiles())
            return "尚未选择在线模型。点对话框下方的“选择模型”或“添加 API”。"
        client = self.client
        if op == "/models":
            items, _ = self.model_choices()
            lines = []
            for item in items:
                rows = ["- " + ("★ " if m in item.get("favorites", []) else "") +
                        f"{m}　{model_status(item, m)}" for m in item["models"]]
                lines.append(f"**{item['provider']} · {item['name']}**\n\n" + "\n".join(rows))
            return "\n\n".join(lines) + "\n\n点击输入框下方的模型名切换。实际可用性取决于账号权限和模型的工具调用能力。"
        if op == "/refresh-models":
            if not self.store:
                raise ChatError("当前没有可刷新的 API 目录。")
            count = self.store.refresh(client)
            return f"已从 {client.label} 获取 {count} 个模型。点击当前模型名查看，或输入 /models。"
        note = ""
        if value:
            client.select_model(value)
            self.model = client.model
            self.meter.reload()
            saved = self._remember_model() and client.profile_id and getattr(client, "persist_choice", True)
            note = ("已记住本连接的选择。" if saved else "本次切换生效。") + "保留当前对话，费用可能变化。\n\n"
        reported = client.reported_model or "未确认（尚未收到有效的模型字段）"
        saved = "已保存到本机" if getattr(client, "profile_id", None) else "未保存为连接"
        connection = getattr(client, "connection_name", "") or client.label
        return (note + f"- 服务商　{client.label}\n- 连接　{connection} · {saved}\n- 服务地址　{client.endpoint}\n"
                f"- 请求模型　{client.model}\n- 最近一次接口返回　{reported}\n\n"
                "点击输入框下方的模型名或输入 /models 查看全部型号。")

    def _local(self, text):
        op, _, value = text.partition(" ")
        value = value.strip()
        if op == "/learn":
            from .lessons import read
            self.lesson, answer = read(value, self.lesson)
            return answer
        if op in ("/settings", "/limits", "/usage", "/budget", "/price", "/thinking"):
            return self._settings_command(op, value)
        if op == "/sample":
            return "已移除样例切换。使用 /sources 核对当前数据来源。"
        if op == "/sources":
            fallback = "未配置"
            return "\n".join("- " + s for s in [*self.sources.describe(),
                             "关节诊断　" + SOURCES[self.source],
                             "训练分析　" + ("仅本地摘要" if self.training else fallback),
                             "训练曲线　" + ("仅本地 CSV" if self.metrics else fallback),
                             "项目源码　" + ("已选目录，/project 重新扫描" if self.project_root
                                         else "未配置，/project 加本机目录"),
                             "EvoBot-H10　" + ("已指定目录，/h10 仅本地读取" if self.h10_root else fallback),
                             "Sim2Real　" + ("仅本地对照文件" if self.sim2real else fallback),
                             f"MCP　已启用 {len(self.mcp_tools)} 个工具"])
        if op == "/plan":
            if value:
                request, selector = self._route(value)
                if request:
                    return planning.describe(project_commands.plan(request), preview=True)
                if selector is not None:
                    return planning.describe(self._h10_plan("待检查"), preview=True)
                try:
                    intent = planning.analyze(value)
                    tools = planning.restrict(intent, self._tools(value), planning.excluded(value))
                except ValueError as error:
                    return str(error)
                return planning.describe(planning.review(intent, {}, tools), preview=True)
            if not self.last:
                return "尚未执行任务。用 /plan 加问题预览，无需联网。"
            return planning.describe(self.last["checklist"])
        if op == "/mcp":
            if not value:
                if not self.mcp_tools:
                    return "MCP 默认关闭。审阅本机服务后，启动时用 --mcp 指定配置文件。"
                return _list((name, tool.description) for name, tool in self.mcp_tools.items())
            if value not in self.mcp_tools:
                raise ChatError("该 MCP 工具未启用。输入 /mcp 核对已授权名称。")
            result = run(self.mcp_tools[value], {}, self.safe)
            return _list(result.items())
        if op in ("/model", "/models", "/refresh-models"):
            return self._model_command(op, value)
        if op == "/help":
            return self.commands()
        if op == "/examples":
            return EXAMPLES
        if op == "/skills":
            return _list(knowledge.load_skills().items())
        if op == "/skill":
            skill = knowledge.get_skill(value)
            if "错误" in skill:
                return skill["错误"]
            return "### " + skill["说明"] + "\n\n" + _list(enumerate(skill["步骤"], 1))
        if op == "/tools":
            return _list((n, t.description) for n, t in self._tools().items())
        if op == "/search":
            data = knowledge.search(value)
            if "错误" in data:
                return data["错误"]
            hits = [(item["来源"], item["内容"]) for item in data["结果"]]
            return data["检索方式"] + "\n\n" + (_list(hits) if hits else "没有匹配段落。")
        if op == "/history":
            return "\n\n".join(f"**你**　{q}\n\n**助手**　{a}" for q, a in self.turns) or "当前没有对话。"
        if op == "/memory":
            if value:
                return _list(self.memory.facts(value, limit=10))
            return ("**固定偏好**\n\n" + _list(self.memory.notes()) +
                    "\n\n**分类记忆**\n\n" + _list(self.memory.facts()))
        if op == "/recall":
            if not value:
                return "用 /recall 显卡 查找相关分类记忆，或用 /memory 查看全部记录。"
            return _list(self.memory.facts(value, limit=10))
        if op == "/remember":
            location = "本次进程" if self.temporary else "本机 SQLite"
            kind, _, entry = value.partition(" ")
            if kind in FACT_KINDS:
                subject, _, body = entry.partition("=")
                ident, revision, result = self.memory.set_fact(kind, subject, body)
                return (f"{result} · {kind} F{ident} · 第 {revision} 版 · {location}。"
                        "普通在线提问会携带相关记忆。用 /memory 查看或 /forget F编号 删除。")
            self.memory.remember(value)
            return f"偏好已记入{location}，仅在当前服务使用。可用 /memory 查看。"
        if op == "/forget":
            if value.lower().startswith("f"):
                if not self.memory.forget_fact(numbered(value[1:])):
                    return "当前连接未找到这条记忆。"
                return "已删除分类记忆。原有对话中的副本可用 /clear 清空。"
            if not self.memory.forget(numbered(value)):
                return "当前模式未找到该偏好。"
            return "已移除这条偏好。原有对话中若包含副本，可用 /clear 清空。"
        if op in ("/new", "/clear"):
            if value:
                raise ChatError("此命令无需额外参数。")
            if op == "/clear" and self.chat_id:
                self.memory.delete(self.chat_id)
            self._reset()
            return "当前对话已清空，单独保存的偏好仍保留。" if op == "/clear" else "已开启新对话。"
        if op in ("/sessions", "/resume", "/delete"):
            if not self.archive:
                return "问答归档已关闭。用 --save-history 启动后可管理归档。"
            if op == "/sessions":
                return _list(self.memory.sessions())
            number = numbered(value)
            if op == "/delete":
                self.memory.delete(number)
                if self.chat_id == number:
                    self._reset()
                return "已删除该归档。"
            turns = self.memory.resume(number)
            if not all(self.safe(q) and self.safe(a) for q, a in turns):
                raise ChatError("该归档包含异常内容，无法载入。")
            self._reset()
            self.turns, self.chat_id = turns, number
            return f"已恢复归档 {number} 最近 {len(turns)} 轮。用 /history 查看。"
        if op == "/trace":
            return _list(enumerate(self.events, 1))
        if op == "/evidence":
            if not self.last or not self.last["evidence"]:
                return "上一题没有可用的工具读数。"
            return "\n\n".join("**" + name + "**\n\n" + "\n".join(
                "    " + line for line in json.dumps(d, ensure_ascii=False, indent=2).splitlines())
                for (name, _), d in self.last["evidence"].items())
        return "未知命令，输入 /help 查看用法。"

    def ask(self, text, emit=lambda line: None):
        with self.lock:
            self.cancelled.clear()
            self._check_cancel()
            try:
                return self._ask(text.strip(), emit)
            except sqlite3.Error:
                raise ChatError("本地数据库不可用。若本轮已发出请求，请先核对用量。") from None

    def review_modules(self, question, tools, trace):
        self.meter.reload()
        self.meter.turn = Totals()
        settings = self.meter.settings
        decide = partial(self.meter.send, check_cancel=self._check_cancel)
        try:
            return run_turn(question, [], [], tools, decide, self.safe, trace, self._check_cancel,
                            rounds=min(settings["rounds"] or 5, 5), calls=min(settings["calls"] or 8, 8),
                            output=settings["output"],
                            system="你是只读的项目分析助手。仅根据本轮匿名技术证据推理，按需追踪模块。"
                                   "操作特征只是线索。区分已见事实和推测，不推断训练效果、硬件或用户身份。")
        finally:
            if hasattr(self.client, "clear_reasoning"):
                self.client.clear_reasoning()

    @staticmethod
    def _h10_plan(status):
        name = "inspect_h10"
        return {name: {"目标": h10.LABEL, "进度": status}}

    def _inspect_h10(self, selector, emit):
        self.last, self.events = None, []
        if selector == "skip":
            return "本题未读取 H10 实验数据，未发送在线请求。"
        if selector == "info":
            return "未读取实验记录，未联网。用 /project 加目录检查源码，或用 /h10 help 查看本地实验命令。"
        plan = self._h10_plan("待检查")
        name = next(iter(plan))
        self.events.append(f"执行 · {name}()")
        emit(self.events[0])
        self._check_cancel()
        result = h10.inspect(self.h10_root, selector)
        self._check_cancel()
        answer = h10.render(result)
        if not self.safe(answer) or not self.safe(json.dumps(result, ensure_ascii=False)):
            raise ChatError("本地结果包含敏感或异常内容，已拦截。")
        plan[name]["进度"] = "证据不足" if "错误" in result else "已取证"
        self.last = {"rounds": 1, "calls": 1, "online": False, "answer": answer,
                     "evidence": {(name, "{}"): result}, "checklist": plan}
        return answer

    def _route(self, text):
        request = project_commands.query(text)
        if request and (request.path or request.action == "skip" or text.lower().startswith("/project")):
            return request, None
        selector = h10.query(text)
        if selector in ("env", "framework"):
            action = "env" if selector == "env" else "scan"
            return project_commands.Request(action, self.h10_root or "", temporary=True), None
        if selector is not None:
            return None, selector
        return request, None

    def _ask(self, text, emit):
        if not self.safe(text) or not 1 <= len(text) <= 4000:
            raise ChatError("内容为空、超过 4000 字或疑似包含密钥、训练记录，已拦截。")
        request, selector = self._route(text)
        if request is not None:
            return project_commands.execute(self, request, emit)
        if selector is not None:
            return self._inspect_h10(selector, emit)
        local_check = text.partition(" ")[0] == "/check"
        if text.startswith("/") and not local_check:
            answer = self._local(text)
            if not self.safe(answer):
                raise ChatError("本地结果包含敏感或异常内容，已拦截。")
            return answer

        self.events, self.last = [], None

        def trace(line):
            self.events.append(line)
            emit(line)

        if local_check:
            text = text.partition(" ")[2].strip() or CHECK_PROMPT
        elif LOCAL_ONLY.search(text) or NO_UPLOAD.search(text):
            local_check = True
            text = LOCAL_ONLY.sub("", text).strip(" ，。,")
            if not text:
                return "本题未联网。用 /check 加问题进行本机检查。"
            trace("本地模式 · 本题不调用模型")
        intent, denied = planning.analyze(text), planning.excluded(text)
        try:
            tools = planning.restrict(intent, self._tools(text), denied)
            missing, stop = planning.missing_inputs(intent, tools, denied)
        except ValueError as error:
            tools, missing, stop = {}, str(error), True
        if stop:
            self.last = {"rounds": 0, "calls": 0, "evidence": {}, "online": False,
                         "checklist": planning.review(intent, {}, tools), "answer": missing}
            trace("未采集 · 缺少可用数据源，未调用模型或工具")
            return missing
        if _private(text, intent, denied) or not planning.PRIVATE_TOOLS.isdisjoint(tools):
            local_check = True
            trace("隐私保护 · 训练和迁移数据仅在本机分析，本轮不联网、不归档")
        online = self.client is not None and not local_check
        notes, history, options, decide = [], [], {}, None
        if online:
            tools = {name: tool for name, tool in tools.items() if name not in planning.PRIVATE_TOOLS}
            self.meter.reload()
            self.meter.turn = Totals()
            options = {key: self.meter.settings[key] for key in ("rounds", "calls", "output")}
            decide = partial(self.meter.send, check_cancel=self._check_cancel)
            history = _recent(self.turns)
            notes = [body for _, body in self.memory.notes() if not training_record(body)]
            facts = [(key, body) for key, body in self.memory.facts(text, limit=3) if not training_record(body)]
            if facts:
                trace("召回记忆 · " + "、".join(ident for ident, _ in facts))
                notes.extend(body for _, body in facts)
        try:
            if online and len(tools) > 1:
                tools = dict(tools)
                names = frozenset(tools)
                tools["propose_plan"] = Tool(
                    partial(planning.propose, names),
                    "复杂任务可在首批列出计划，steps 为 1 至 8 个工具名，以英文逗号分隔。只登记，不执行。",
                    {"steps": {"type": "string", "minLength": 1, "maxLength": 512}})
            result = run_turn(text, history, notes, tools, decide, self.safe, trace,
                              self._check_cancel, intent=intent, **options)
        finally:
            if online and hasattr(self.client, "clear_reasoning"):
                self.client.clear_reasoning()
        self._check_cancel()
        answer = planning.check_observations(intent, result) if online else result["answer"]
        if missing:
            answer += "\n\n" + missing
        result["answer"] = answer
        if not self.safe(answer):
            raise ChatError("回答包含异常内容，未保存。")
        result["online"] = online
        if local_check:
            self.last = result
            return answer
        if online:
            if not self._remember_model(success=True):
                trace("提示 · 连接记录未保存，回答仍可使用。")
            trace("用量 · " + self.usage_line())
        if self.archive:
            self.chat_id = self.memory.save(self.chat_id, text, answer)
        self.turns = (self.turns + [(text, answer)])[-6:]
        self.last = result
        return answer
