import json
import re

from .pc_tools import TOOLS as PC_TOOLS
from .operations import CHECK_TOOLS, LOGS, report as operations_report, targets


def _answer(text):
    return {"role": "assistant", "content": text}


def _references(results):
    hits = results.get("search_knowledge", {}).get("结果", [])
    if not hits:
        return ""
    return "\n\n**资料摘录**\n\n" + hits[0]["内容"]


def _list(items):
    return "\n".join("- " + item for item in items)


def _display_fields(data, indent="    "):
    for label, value in data.items():
        if isinstance(value, dict):
            yield indent + label
            yield from _display_fields(value, indent + "  ")
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    yield indent + "    ".join(_display_fields(item, ""))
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
        if torch == "未在当前环境找到":
            title += "\n\n当前解释器未找到 torch。先核对训练环境与助手环境是否一致。"
        else:
            title += "\n\n需要在目标环境验证 PyTorch 与 CUDA 是否可用。"
        title += " 此处没有运行训练。先用少量样本测峰值显存和吞吐量。"
    return "\n\n".join([title, *data]) + _references(results)


def respond(request):
    messages = request["messages"]
    start = max(i for i, m in enumerate(messages) if m["role"] == "user")
    question = messages[start]["content"].split("\n本次问题\n")[-1]
    q = question.lower()
    registered = {t["function"]["name"]: t["function"] for t in request["tools"]}
    ids, results = {}, {}
    for msg in messages[start + 1:]:
        if msg["role"] == "assistant":
            ids.update({c["id"]: c["function"]["name"] for c in msg["tool_calls"]})
        elif msg["role"] == "tool":
            results[ids[msg["tool_call_id"]]] = json.loads(msg["content"])

    def choose(*names, skill=None, query=None):
        pending = []
        if skill and "get_skill" in registered:
            if skill in registered["get_skill"]["parameters"]["properties"]["name"]["enum"]:
                pending.append(("get_skill", {"name": skill}))
        pending.extend((name, {}) for name in names)
        if query:
            pending.append(("search_knowledge", {"query": query[:512]}))
        calls = [{"id": f"local_{len(ids) + i}", "type": "function",
                  "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                 for i, (name, args) in enumerate(pending) if name not in results and name in registered]
        if calls and request["tool_choice"] == "auto":
            return {"role": "assistant", "content": None, "tool_calls": calls}
        return None

    if re.search("原理|什么是|区别|概念|是什么|包括|知识库", q) and not re.search(
            r"什么原因|什么故障|什么错误|什么问题|检查|查看|实测|排查|查询当前", q):
        if calls := choose(query=q):
            return calls
        return _answer(_references(results).strip() or "本地资料没有匹配段落。用 /search 加关键词重试。")

    if names := targets(q):
        if not all(name in registered for name in names):
            return _answer("所需工具未启用。用 /tools 和 /sources 核对当前工具和数据来源。")
        if names == list(CHECK_TOOLS):
            if calls := choose(*(name for name in names if name in LOGS)):
                return calls
        if calls := choose(*names):
            return calls
        return _answer(operations_report(results))

    if re.search(r"轮腿|强化学习|模仿学习|策略部署|训练日志|训练摘要|示教|\b(rl|il|ppo|mujoco)\b", q):
        if calls := choose("inspect_training_run", skill="locomotion"):
            return calls
        report = results["inspect_training_run"]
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
            and re.search("机器人|关节|电机|机械臂|末端|canable|ros ?2|故障|总线", q)
            and not re.search("yolo|深度学习", q)):
        if calls := choose("read_robot_status", skill="robot"):
            return calls
        snapshot = results["read_robot_status"]
        if "错误" in snapshot:
            return _answer("无法诊断。 " + snapshot["错误"] + " 未切换到模拟数据。")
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
        env = results["get_python_env"].get("当前环境包版本", {})
        query = "Python 环境与 CUDA" if env.get("torch") == "未在当前环境找到" else "GPU 显存不足与 OOM"
        if calls := choose("get_cpu_info", "get_memory_info", "get_disk_info", query=query):
            return calls
        return _answer(_pc_summary(results, True))

    topics = {"get_cpu_info": "cpu|处理器", "get_gpu_info": "显卡|gpu|显存",
              "get_memory_info": "内存|ram", "get_disk_info": "磁盘|硬盘|[a-z] ?盘|剩余空间",
              "get_python_env": "环境|python|torch"}
    selected = [name for name, pattern in topics.items() if re.search(pattern, q)]
    if not selected and re.search("电脑|本机|硬件", q):
        selected = list(PC_TOOLS)
    if selected:
        if calls := choose(*selected):
            return calls
        return _answer(_pc_summary(results, False))
    return _answer("当前是离线规则演示。可以试试“运维体检”“检查 YOLO 环境”“检查训练摘要”，"
                   "或用 /search 检索知识库。自由对话需要开启 --live。")
