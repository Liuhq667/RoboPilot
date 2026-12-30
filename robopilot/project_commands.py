from dataclasses import dataclass
import json
import re

from . import planning, ros_read
from .transport import ChatError


@dataclass(frozen=True)
class Request:
    action: str
    path: str = ""
    temporary: bool = False
    page: int = 1


RL = re.compile(r"强化学习|(?<![a-z0-9])(?:rl|mujoco|ars|rllib|sb3|gymnasium)(?![a-z0-9])", re.I)
SUBJECT = re.compile(r"项目|工程|代码库|仓库|源码|训练代码|我的代码|这个代码|目录|\b(?:repo(?:sitory)?|project)\b", re.I)
DENY = re.compile(r"(?:不(?:要|需要|用)?|禁止|别|无需|请勿|勿|不允许|不许|不得|不准)(?:再|去|帮我|自动|直接|擅自)*(?:读|检查|分析|查|扫描|访问|看|探索|探查|识别|打开|加载)")
CONCEPT = re.compile(r"什么是|原理|概念|怎么搭建|如何搭建|如何安装|环境设计|如何选择|有哪些框架|框架有哪些")
LOCAL_PATH = re.compile(r"""(?:["'“]((?:~/|/|[A-Za-z]:[\\/])[^"'”\n]+)["'”]|(?<![a-zA-Z0-9_:/])((?:~/|/|[A-Za-z]:[\\/])[^\s，,。；;？?]+))""")


def query(text):
    pieces = text.strip().split(maxsplit=1)
    op = pieces[0].lower() if pieces else ""
    rest = pieces[1].strip() if len(pieces) == 2 else ""
    if op == "/project":
        if match := re.fullmatch(r"preview\s+(.+)", rest, re.I):
            page = match[1]
            return Request("preview", page=int(page) if re.fullmatch("[0-9]{1,4}", page) else 0)
        if rest.lower() in ("ai", "env", "help", "preview"):
            return Request(rest.lower())
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ("'", '"'):
            rest = rest[1:-1]
        return Request("scan", rest)
    if op.startswith("/") and op != "/check" and "/" not in op[1:]:
        return None
    text = rest if op == "/check" else text
    if op == "/check" and text.lower().split(maxsplit=1)[:1] == ["/project"]:
        nested = query(text)
        return Request("preview") if nested.action == "ai" else nested
    location = LOCAL_PATH.search(text)
    path = (location[1] or location[2]) if location else ""
    if path in ros_read.TOPICS or path.startswith(("/var/log/", "/dev/")):
        path = ""
    if path and not re.search(r"^(?:~/|[A-Za-z]:[\\/]|/[^/]+/)", path) and not SUBJECT.search(text):
        path = ""
    source = SUBJECT.search(text)
    rl = RL.search(text)
    if not (source or rl or path or re.search("用的(?:是)?什么框架|用了什么框架|用了什么算法", text)):
        return None
    scoped = re.sub(r"(?:不要|别|禁止|无需|请勿|勿|不允许|不许|不得|不准)(?:读(?:取)?|访问|看)(?:我的)?(?:训练数据|训练记录|权重|密钥)", "", text)
    if not (path or source) and planning.rl_request(planning.scope(text)[0]) == "rl_capacity":
        return None
    if DENY.search(scoped):
        return Request("skip")
    if not path and planning.analysis_tasks(text.casefold()) and not re.search("源码|框架|算法|训练入口", text):
        return None
    if (not path and re.search(r"cpu|gpu|显卡|显存|内存|温度|磁盘|系统日志", text, re.I)
            and not re.search("框架|源码|训练入口|依赖|算法", text)):
        return None
    if CONCEPT.search(text) and not (source or path):
        return None
    if (rl or source or path) and re.search("环境|依赖|能否运行|能不能运行|安装情况", text):
        return Request("env", path)
    if (path or re.search("框架|什么算法|哪种算法|哪些算法|用了什么|用的什么|训练方式|技术栈|分析算法|训练入口|framework|algorithm", text, re.I)
            or (source or path) and (rl or re.search("读|分析|查|看|扫描|探|识别|解析|研究", text))):
        return Request("scan", path)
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
    from .project_review import Catalog

    session.last, session.events = None, []
    if request.action == "skip":
        return "未读取项目、训练数据或发送在线请求。"
    if request.action == "help":
        return ("用 /project 绝对路径 选择项目并分析，路径可含空格。/project 重新扫描，/project env 核对环境。"
                "/project preview 在本机预览可发送的技术特征，追加页码翻页。仅 /project ai 请求在线模型分析，可能计费。")
    if request.path and not request.temporary:
        session.project_root = request.path
    root = request.path if request.temporary else session.project_root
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
            scan = project_scan.explore(root, trace, session._check_cancel, cache=session.project_cache)
            project = project_report.summarize(scan)
        except (OSError, ValueError, RuntimeError):
            session.project_cache.clear()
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
    if request.action in ("preview", "ai"):
        if request.action == "ai":
            checklist["inspect_module"]["进度"] = "未执行"
        if request.action == "ai" and not session.client:
            sections.insert(0, "请先在管理 API 中选择在线模型。当前只展示本地检查。")
        elif not scan or not any(m.signals or m.features for m in scan.modules.values()):
            sections.insert(0, "没有足够的源码特征，未发送在线请求。")
        else:
            facts, ids = project_report.module_index(scan)
            catalog = Catalog(facts)
            if request.action == "preview":
                answer = catalog.preview(request.page)
                if not session.safe(answer):
                    raise ChatError("预览包含敏感字段，已拦截。")
                session.last = dict(result, answer=answer)
                return answer
            question, tools = catalog.request()
            trace("在线复核 · 仅发送匿名模块关系与技术标签")
            review = session.review_modules(question, tools, trace)
            sections.insert(0, catalog.verified(review, ids))
            evidence.update(review["evidence"])
            for (name, _), data in review["evidence"].items():
                step = checklist.setdefault(name, {"目标": tools[name].description})
                step["进度"] = "证据不足" if "错误" in data else "已取证"
            result.update(online=True, calls=1 + review["calls"], rounds=review["rounds"])
    session._check_cancel()
    answer = "\n\n".join(sections)
    if not session.safe(answer):
        raise ChatError("项目结果含敏感字段，已拦截。")
    result["answer"] = answer
    session.last = result
    return answer
