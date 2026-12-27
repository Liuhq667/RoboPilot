import json
import re

from .pc_tools import TOOLS as PC_TOOLS
from .planning import analysis_tasks, balance_steps, balance_task, evidence_gap, is_concept, scope, training_task
from .operations import CHECK_TOOLS, LOGS, pc_targets, report as operations_report, targets


def _answer(text):
    return {"role": "assistant", "content": text}


def _references(results):
    hits = results.get("search_knowledge", {}).get("结果", [])
    if not hits:
        return ""
    return "\n\n**资料摘录**\n\n" + hits[0]["内容"]


def _list(items):
    return "\n".join("- " + item for item in items)


def _analysis_report(data):
    if "错误" in data:
        return "### " + data.get("来源", "数据未知") + "\n\n" + data["错误"]
    heading = data["来源"] + " · " + data.get("状态", data.get("类型", "训练与部署"))
    if "记录数" in data:
        heading += f" · {data['记录数']} 条 · {data['横轴']}"
    summary = "可比较证据不足。" if evidence_gap(data) or not data["指标"] else "已检项未触发规则。"
    return (f"### {heading}\n\n" + _list(data["指标"]) + "\n\n**待复核**\n\n" +
            _list(data["待复核"] or [summary]) + "\n\n未提供 · " +
            ("、".join(data["未提供"]) or "无") + "\n\n" + data["限制"])


def _balance_report(data):
    gaps = [name for name, item in data.items() if evidence_gap(item)]
    checks = balance_steps(data)
    leads = []
    if "get_serial_status" in checks:
        leads.append("优先对齐轮速反馈与串口事件的时间，核对通信中断是否在姿态变化之前。")
    if "get_topic_frequency" in checks:
        leads.append("核对姿态时间戳、采样间隔和话题配置。话题到达频率不等于控制频率。")
    if "get_service_status" in checks:
        leads.append("对照服务退出记录，区分控制进程中断与传感器异常。")
    if gaps:
        leads.append("证据不足 · " + "、".join(gaps) + "。先补齐同一设备、同一时间窗的观测。")
    if not leads:
        leads.append("已有读数没有触发补查，仍需核对失衡时刻的同步记录。")
    return ("### 失衡排查 · " + ("证据不足" if gaps else "排查建议") + "\n\n" + _list(leads) +
            "\n\n仅凭当前快照无法判定根因。不能把不同数据源的事件视为同一次故障。\n\n" +
            operations_report(data))


def _display_fields(data, indent="    "):
    primary = ("型号", "显示适配器", "系统可见总内存 (GiB)", "当前可用内存 (GiB)",
               "已使用内存 (GiB)", "内存使用率 (%)", "根文件系统", "剩余空间 (GiB)",
               "总容量 (GiB)", "Python 版本", "使用 venv")
    order = [key for key in primary if key in data] + [key for key in data if key not in primary]
    for label in order:
        value = data[label]
        if isinstance(value, dict):
            yield indent + label
            yield from _display_fields(value, indent + "  ")
        elif isinstance(value, list):
            for index, item in enumerate(value, 1):
                if isinstance(item, dict):
                    yield f"{indent}{label} {index}"
                    yield from _display_fields(item, indent + "  ")
                else:
                    yield f"{indent}{label}  {item}"
        else:
            if value is None:
                value = "未知"
            elif isinstance(value, bool):
                value = "是" if value else "否"
            yield f"{indent}{label}  {value}"


def _pc_summary(results, yolo):
    data = [f"**{name}**\n\n" + _list(list(_display_fields(value, "")))
            for name, value in results.items() if name in PC_TOOLS]
    title = "### 本机检测"
    if yolo:
        title = "### YOLO 训练准备检查"
        torch = results.get("get_python_env", {}).get("当前环境包版本", {}).get("torch")
        cuda = results.get("get_gpu_info", {}).get("PyTorch CUDA 可用")
        if torch == "未在当前环境找到":
            title += "\n\n当前解释器未找到 torch。此环境尚未具备基于 PyTorch 的 YOLO 训练条件。请核对训练环境与助手环境是否一致。"
        elif cuda is False:
            title += "\n\n此环境的 PyTorch 无法使用 CUDA。"
        elif cuda is True:
            title += "\n\nPyTorch 可见 CUDA 设备，能否容纳目标模型还取决于分辨率和批大小。"
        else:
            title += "\n\n需要在目标环境验证 PyTorch 与 CUDA 是否可用。"
        title += " 此处没有运行训练。先用少量样本测峰值显存和吞吐量。"
    return "\n\n".join([title, *data]) + _references(results)


