from functools import partial

from . import autonomy, planning, project_commands
from .graph import run_turn
from .meter import Totals
from .operations import CHECK_PROMPT
from .privacy import training_record
from .request_policy import LOCAL_ONLY, NO_UPLOAD, _private, protected_input
from .tools import Tool
from .transport import ChatError


def _decide(session, request):
    if not autonomy.enabled(session.client) or session.meter.client is not session.client:
        raise ChatError("模型连接已变更，请重新提问。")
    request["expected_model"] = autonomy.MODEL
    return session.meter.send(request, check_cancel=session._check_cancel)


def autonomous(session, text, emit):
    session.events, session.last = [], None
    session.meter.reload()
    session.meter.turn = Totals()
    settings = session.meter.settings

    def trace(line):
        session.events.append(line)
        emit(line)

    def decide(request):
        request["text_format"] = autonomy.FORMAT
        return _decide(session, request)

    try:
        controller = autonomy.Controller(*autonomy.permitted(session, text))
    except ValueError as error:
        raise ChatError(str(error)) from None
    notes = [body for _, body in session.memory.notes() + session.memory.facts(text, limit=3)
             if session.safe(body) and not protected_input(body, session.adapters)]
    trace("自主规划 · " + autonomy.MODEL + " · 仅限授权只读工具")
    try:
        result = run_turn(text, autonomy.history(session.agent_history), notes, controller.tools, decide,
                          session.safe, trace, session._check_cancel, controller=controller, system=autonomy.SYSTEM,
                          rounds=min(settings["rounds"] or autonomy.MAX_ROUNDS, autonomy.MAX_ROUNDS),
                          calls=min(settings["calls"] or autonomy.MAX_CALLS, autonomy.MAX_CALLS),
                          output=settings["output"])
    except ChatError:
        if controller.readings:
            session.last = dict(online=True, rounds=session.meter.turn.count, calls=len(controller.ids),
                                evidence=controller.readings, checklist=controller.checklist(controller.readings),
                                goal=controller.plan.get("目标"), answer="")
            session.events.append("已停止 · 之前取得的读数可用 /evidence 查看")
        raise
    finally:
        session.client.clear_reasoning()
    session._check_cancel()
    result["online"] = True
    result["goal"] = controller.plan.get("目标")
    answer = result["answer"]
    if controller.local:
        previous = session.events
        action = "env" if controller.local == "environment" else "scan"
        report = project_commands.execute(session, project_commands.Request(action), emit)
        session.events = previous + session.events
        result["checklist"].update(session.last["checklist"])
        result["evidence"].update(session.last["evidence"])
        answer = "\n\n".join(filter(None, (answer, report)))
        result["answer"] = answer
        session.agent_history.clear()
        trace(f"完成 · {result['rounds']} 轮决策 · {len(result['evidence'])} 项独立调用")
    if not session.safe(answer):
        raise ChatError("回答包含异常内容，未保存。")
    session._check_cancel()
    if not session._remember_model(success=True):
        trace("提示 · 连接记录未保存，回答仍可使用。")
    session.last = result
    trace("用量 · " + session.usage_line())
    if not controller.local:
        if session.archive:
            session.chat_id = session.memory.save(session.chat_id, text, answer)
        session.turns = (session.turns + [(text, answer)])[-6:]
        if controller.summary and not protected_input(controller.summary, session.adapters):
            session.agent_history = (session.agent_history + [(text, controller.summary)])[-6:]
    return answer


def review_modules(session, question, tools, trace):
    session.meter.reload()
    session.meter.turn = Totals()
    settings = session.meter.settings
    decide = (partial(_decide, session) if autonomy.enabled(session.client)
              else partial(session.meter.send, check_cancel=session._check_cancel))
    try:
        return run_turn(question, [], [], tools, decide, session.safe, trace, session._check_cancel,
                        rounds=min(settings["rounds"] or 5, 5), calls=min(settings["calls"] or 8, 8),
                        output=settings["output"],
                        system="你是只读的项目分析助手。仅根据本轮匿名技术证据推理，按需追踪模块。"
                               "操作特征只是线索。区分已见事实和推测，不推断训练效果、硬件或用户身份。")
    finally:
        if hasattr(session.client, "clear_reasoning"):
            session.client.clear_reasoning()


def diagnose(session, text, local_check, emit, recent, *, protected=False):
    session.events, session.last = [], None

    def trace(line):
        session.events.append(line)
        emit(line)

    if local_check:
        text = text.partition(" ")[2].strip() or CHECK_PROMPT
    elif protected or LOCAL_ONLY.search(text) or NO_UPLOAD.search(text):
        local_check = True
        text = LOCAL_ONLY.sub("", text).strip(" ，。,")
        if not text:
            return "本题未联网。用 /check 加问题进行本机检查。"
        trace("本地模式 · 本题不调用模型")
    intent, denied = planning.analyze(text), planning.excluded(text)
    try:
        tools = planning.restrict(intent, session._tools(text), denied)
        missing, stop = planning.missing_inputs(intent, tools, denied)
    except ValueError as error:
        tools, missing, stop = {}, str(error), True
    if stop:
        session.last = {"rounds": 0, "calls": 0, "evidence": {}, "online": False,
                        "checklist": planning.review(intent, {}, tools), "answer": missing}
        trace("未采集 · 缺少可用数据源，未调用模型或工具")
        return missing
    if intent.kind == "rl_capacity":
        local_check = True
        trace("本机评估 · 按允许范围读取主机资源，不访问训练记录、不联网、不归档")
    elif _private(text, intent, denied) or not planning.PRIVATE_TOOLS.isdisjoint(tools):
        local_check = True
        trace("隐私保护 · 训练和迁移数据仅在本机分析，本轮不联网、不归档")
    online = session.client is not None and not local_check
    notes, history, options, decide = [], [], {}, None
    if online:
        tools = {name: tool for name, tool in tools.items() if name not in planning.PRIVATE_TOOLS}
        session.meter.reload()
        session.meter.turn = Totals()
        options = {key: session.meter.settings[key] for key in ("rounds", "calls", "output")}
        decide = partial(session.meter.send, check_cancel=session._check_cancel)
        history = recent(session.turns, session.adapters)
        notes = [body for _, body in session.memory.notes() if not training_record(body)]
        facts = [(key, body) for key, body in session.memory.facts(text, limit=3) if not training_record(body)]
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
        result = run_turn(text, history, notes, tools, decide, session.safe, trace,
                          session._check_cancel, intent=intent, **options)
    finally:
        if online and hasattr(session.client, "clear_reasoning"):
            session.client.clear_reasoning()
    session._check_cancel()
    answer = planning.check_observations(intent, result) if online else result["answer"]
    if missing:
        answer += "\n\n" + missing
    result["answer"] = answer
    if not session.safe(answer):
        raise ChatError("回答包含异常内容，未保存。")
    result["online"] = online
    if local_check:
        result["local_assessment"] = intent.kind == "rl_capacity"
        session.last = result
        return answer
    if online:
        if not session._remember_model(success=True):
            trace("提示 · 连接记录未保存，回答仍可使用。")
        trace("用量 · " + session.usage_line())
    if session.archive:
        session.chat_id = session.memory.save(session.chat_id, text, answer)
    session.turns = (session.turns + [(text, answer)])[-6:]
    session.last = result
    return answer
