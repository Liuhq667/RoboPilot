from dataclasses import dataclass
import json
import sys
from typing import Callable

from .transport import ChatError
from .pc_tools import TOOLS as PC_TOOLS
from . import knowledge, ros_read
from .operations import Sources
from .privacy import unique_keys
from .robot import SOURCES
from .training import inspect_training_run
from .metrics import inspect_metrics
from .sim2real import inspect_sim2real


@dataclass
class Tool:
    run: Callable
    description: str
    parameters: dict
    parallel: bool = False
    accepts: Callable | None = None

    def schema(self, name):
        return {"type": "function", "function": {
            "name": name, "description": self.description,
            "parameters": {"type": "object", "properties": self.parameters,
                           "required": list(self.parameters), "additionalProperties": False},
        }}


def _sim2real(path):
    data = inspect_sim2real(path)
    if data["来源"] == "Sim2Real 合成样例":
        return {"来源": "本地文件", "错误": "检测不到真实对照数据。文件标记 synthetic=true，已拒绝合成数据。"}
    return data


def registry(robot, training=None, *, sources=None, metrics=None, sim2real=None):
    tools = {name: Tool(fn, help_text, {}) for name, (fn, help_text) in PC_TOOLS.items()}
    sources = sources or Sources()
    for name, fn, desc in sources.functions():
        tools[name] = Tool(fn, desc, {}, parallel=name not in ("get_can_status", "get_cpu_temperature")
                           and sources.telemetry == "file" and sources.logs == "file")
    source = getattr(robot, "source", "off")
    if (source == "file" or source == "ros2" and ros_read.available()
            or source == "socketcan" and sys.platform == "linux"):
        tools["read_robot_status"] = Tool(robot.read, f"查看关节和末端状态 · {SOURCES[source]}", {})
        tools["diagnose_robot"] = Tool(robot.diagnose, f"按本轮关节快照诊断故障 · {SOURCES[source]}", {})
    if training:
        tools["inspect_training_run"] = Tool(
            lambda: inspect_training_run(training), "检查强化学习、模仿学习与策略部署摘要", {}, True)
    if metrics:
        tools["inspect_metrics"] = Tool(
            lambda kind: inspect_metrics(metrics, kind=kind), "仅本地分析指定 CSV 的 YOLO 或强化学习曲线。",
            {"kind": {"type": "string", "enum": ["auto", "ppo", "yolo"]}}, True)
    if sim2real:
        tools["inspect_sim2real"] = Tool(lambda: _sim2real(sim2real), "检查 Sim2Real 观测、动作、延迟与表现差异", {}, True)
    tools["search_knowledge"] = Tool(
        knowledge.search, "在本地知识库按简短主题检索参考资料，返回章节和来源",
        {"query": {"type": "string", "minLength": 1, "maxLength": 512}},
    )
    skills = knowledge.load_skills()
    if skills:
        tools["get_skill"] = Tool(
            knowledge.get_skill, "查询匹配任务的步骤。可用技能为 " +
            "、".join(f"{name}（{desc}）" for name, desc in skills.items()),
            {"name": {"type": "string", "enum": list(skills)}},
        )
    return tools


def validate(calls, tools, remaining, safe):
    checked, ids = [], set()
    try:
        if not isinstance(calls, list) or not calls or (remaining is not None and len(calls) > remaining):
            raise ValueError
        for call in calls:
            cid, fn = call["id"], call["function"]
            name, raw = fn["name"], fn["arguments"]
            if (call["type"] != "function" or not isinstance(cid, str) or not cid.strip()
                    or not cid.isprintable() or len(cid) > 128 or cid in ids
                    or name not in tools or not isinstance(raw, str) or len(raw) > 4096):
                raise ValueError
            args = json.loads(raw, object_pairs_hook=unique_keys)
            params = tools[name].parameters
            if not isinstance(args, dict) or args.keys() != params.keys():
                raise ValueError
            for key, spec in params.items():
                value = args[key]
                if (not safe(value) or not value.strip() or len(value) > spec.get("maxLength", 512)
                        or ("enum" in spec and value not in spec["enum"])):
                    raise ValueError
            if tools[name].accepts and not tools[name].accepts(**args):
                raise ValueError
            ids.add(cid)
            checked.append((cid, name, args))
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ChatError("工具未获授权、参数无效或超出预算。整批均未执行。") from None
    return checked


def run(tool, args, safe):
    try:
        data = tool.run(**args)
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False)
        if isinstance(data, dict) and len(raw) <= 6000 and safe(raw):
            return data
    except Exception:
        pass
    return {"错误": "检测失败或结果被过滤，数据未知。"}