def respond(request):
    messages = request["messages"]
    start = max(i for i, m in enumerate(messages) if m["role"] == "user")
    question = messages[start]["content"].split("\n本次问题\n")[-1]
    q, restricted = scope(question)
    registered = {t["function"]["name"]: t["function"] for t in request["tools"]}
    if restricted and not registered:
        return _answer("没有匹配到允许读取的项目。请明确指定检查对象，未执行采集。")
    ids, results = {}, {}
    for msg in messages[start + 1:]:
        if msg["role"] == "assistant":
            ids.update({c["id"]: c["function"]["name"] for c in msg["tool_calls"]})
        elif msg["role"] == "tool":
            results[ids[msg["tool_call_id"]]] = json.loads(msg["content"])

    def choose(*names, skill=None, query=None, arguments=None):
        pending = []
        if skill and "get_skill" in registered:
            if skill in registered["get_skill"]["parameters"]["properties"]["name"]["enum"]:
                pending.append(("get_skill", {"name": skill}))
        pending.extend((name, (arguments or {}).get(name, {})) for name in names)
        if query:
            pending.append(("search_knowledge", {"query": query[:512]}))
        calls = [{"id": f"local_{len(ids) + i}", "type": "function",
                  "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                 for i, (name, args) in enumerate(pending) if name not in results and name in registered]
        if calls and request["tool_choice"] == "auto":
            return {"role": "assistant", "content": None, "tool_calls": calls}
        return None

    if is_concept(q):
        if calls := choose(query=q):
            return calls
        return _answer(_references(results).strip() or "本地资料没有匹配段落。用 /search 加关键词重试。")

    if tasks := analysis_tasks(q):
        if "inspect_metrics" in tasks and "ppo" in q and "yolo" in q:
            return _answer("一次只分析一类训练曲线。请分别指定 YOLO 或 PPO，并核对 --metrics 文件。")
        kind = "yolo" if "yolo" in q or "results.csv" in q else "ppo" if "ppo" in q else "auto"
        if calls := choose(*tasks, arguments={"inspect_metrics": {"kind": kind}}):
            return calls
        intro = "不同文件分别分析。请先核对策略版本、任务与评估条件，再比较指标。\n\n" if len(tasks) > 1 else ""
        return _answer(intro + "\n\n".join(_analysis_report(results.get(name, {"错误": "未取得该项数据。"}))
                                            for name in tasks if name in registered))

    if balance_task(q):
        if calls := choose(*balance_steps(results)):
            return calls
        return _answer(_balance_report(results))

    if names := targets(q):
        if not any(name in registered for name in names):
            return _answer("所需工具未启用。用 /tools 和 /sources 核对当前工具和数据来源。")
        if names == list(CHECK_TOOLS):
            if calls := choose(*(name for name in names if name in LOGS)):
                return calls
        if calls := choose(*names):
            return calls
        return _answer(operations_report(results))

    if training_task(q):
        if calls := choose("inspect_training_run", skill="locomotion"):
            return calls
        report = results.get("inspect_training_run", {"错误": "未取得训练摘要。"})
        if "错误" in report:
            return _answer(report["错误"])
        if report["待复核"]:
            if calls := choose(query="双足轮腿 强化学习 模仿学习 策略部署"):
                return calls
        missing = "、".join(report["未提供"]) or "无"
        return _answer("### 训练与部署 · " + report["来源"] + "\n\n" + _list(report["指标"])
                       + "\n\n**待复核**\n\n" + _list(report["待复核"] or ["已检项未触发规则。"])
                       + "\n\n缺少的模块 · " + missing + "。 " + report["限制"] + _references(results))

    if ("read_robot_status" in registered and "diagnose_robot" in registered
            and re.search("机器人|关节|电机|机械臂|末端|canable|ros ?2|总线", q)
            and not re.search("yolo|深度学习", q)):
        if calls := choose("read_robot_status", skill="robot"):
            return calls
        snapshot = results["read_robot_status"]
        if "错误" in snapshot:
            return _answer("无法诊断。 " + snapshot["错误"])
        if calls := choose("diagnose_robot"):
            return calls
        summary = results["diagnose_robot"]
        if "错误" in summary:
            return _answer(summary["错误"])
        if summary["状态"] == "发现异常":
            if calls := choose(query=" ".join(summary["发现"])):
                return calls
        advice = "\n\n**建议**\n\n" + _list(summary["建议"]) if summary["建议"] else ""
        return _answer(f"### {summary['来源']} · {summary['状态']}\n\n" + _list(summary["发现"])
                       + advice + _references(results))

    yolo = "yolo" in q or "深度学习" in q
    if yolo:
        if calls := choose("get_gpu_info", "get_python_env", skill="yolo"):
            return calls
        env = results.get("get_python_env", {}).get("当前环境包版本", {})
        query = "Python 环境与 CUDA" if env.get("torch") == "未在当前环境找到" else "GPU 显存不足与 OOM"
        if calls := choose("get_cpu_info", "get_memory_info", "get_disk_info", query=query):
            return calls
        return _answer(_pc_summary(results, True))

    selected = pc_targets(q)
    if selected:
        if calls := choose(*selected):
            return calls
        return _answer(_pc_summary(results, False))
    return _answer("当前使用本地诊断。可以试试“运维体检”“检查 YOLO 环境”“检查训练摘要”，"
                   "或用 /search 检索知识库。自由对话需要开启 --live。")
