import re

from . import planning, project_commands
from .adapters import Selection


LOCAL_ONLY = re.compile(r"只在本地|仅在本地|(?:不(?:要|用|需要)?|别|禁止|无需)(?:再|去|帮我|自动|直接|擅自)*联网")
NO_UPLOAD = re.compile(r"(?:不要|禁止|别|无需|不用|不允许|不能|不得|勿|不准|不许).{0,32}(?:上传|分享|发送|外发|上云)")
TRAINING_DATA = re.compile(r"训练(?:的)?(?:日志|摘要|数据|情况|记录|结果|表现)|"
                           r"\btraining (?:summary|records?|results?|data)\b", re.I)
PRIVATE = re.compile(r"训练曲线|实验记录|训练指标|训练集|学习课程|课程内容|sim2real|"
                     r"\b(?:checkpoint|dataset|training metrics|reward curve)\b|"
                     r"\.(?:csv|pt|pth|ckpt|safetensors|onnx|npz|jsonl)\b", re.I)
LOCAL = re.compile(r"本地处理|仅本机|本机处理|不上网|(?:do not|don't|never|no)\s+(?:send|upload|network|internet|online|share)", re.I)
FILE_PATH = re.compile(r"(?<![a-zA-Z0-9_:])(?:~/|/(?:[^/\s]+/)+|[a-zA-Z]:[\\/])")


def has_path(text):
    return bool(FILE_PATH.search(text)) or any(
        (m[1] or m[2])[1:2] not in ("]", ")", ">")
        for m in project_commands.LOCAL_PATH.finditer(text))


def protected_input(text, adapters):
    return (LOCAL_ONLY.search(text) or NO_UPLOAD.search(text) or LOCAL.search(text)
            or TRAINING_DATA.search(text) or PRIVATE.search(text) or has_path(text)
            or any(a.query(text) is not None for a in adapters))


def _private(text, intent, denied):
    return (not planning.PRIVATE_TOOLS.isdisjoint((*intent.names, *denied))
            or intent.kind != "concept" and TRAINING_DATA.search(text))


def _local_history(text, adapters):
    return (text.startswith("/") or LOCAL_ONLY.search(text) or NO_UPLOAD.search(text)
            or planning.rl_request(text.casefold()) == "rl_capacity"
            or project_commands.query(text)
            or any(adapter.query(text) is not None for adapter in adapters)
            or _private(text, planning.analyze(text), planning.excluded(text)))


def _recent(turns, adapters):
    pairs = []
    total = 0
    for q, a in reversed(turns[-6:]):
        if _local_history(q, adapters):
            continue
        total += len(q) + len(a)
        if total > 12000:
            break
        pairs.append([{"role": "user", "content": q}, {"role": "assistant", "content": a}])
    return [m for pair in reversed(pairs) for m in pair]


def route(session, text):
    request = project_commands.query(text)
    if request and (request.path or request.action == "skip" or text.lower().startswith("/project")):
        return request, None
    for adapter in session.adapters:
        selector = adapter.query(text)
        if selector in ("env", "framework"):
            action = "env" if selector == "env" else "scan"
            root = getattr(session, adapter.root_attr)
            return project_commands.Request(action, root or "", temporary=True), None
        if selector is not None:
            return None, Selection(adapter, selector)
    return request, None
