import ast
from collections import defaultdict, deque
from dataclasses import dataclass, field
import posixpath
import re
import tomllib
import warnings

from . import project_files
from .rl_signals import PACKAGES, Signal, analyze


DEPENDENCIES = {**PACKAGES, "rsl_rl_lib": PACKAGES["rsl_rl"], "dm_acme": PACKAGES["acme"]}
ENTRY = re.compile(r"^(?:__main__|main|train\w*|learn|runner|run|cli|launch)\.py$", re.I)


def _distribution(text):
    match = re.match(r"^([\w.-]+)(?:\[([\w, -]+)\])?(?=[\s<>=!~;@]|$)", text.strip())
    if match:
        name = match[1].lower().replace("-", "_")
        if name == "ray" and "rllib" in (match[2] or "").replace(" ", "").split(","):
            name = "ray.rllib"
        return DEPENDENCIES.get(name)


def _declarations(path, text, scripts):
    source = path.rsplit("/", 1)[-1].lower()
    declared = []
    if source == "pyproject.toml":
        doc = tomllib.loads(text)
        package = doc.get("project", {})
        poetry = doc.get("tool", {}).get("poetry", {})
        if path.lower() == "pyproject.toml":
            for group in (package.get("scripts", {}), poetry.get("scripts", {})):
                for target in group.values():
                    if isinstance(target, str) and re.fullmatch(r"[\w.]+:[\w.]+", target):
                        key = target.split(":")[0].replace(".", "/")
                        for prefix in ("", "src/"):
                            scripts.update((prefix + key + ".py", prefix + key + "/__init__.py"))
        names = list(package.get("dependencies", [])) + list(poetry.get("dependencies", {}))
        for group in package.get("optional-dependencies", {}).values():
            if isinstance(group, list):
                names.extend(group)
        for name in names:
            if isinstance(name, str) and (dep := _distribution(name)):
                line = next((i for i, part in enumerate(text.splitlines(), 1)
                             if name in part.partition("#")[0]), 1)
                declared.append(Signal(*dep, line, "manifest"))
    else:
        active = source.startswith("requirements")
        for line, raw in enumerate(text.splitlines(), 1):
            value = raw.partition("#")[0].strip()
            if not value:
                continue
            if source == "setup.cfg" and not raw[0].isspace():
                active = bool(re.match(r"install_requires\s*=", value))
                value = value.partition("=")[2].strip()
            if source.startswith("environment"):
                if not raw[0].isspace() and not value.startswith("-"):
                    active = value.startswith("dependencies:")
                if not value.startswith("-"):
                    continue
                value = value[1:].strip().strip("'\"")
            if active and (package := _distribution(value)):
                declared.append(Signal(*package, line, "manifest"))
    return list(dict.fromkeys(declared))


@dataclass
class Module:
    path: str
    signals: list[Signal]
    links: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    entry: bool = False
    features: tuple = ()


@dataclass
class Scan:
    index: project_files.Inventory
    modules: dict[str, Module] = field(default_factory=dict)
    primary: dict[str, str] = field(default_factory=dict)
    manifests: dict[str, list[Signal]] = field(default_factory=dict)
    skipped: int = 0

    def signals(self, paths):
        for path in paths:
            for signal in self.modules[path].signals:
                yield path, signal

    def labels(self):
        labels = {s.label for _, s in self.signals(self.primary or self.modules)}
        return labels | {s.label for items in self.manifests.values() for s in items}


FEATURES = {
    "learn": "训练接口", "train": "训练过程", "reset": "重置环境", "step": "步进",
    "backward": "反向传播", "sample": "采样", "predict": "策略预测", "rollout": "轨迹采集",
    "log_prob": "动作对数概率", "clamp": "截断", "normal": "正态采样", "randn": "正态采样",
    "mj_step": "仿真步进", "argsort": "排序", "evaluate": "评估", "add_transition": "存储转移",
    "solve_discrete_are": "离散 Riccati 方程", "std": "标准差",
}


class _RuntimeBranches(ast.NodeTransformer):
    def visit_If(self, node):
        self.generic_visit(node)
        condition = node.test
        if ((isinstance(condition, ast.Constant) and condition.value is False)
                or (isinstance(condition, ast.Name) and condition.id == "TYPE_CHECKING")
                or (isinstance(condition, ast.Attribute) and condition.attr == "TYPE_CHECKING")):
            return node.orelse
        return node


