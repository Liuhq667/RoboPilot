from dataclasses import dataclass
import json
import re

from . import h10, planning
from .transport import ChatError


@dataclass(frozen=True)
class Request:
    action: str
    path: str = ""
    legacy: bool = False


RL = re.compile(r"强化学习|(?<![a-z0-9])(?:rl|mujoco|ars|rllib|sb3|gymnasium)(?![a-z0-9])", re.I)
SUBJECT = re.compile(r"项目|工程|代码库|仓库|源码|训练代码|我的代码|这个代码|目录|\b(?:repo(?:sitory)?|project)\b", re.I)
DENY = re.compile(r"(?:不(?:要|需要|用)?|禁止|别|无需)(?:再|去|帮我)?(?:读|检查|分析|查|扫描|访问|看|探索|探查|识别)")
CONCEPT = re.compile(r"什么是|原理|概念|怎么搭建|如何搭建|如何安装|环境设计|如何选择|有哪些框架|框架有哪些")
LOCAL_PATH = re.compile(r"""(?:["'“]((?:~/|/|[A-Za-z]:[\\/])[^"'”\n]+)["'”]|(?<![\w:/])((?:~/|/|[A-Za-z]:[\\/])[^\s，,。；;？?]+))""")


def query(text):
    pieces = text.strip().split(maxsplit=1)
    op = pieces[0].lower() if pieces else ""
    rest = pieces[1].strip() if len(pieces) == 2 else ""
    if op == "/project":
        if rest.lower() in ("ai", "env", "help"):
            return Request(rest.lower())
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ("'", '"'):
            rest = rest[1:-1]
        return Request("scan", rest)
    if op == "/h10" and rest.lower() in ("env", "framework"):
        return Request("env" if rest.lower() == "env" else "scan", legacy=True)
    if op.startswith("/") and op != "/check":
        return None
    text = rest if op == "/check" else text
    location = LOCAL_PATH.search(text)
    path = (location[1] or location[2]) if location else ""
    named = not path and bool(h10.H10_NAME.search(text))
    source = SUBJECT.search(text)
    rl = RL.search(text)
    if not (source or rl or named or re.search("用的(?:是)?什么框架|用了什么框架|用了什么算法", text)
            or path and re.search("框架|算法|扫描|探查|探索", text)):
        return None
    scoped = re.sub(r"(?:不要|别|禁止|无需)(?:读(?:取)?|访问|看)(?:我的)?(?:训练数据|训练记录|权重|密钥)", "", text)
    if DENY.search(scoped) or (not source and not rl and named and DENY.search(text)):
        return Request("skip")
    if named and re.search("训练曲线|训练结果|训练记录|训练情况|验证结果|实验列表", text) and "框架" not in text:
        return None
    if not named and CONCEPT.search(text) and not (source or path):
        return None
    if (rl or named or source or path) and re.search("环境|依赖|能否运行|能不能运行|安装情况", text):
        return Request("env", path, named)
    if (re.search("框架|什么算法|哪种算法|哪些算法|用了什么|用的什么|训练方式|技术栈|分析算法|训练入口|framework|algorithm", text, re.I)
            or (source or path) and (rl or re.search("读|分析|查|看|扫描|探|识别|解析|研究", text))):
        return Request("scan", path, named)
    return None


def plan(request):
    keys = ["inspect_project"]
    if request.action == "env":
        keys.append("inspect_rl_environment")
    if request.action == "ai":
        keys.append("inspect_module")
    return {name: {"目标": planning.LABELS[name], "进度": "待检查"} for name in keys}


def execute(session, request, emit):
    from . import project_scan, project_report, rl_environment

    session.last, session.events = None, []
    if request.action == "skip":
        return "未读取项目、训练数据或发送在线请求。"
    if request.action == "help":
        return ("用 /project 绝对路径 选择项目并分析，路径可含空格。/project 重新扫描，/project env 核对环境。"
                "仅 /project ai 发送匿名模块编号、固定技术标签和引用关系，请在线模型分析，可能计费。")
    if request.path:
        session.project_root = request.path
    root = session.h10_root if request.legacy or session.project_root is None else session.project_root
    evidence = {}
    checklist = plan(request)

    def trace(message):
        session._check_cancel()
        session.events.append(message)
        emit(message)

    def record(name, data):
        evidence[name, "{}"] = data
        checklist[name]["进度"] = "证据不足" if "错误" in data else "已取证"

    trace("执行 · inspect_project()")
    scan = None
    if not root:
        project = {"错误": "尚未选择项目。在聊天框输入 /project 本机项目绝对路径。"}
    else:
        try:
            scan = project_scan.explore(root, trace, session._check_cancel)
            project = project_report.summarize(scan)
        except (OSError, ValueError, RuntimeError):
            scan = None
            project = {"错误": "无法读取该项目。请用 /project 指定本机独立项目目录，避开链接、系统目录和用户主目录。"}
    record("inspect_project", project)
    sections = [project_report.render(project, "项目源码 · 仅本地分析")]
    if request.action == "env":
        trace("执行 · inspect_rl_environment()")
        labels = scan.labels() if scan else set()
        runtime = rl_environment.inspect(labels)
        if scan and "MuJoCo" in labels:
            runtime["记录"].extend(project_scan.mesh_summary(scan))
        record("inspect_rl_environment", runtime)
        sections.insert(0, project_report.render(runtime, "强化学习环境 · 仅本地分析"))
    result = {"rounds": 1, "calls": len(evidence), "online": False, "evidence": evidence, "checklist": checklist}
    if not session.safe(json.dumps(list(evidence.values()), ensure_ascii=False)):
        raise ChatError("项目证据含敏感字段，已拦截。")
    if request.action == "ai":
        checklist["inspect_module"]["进度"] = "未执行"
        if not session.client:
            sections.insert(0, "请先在管理 API 中选择在线模型。当前只展示本地检查。")
        elif not scan or not any(m.signals or m.features for m in scan.modules.values()):
            sections.insert(0, "没有足够的源码特征，未发送在线请求。")
        else:
            question, tools, ids = project_report.model_review(scan)
            trace("在线复核 · 仅发送匿名模块关系与技术标签")
            review = session.review_modules(question, tools, trace)
            seen = {path: code for path, code in ids.items() if re.search(r"\b" + code + r"\b", review["answer"])}
            legend = "　".join(f"{code} `{path}`" for path, code in seen.items())
            sections.insert(0, "### 在线模型分析 · 仅提供匿名特征\n\n" + review["answer"] + "\n\n" + legend)
            evidence.update(review["evidence"])
            if review["evidence"]:
                checklist["inspect_module"]["进度"] = "已取证"
            result.update(online=True, calls=1 + review["calls"], rounds=review["rounds"])
    session._check_cancel()
    answer = "\n\n".join(sections)
    if not session.safe(answer):
        raise ChatError("项目结果含敏感字段，已拦截。")
    result["answer"] = answer
    session.last = result
    return answer
