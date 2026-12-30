from dataclasses import dataclass, field
import json
import re
from typing import Callable

from .transport import ChatError


@dataclass(frozen=True)
class Adapter:
    key: str
    title: str
    label: str
    help_line: str
    cli_help: str
    query: Callable
    inspect: Callable
    render: Callable
    local_root: Callable
    notices: dict = field(default_factory=dict)

    @property
    def root_attr(self):
        return self.key + "_root"

    @property
    def tool(self):
        return "inspect_" + self.key

    def plan(self):
        return {self.tool: {"目标": self.label, "进度": "待检查"}}

    def source(self, session):
        state = f"已指定目录，/{self.key} 仅本地读取" if getattr(session, self.root_attr) else "未配置"
        return f"{self.title}　{state}"


def register(session, adapters, roots):
    registry = tuple(adapters)
    keys = set()
    for adapter in registry:
        if (not re.fullmatch("[a-z][a-z0-9_]{0,31}", adapter.key) or adapter.key in keys
                or adapter.key in {"project", "check", "help", "plan", "sources", "model", "settings"}):
            raise ValueError("本地适配器名称冲突或无效。")
        keys.add(adapter.key)
        setattr(session, adapter.root_attr, roots.pop(adapter.root_attr, None))
    if roots:
        raise TypeError("未知的本地适配器参数。")
    return registry


@dataclass(frozen=True)
class Selection:
    adapter: Adapter
    selector: str

    def execute(self, session, emit):
        session.last, session.events = None, []
        adapter = self.adapter
        if self.selector in adapter.notices:
            return adapter.notices[self.selector]
        plan = adapter.plan()
        name = adapter.tool
        session.events.append(f"执行 · {name}()")
        emit(session.events[0])
        session._check_cancel()
        result = adapter.inspect(getattr(session, adapter.root_attr), self.selector)
        session._check_cancel()
        answer = adapter.render(result)
        if not session.safe(answer) or not session.safe(json.dumps(result, ensure_ascii=False)):
            raise ChatError("本地结果包含敏感或异常内容，已拦截。")
        plan[name]["进度"] = "证据不足" if "错误" in result else "已取证"
        session.last = {"rounds": 1, "calls": 1, "online": False, "answer": answer,
                        "evidence": {(name, "{}"): result}, "checklist": plan}
        return answer