def _module(path, text, files, by_name):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = _RuntimeBranches().visit(ast.parse(text))
    folder = posixpath.dirname(path)
    node = Module(path, [])
    links, features, models = set(), set(), set()

    def connect(name, level=0):
        base = "/".join(folder.split("/")[:len(folder.split("/")) - max(0, level - 1)])
        for prefix in ([base] if level else [folder, "", "src"]):
            key = posixpath.join(prefix, name.replace(".", "/"))
            found = files.intersection((key + ".py", key + "/__init__.py"))
            if found:
                links.update(found)
                return

    for item in ast.walk(tree):
        if isinstance(item, ast.Import):
            for alias in item.names:
                connect(alias.name)
        elif isinstance(item, ast.ImportFrom):
            if item.module:
                connect(item.module, item.level)
            for alias in item.names:
                connect(".".join(filter(None, [item.module, alias.name])), item.level)
        elif isinstance(item, ast.If) and isinstance(item.test, ast.Compare):
            test = item.test
            node.entry |= (isinstance(test.left, ast.Name) and test.left.id == "__name__"
                           and any(isinstance(c, ast.Constant) and c.value == "__main__" for c in test.comparators))
        elif isinstance(item, ast.Call):
            name = getattr(item.func, "attr", getattr(item.func, "id", ""))
            if name in FEATURES:
                features.add(FEATURES[name])
        elif isinstance(item, ast.Constant) and isinstance(item.value, str):
            value = item.value
            if len(value) > 180 or not re.fullmatch(r"[\w ./+-]+\.(py|xml)", value) or value.startswith("/"):
                continue
            target = posixpath.normpath(posixpath.join(folder, value))
            if value.endswith(".xml"):
                if not target.startswith("../"):
                    models.add(target)
            elif target in files:
                links.add(target)
            elif len(by_name.get(value, ())) == 1:
                links.add(by_name[value][0])
    node.links = sorted(links - {path})
    node.models = sorted(models)[:8]
    node.features = tuple(sorted(features))
    local = {key.split(".")[0] for key in PACKAGES
             if any(posixpath.join(prefix, key.split(".")[0] + suffix) in files
                    for prefix in (folder, "", "src") for suffix in (".py", "/__init__.py"))}
    node.signals = analyze(tree, local)
    return node


def explore(root, trace=lambda text: None, check=lambda: None):
    check()
    index = project_files.inventory(root)
    report = Scan(index)
    names = defaultdict(list)
    files, scripts = set(), set()
    trace(f"筛选 · {len(index.files)} 个源码和依赖候选文件")
    for path in index.files:
        check()
        if path.lower().endswith(".py"):
            files.add(path)
            names[posixpath.basename(path)].append(path)
        else:
            try:
                report.manifests[path] = _declarations(path, project_files.read_text(index, path), scripts)
            except (OSError, ValueError, TypeError, AttributeError, RecursionError, OverflowError):
                report.skipped += 1

    ordered = sorted(files, key=lambda p: (p.count("/"), not ENTRY.match(posixpath.basename(p)), p))
    queue = deque(ordered)
    seen = set()
    trace("跟踪 · 从入口解析本地导入与脚本引用，优先检查关联模块")
    while queue:
        check()
        path = queue.popleft()
        if path in seen:
            continue
        seen.add(path)
        try:
            text = project_files.read_text(index, path)
            module = _module(path, text, files, names)
        except (ValueError, OSError, SyntaxError, RecursionError, OverflowError):
            report.skipped += 1
            continue
        report.modules[path] = module
        queue.extendleft(reversed([p for p in module.links if p not in seen]))
    candidates = sorted(scripts.intersection(report.modules)) or [path for path, module in report.modules.items()
                  if module.entry or ENTRY.match(posixpath.basename(path)) or ("/" not in path and module.links)]
    if candidates:
        depth = min(path.count("/") for path in candidates)
        seeds = [p for p in candidates if p.count("/") == depth or p in scripts]
        report.primary = dict.fromkeys(seeds, "")
        queue = deque(seeds)
        while queue:
            check()
            parent = queue.popleft()
            for path in report.modules[parent].links:
                if path in report.modules and path not in report.primary:
                    report.primary[path] = parent
                    queue.append(path)
    trace(f"交叉核对 · {len(report.modules)} 份 Python 源码，{len(report.primary)} 个入口及关联模块")
    return report


def mesh_summary(report):
    from xml.etree import ElementTree
    candidates = dict.fromkeys(model for path in report.primary or report.modules
                               for model in report.modules[path].models)
    result = []
    for name in list(candidates)[:8]:
        try:
            text = project_files.read_model(report.index, name)
            if "<!" in text or "\x00" in text:
                continue
            tree = ElementTree.fromstring(text)
            if tree.tag != "mujoco":
                continue
            compiler = tree.find("compiler")
            prefix = compiler.get("meshdir", compiler.get("assetdir", "")) if compiler is not None else ""
            meshes = {m.get("file") for m in tree.findall("asset/mesh") if m.get("file")}
            if not 0 < len(meshes) <= 1024:
                continue
            count = 0
            for mesh in meshes:
                joined = posixpath.normpath(posixpath.join(posixpath.dirname(name), prefix, mesh))
                if joined.startswith(("/", "../")) or "\\" in joined or ":" in joined:
                    raise ValueError
                count += project_files.has_mesh(report.index, joined)
            result.append(f"MuJoCo 模型 XML 可解析，非空网格文件 {count}/{len(meshes)}。")
        except (OSError, ValueError, ElementTree.ParseError):
            continue
    return result
