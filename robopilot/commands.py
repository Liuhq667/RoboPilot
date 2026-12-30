import json

from . import autonomy, knowledge, planning, project_commands
from .memory import FACT_KINDS
from .profiles import model_status
from .request_policy import route
from .robot import SOURCES
from .tools import run
from .transport import ChatError


HELP = """### 排查问题

直接描述遇到的故障，或发送 `/check 系统日志` 做本地检查。用 `/sources` 核对数据来源。

- 提问示例 `/examples`　体检 `/check`　日志 `/check 错误日志`
- 预览计划 `/plan 机器人失去平衡`　查看上次计划 `/plan`
- 查看“执行记录”或输入 `/trace`，用 `/evidence` 核对读数
- 训练与迁移（仅本机，不归档）　`/check PPO 训练曲线`　`/check Sim2Real 检查`
- 项目源码　`/project 目录` 选择并分析，`/project` 重查，`/project env` 核对运行环境
- 复核预览　`/project preview` 在本机查看可发送的项目特征，追加页码翻页
- 在线复核　`/project ai` 仅发送匿名模块关系和技术标签，可能计费
{adapters}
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


def commands(session):
    scope = "仅本次进程" if session.temporary else "本地 SQLite"
    archive = "开启" if session.archive else "关闭"
    help_text = HELP.format(adapters="\n".join(a.help_line for a in session.adapters))
    if autonomy.enabled(session.client):
        help_text = ("### 自主规划 · " + autonomy.MODEL + "\n\n普通提问由模型选择只读工具或追问。"
                     + autonomy.LIMIT_NOTE + "/plan 加问题仅预览本地规则。\n\n" + help_text)
    return help_text + f"\n\n当前偏好存储 · {scope}。问答归档 · {archive}。"


def _settings_command(session, op, value):
    session.meter.reload()
    limits = ("\n\n" + autonomy.LIMIT_NOTE) if autonomy.enabled(session.client) else ""
    if op == "/settings":
        return (session.meter.summary() + limits + "\n\n/limits 模型请求次数 工具次数 [每次输出上限]，前两项 0 表示不另设限制。"
                "\n\n/thinking on 或 off　/usage　/budget 金额　/price 输入单价 输出单价　/price auto")
    if op == "/usage":
        note = "临时模式，仅统计本次连接，不读取之前的预算和用量。\n\n" if session.temporary and session.client else ""
        return note + session.meter.report()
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
    return session.configure(**changes) + "\n\n" + session.meter.summary() + limits


def _model_command(session, op, value):
    if not session.client:
        if op == "/models" and session.store and session.store.profiles():
            return "\n".join(f"- {item['name']} · {item['model']}" for item in session.store.profiles())
        return "尚未选择在线模型。点对话框下方的“选择模型”或“添加 API”。"
    client = session.client
    if op == "/models":
        items, _ = session.model_choices()
        lines = []
        for item in items:
            rows = ["- " + ("★ " if m in item.get("favorites", []) else "") +
                    f"{m}　{model_status(item, m)}" for m in item["models"]]
            lines.append(f"**{item['provider']} · {item['name']}**\n\n" + "\n".join(rows))
        return "\n\n".join(lines) + "\n\n点击输入框下方的模型名切换。实际可用性取决于账号权限和模型的工具调用能力。"
    if op == "/refresh-models":
        if not session.store:
            raise ChatError("当前没有可刷新的 API 目录。")
        count = session.store.refresh(client)
        return f"已从 {client.label} 获取 {count} 个模型。点击当前模型名查看，或输入 /models。"
    note = ""
    if value:
        client.select_model(value)
        session.agent_history.clear()
        session.model = client.model
        session.meter.reload()
        saved = session._remember_model() and client.profile_id and getattr(client, "persist_choice", True)
        note = ("已记住本连接的选择。" if saved else "本次切换生效。") + "保留当前对话，费用可能变化。\n\n"
    if autonomy.enabled(client):
        note += "自主规划已启用 · 模型选择只读工具，/plan 查看执行结果。\n\n"
    reported = client.reported_model or "未确认（尚未收到有效的模型字段）"
    saved = "已保存到本机" if getattr(client, "profile_id", None) else "未保存为连接"
    connection = getattr(client, "connection_name", "") or client.label
    return (note + f"- 服务商　{client.label}\n- 连接　{connection} · {saved}\n- 服务地址　{client.endpoint}\n"
            f"- 请求模型　{client.model}\n- 最近一次接口返回　{reported}\n\n"
            "点击输入框下方的模型名或输入 /models 查看全部型号。")


def execute(session, text):
    op, _, value = text.partition(" ")
    value = value.strip()
    if op == "/learn":
        try:
            from .lessons import read
        except ModuleNotFoundError:
            return "本机未安装该扩展。"
        session.lesson, answer = read(value, session.lesson)
        return answer
    if op in ("/settings", "/limits", "/usage", "/budget", "/price", "/thinking"):
        return _settings_command(session, op, value)
    if op == "/sample":
        return "已移除样例切换。使用 /sources 核对当前数据来源。"
    if op == "/sources":
        fallback = "未配置"
        return "\n".join("- " + s for s in [*session.sources.describe(),
                         "关节诊断　" + SOURCES[session.source],
                         "训练分析　" + ("仅本地摘要" if session.training else fallback),
                         "训练曲线　" + ("仅本地 CSV" if session.metrics else fallback),
                         "项目源码　" + ("已选目录，/project 重新扫描" if session.project_root
                                     else "未配置，/project 加本机目录"),
                         *(a.source(session) for a in session.adapters),
                         "Sim2Real　" + ("仅本地对照文件" if session.sim2real else fallback),
                         f"MCP　已启用 {len(session.mcp_tools)} 个工具"])
    if op == "/plan":
        if value:
            if autonomy.enabled(session.client) and not value.startswith("/"):
                return ("这是本地规则预览入口。在线自主规划会根据上下文和新证据选择工具。"
                        "直接发送问题开始，输入 /plan 查看实际计划。用 /plan /check 加问题预览本地检查。")
            request, selector = route(session, value)
            if request:
                return planning.describe(project_commands.plan(request), preview=True)
            if selector is not None:
                return planning.describe(selector.adapter.plan(), preview=True)
            try:
                intent = planning.analyze(value)
                tools = planning.restrict(intent, session._tools(value), planning.excluded(value))
            except ValueError as error:
                return str(error)
            return planning.describe(planning.review(intent, {}, tools), preview=True)
        if not session.last:
            return "尚未执行任务。用 /plan 加问题预览，无需联网。"
        goal = session.last.get("goal")
        return (f"模型目标 · {goal}\n\n" if goal else "") + planning.describe(session.last["checklist"])
    if op == "/mcp":
        if not value:
            if not session.mcp_tools:
                return "MCP 默认关闭。审阅本机服务后，启动时用 --mcp 指定配置文件。"
            return _list((name, tool.description) for name, tool in session.mcp_tools.items())
        if value not in session.mcp_tools:
            raise ChatError("该 MCP 工具未启用。输入 /mcp 核对已授权名称。")
        result = run(session.mcp_tools[value], {}, session.safe)
        return _list(result.items())
    if op in ("/model", "/models", "/refresh-models"):
        return _model_command(session, op, value)
    if op == "/help":
        return session.commands()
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
        if autonomy.enabled(session.client):
            agent = autonomy.Controller(*autonomy.permitted(session, ""))
            return ("**自主规划 · 只读工具**\n\n" + _list((n, t.description) for n, t in agent.tools.items())
                    + "\n\n本地命令可用 /help 查看。")
        return _list((n, t.description) for n, t in session._tools().items())
    if op == "/search":
        data = knowledge.search(value)
        if "错误" in data:
            return data["错误"]
        hits = [(item["来源"], item["内容"]) for item in data["结果"]]
        return data["检索方式"] + "\n\n" + (_list(hits) if hits else "没有匹配段落。")
    if op == "/history":
        return "\n\n".join(f"**你**　{q}\n\n**助手**　{a}" for q, a in session.turns) or "当前没有对话。"
    if op == "/memory":
        if value:
            return _list(session.memory.facts(value, limit=10))
        return ("**固定偏好**\n\n" + _list(session.memory.notes()) +
                "\n\n**分类记忆**\n\n" + _list(session.memory.facts()))
    if op == "/recall":
        if not value:
            return "用 /recall 显卡 查找相关分类记忆，或用 /memory 查看全部记录。"
        return _list(session.memory.facts(value, limit=10))
    if op == "/remember":
        location = "本次进程" if session.temporary else "本机 SQLite"
        kind, _, entry = value.partition(" ")
        if kind in FACT_KINDS:
            subject, _, body = entry.partition("=")
            ident, revision, result = session.memory.set_fact(kind, subject, body)
            return (f"{result} · {kind} F{ident} · 第 {revision} 版 · {location}。"
                    "普通在线提问会携带相关记忆。用 /memory 查看或 /forget F编号 删除。")
        session.memory.remember(value)
        return f"偏好已记入{location}，仅在当前服务使用。可用 /memory 查看。"
    if op == "/forget":
        if value.lower().startswith("f"):
            if not session.memory.forget_fact(numbered(value[1:])):
                return "当前连接未找到这条记忆。"
            return "已删除分类记忆。原有对话中的副本可用 /clear 清空。"
        if not session.memory.forget(numbered(value)):
            return "当前模式未找到该偏好。"
        return "已移除这条偏好。原有对话中若包含副本，可用 /clear 清空。"
    if op in ("/new", "/clear"):
        if value:
            raise ChatError("此命令无需额外参数。")
        if op == "/clear" and session.chat_id:
            session.memory.delete(session.chat_id)
        session._reset()
        return "当前对话已清空，单独保存的偏好仍保留。" if op == "/clear" else "已开启新对话。"
    if op in ("/sessions", "/resume", "/delete"):
        if not session.archive:
            return "问答归档已关闭。用 --save-history 启动后可管理归档。"
        if op == "/sessions":
            return _list(session.memory.sessions())
        number = numbered(value)
        if op == "/delete":
            session.memory.delete(number)
            if session.chat_id == number:
                session._reset()
            return "已删除该归档。"
        turns = session.memory.resume(number)
        if not all(session.safe(q) and session.safe(a) for q, a in turns):
            raise ChatError("该归档包含异常内容，无法载入。")
        session._reset()
        session.turns, session.chat_id = turns, number
        return f"已恢复归档 {number} 最近 {len(turns)} 轮。用 /history 查看。"
    if op == "/trace":
        return _list(enumerate(session.events, 1))
    if op == "/evidence":
        if not session.last or not session.last["evidence"]:
            return "上一题没有可用的工具读数。"
        return "\n\n".join("**" + name + "**\n\n" + "\n".join(
            "    " + line for line in json.dumps(d, ensure_ascii=False, indent=2).splitlines())
            for (name, _), d in session.last["evidence"].items())
    return "未知命令，输入 /help 查看用法。"
