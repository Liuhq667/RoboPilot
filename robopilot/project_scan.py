import ast
from collections import ChainMap, defaultdict, deque
from dataclasses import dataclass, field
from hashlib import sha256
import posixpath
import re
import tomllib
import warnings

from . import project_files
from .project_flow import Flow, Resolver, Symbol
from .rl_signals import DIRECT, PACKAGES, Signal, analyze


DEPENDENCIES = {**PACKAGES, "rsl_rl_lib": PACKAGES["rsl_rl"], "dm_acme": PACKAGES["acme"]}
ENTRY = re.compile(r"^(?:__main__|main|train\w*|learn|runner|run|cli|launch)\.py$", re.I)


def _distribution(text):
    match = re.match(r"^([\w.-]+)(?:\[([\w, -]+)\])?(?=[\s<>=!~;@]|$)", text.strip())
    if match:
        name = match[1].lower().replace("-", "_")
        if name == "ray" and "rllib" in (match[2] or "").replace(" ", "").split(","):
            name = "ray.rllib"
        return DEPENDENCIES.get(name)


def _declarations(path, text):
    scripts = defaultdict(set)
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
                        module, function = target.split(":")
                        key = module.replace(".", "/")
                        for prefix in ("", "src/"):
                            for suffix in (".py", "/__init__.py"):
                                scripts[prefix + key + suffix].add(function)
        names = list(package.get("dependencies", [])) + list(poetry.get("dependencies", {}))
        for group in package.get("optional-dependencies", {}).values():
            if isinstance(group, list):
                names.extend(group)
        lines = {}
        for line, part in enumerate(text.splitlines(), 1):
            for key in re.findall(r"[\w.-]+", part.partition("#")[0]):
                lines.setdefault(key, line)
        for name in names:
            if isinstance(name, str) and (dep := _distribution(name)):
                key = re.match(r"[\w.-]+", name.strip())[0]
                declared.append(Signal(*dep, lines.get(key, 1), "manifest"))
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
    return tuple(dict.fromkeys(declared)), scripts


@dataclass(slots=True)
class Block:
    flow: Flow = field(default_factory=Flow)
    signals: list[Signal] = field(default_factory=list)
    edges: set[tuple[str, str]] = field(default_factory=set)
    models: set[str] = field(default_factory=set)
    features: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class Module:
    signals: tuple[Signal, ...]
    links: tuple[str, ...]
    models: tuple[str, ...]
    features: tuple[str, ...]


@dataclass
class Scan:
    index: project_files.Inventory
    modules: dict[str, Module] = field(default_factory=dict)
    primary: dict[str, str] = field(default_factory=dict)
    manifests: dict[str, tuple[Signal, ...]] = field(default_factory=dict)
    skipped: int = 0

    def signals(self, paths):
        for path in paths:
            for signal in self.modules[path].signals:
                yield path, signal

    def labels(self):
        labels = {s.label for _, s in self.signals(self.primary or self.modules)
                  if s.strength in ("call", "pattern", "import")}
        return labels | {s.label for items in self.manifests.values() for s in items}


FEATURES = {
    "learn": "训练接口", "train": "训练过程", "reset": "重置环境", "step": "步进",
    "backward": "反向传播", "sample": "采样", "predict": "策略预测", "rollout": "轨迹采集",
    "log_prob": "动作对数概率", "clamp": "截断", "normal": "正态采样", "randn": "正态采样",
    "mj_step": "仿真步进", "argsort": "排序", "evaluate": "评估", "add_transition": "存储转移",
    "solve_discrete_are": "离散 Riccati 方程", "std": "标准差",
}


class _RuntimeBranches(ast.NodeTransformer):
    def visit_FunctionDef(self, node):
        self.generic_visit(node)
        for index, child in enumerate(node.body):
            if isinstance(child, (ast.Return, ast.Raise)):
                del node.body[index + 1:]
                break
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node):
        self.generic_visit(node)
        condition = node.test
        if isinstance(condition, ast.Constant):
            return node.body if condition.value else node.orelse
        if ((isinstance(condition, ast.Name) and condition.id == "TYPE_CHECKING")
                or (isinstance(condition, ast.Attribute) and condition.attr == "TYPE_CHECKING")):
            return node.orelse
        return node


def _entry_guard(node):
    test = node.test
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.NotEq))):
        return
    name, value = test.left, test.comparators[0]
    if isinstance(value, ast.Name):
        name, value = value, name
    if (isinstance(name, ast.Name) and name.id == "__name__" and
            isinstance(value, ast.Constant) and value.value == "__main__"):
        return (node.body, node.orelse) if isinstance(test.ops[0], ast.Eq) else (node.orelse, node.body)


def _scopes(node, scope=""):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        scope = f"{scope}.{node.name}" if scope else node.name
    elif isinstance(node, ast.Lambda):
        scope = f"@lambda{node.lineno}"
    elif not scope and isinstance(node, ast.If) and (branches := _entry_guard(node)):
        for mode, body in zip(("@main", "@import"), branches):
            for child in body:
                yield from _scopes(child, mode)
        return
    yield scope, node
    for child in ast.iter_child_nodes(node):
        yield from _scopes(child, scope)


def _dotted(node):
    names = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(names)]) if isinstance(node, ast.Name) else ""


def _script_arg(item, name, values):
    if not item.args or any(k.arg in ("shell", "executable") for k in item.keywords):
        return
    arg = item.args[0]
    if name == "runpy.run_path":
        main = any(k.arg == "run_name" and isinstance(k.value, ast.Constant)
                   and k.value.value == "__main__" for k in item.keywords)
        return arg, "@main" if main else "@import"
    if name not in {"subprocess.run", "subprocess.call", "subprocess.Popen", "subprocess.check_call",
                    "subprocess.check_output"}:
        return
    if isinstance(arg, ast.Name):
        arg = values.get(arg.id)
    if not isinstance(arg, (ast.List, ast.Tuple)) or len(arg.elts) < 2:
        return
    command = arg.elts[0]
    if _dotted(command) != "sys.executable" and not (
            isinstance(command, ast.Constant) and isinstance(command.value, str)
            and re.fullmatch(r"python(?:3(?:\.\d+)?)?", command.value)):
        return
    args = iter(arg.elts[1:])
    for part in args:
        if isinstance(part, ast.Constant) and isinstance(part.value, str) and part.value.startswith("-"):
            if part.value in ("-X", "-W"):
                next(args, None)
            elif part.value not in ("-B", "-E", "-I", "-O", "-OO", "-s", "-S", "-u"):
                return
        else:
            if isinstance(part, ast.Call) and _dotted(part.func) == "str" and len(part.args) == 1:
                part = part.args[0]
            return part, "@main"


def _script_path(node, values, depth=0):
    if depth >= 16:
        return

    def resolve(part):
        return _script_path(part, values, depth + 1)

    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return "__file__"
        return resolve(values.get(node.id))
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) <= 180:
        if re.fullmatch(r"[\w ./+-]+", node.value) and not node.value.startswith("/"):
            return node.value
    if isinstance(node, ast.Call):
        if _dotted(node.func) in ("str", "Path", "pathlib.Path") and len(node.args) == 1:
            return resolve(node.args[0])
        if isinstance(node.func, ast.Attribute) and node.func.attr == "resolve" and not node.args:
            return resolve(node.func.value)
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        if parent := resolve(node.value):
            return posixpath.normpath(posixpath.join(parent, ".."))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        if (left := resolve(node.left)) and (right := resolve(node.right)) and len(left) + len(right) <= 512:
            return posixpath.join(left, right)


def _module(path, text, files, local):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = _RuntimeBranches().visit(ast.parse(text))
    folder = posixpath.dirname(path)
    blocks = defaultdict(Block)
    bindings, shadowed = defaultdict(dict), defaultdict(set)
    values, parameters, wrappers = defaultdict(dict), {}, {}
    owners, calls = {}, []

    def connect(block, name, level=0):
        base = "/".join(folder.split("/")[:len(folder.split("/")) - max(0, level - 1)])
        for prefix in ([base] if level else [folder, "", "src"]):
            key = posixpath.join(prefix, name.replace(".", "/"))
            for suffix in (".py", "/__init__.py"):
                target = key + suffix
                if target in files:
                    block.edges.add((target, "@import"))
                    return target

    for scope, item in _scopes(tree):
        block = blocks[scope]
        block.flow.record(item)
        if isinstance(item, (ast.Import, ast.ImportFrom, ast.Call, ast.Assign, ast.AugAssign, ast.AnnAssign)):
            owners[item.lineno] = scope
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            parameters[scope] = [arg.arg for arg in item.args.posonlyargs + item.args.args]
        elif isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
            key = item.targets[0].id
            values[scope][key] = None if key in values[scope] else item.value
        elif isinstance(item, ast.arg):
            shadowed[scope].add(item.arg)
        elif isinstance(item, ast.ClassDef):
            block.edges.add((path, scope + ".__init__"))
        elif isinstance(item, ast.Import):
            for alias in item.names:
                target = connect(block, alias.name)
                bindings[scope][alias.asname or alias.name] = (target, "" if target else alias.name)
        elif isinstance(item, ast.ImportFrom):
            parent = connect(block, item.module, item.level) if item.module else None
            for alias in item.names:
                full = ".".join(filter(None, [item.module, alias.name]))
                target = connect(block, full, item.level)
                if item.level and not (target or parent):
                    continue
                member = "" if target else alias.name if parent else full
                bindings[scope][alias.asname or alias.name] = (target or parent, member)
        elif isinstance(item, ast.Call):
            name = getattr(item.func, "attr", getattr(item.func, "id", ""))
            if name in FEATURES:
                block.features.add(FEATURES[name])
            if fn := _dotted(item.func):
                calls.append((scope, fn, item))
        elif isinstance(item, ast.Constant) and isinstance(item.value, str):
            value = item.value
            if len(value) <= 180 and not value.startswith("/") and re.fullmatch(r"[\w ./+-]+\.xml", value):
                target = posixpath.normpath(posixpath.join(folder, value))
                if not target.startswith("../"):
                    block.models.add(target)

    def launch(scope, arg, mode):
        value = _script_path(arg, ChainMap(values[scope], values[""]))
        if value and value.endswith(".py"):
            target = posixpath.normpath(posixpath.join(folder, value))
            if target in files:
                blocks[scope].edges.add((target, mode))

    local_calls = []
    for scope, fn, item in calls:
        block = blocks[scope]
        prefix, _, member = fn.rpartition(".")
        if prefix in ("self", "cls") and prefix in shadowed[scope] and "." in scope:
            fn = scope.rsplit(".", 1)[0] + "." + member
        elif fn.partition(".")[0] in shadowed[scope] or fn.partition(".")[0] in values[scope]:
            continue
        if f"{scope}.{fn}" in blocks:
            fn = f"{scope}.{fn}"
        if fn in blocks:
            block.edges.add((path, fn))
            local_calls.append((scope, fn, item))
        else:
            name = ""
            for key, tail in ((fn, ""), (prefix, member)):
                binding = bindings[scope].get(key, bindings[""].get(key))
                if binding:
                    target, head = binding
                    name = ".".join(filter(None, [head, tail]))
                    if target and name:
                        block.edges.add((target, name))
                    break
            if script := _script_arg(item, name, values[scope]):
                arg, mode = script
                if isinstance(arg, ast.Name) and arg.id in parameters.get(scope, ()) and arg.id not in values[scope]:
                    wrappers[scope] = (parameters[scope].index(arg.id), mode)
                else:
                    launch(scope, arg, mode)

    for scope, fn, item in local_calls:
        if fn in wrappers:
            index, mode = wrappers[fn]
            if index < len(item.args):
                launch(scope, item.args[index], mode)

    for scope, imports in bindings.items():
        for key, (target, name) in imports.items():
            if target or name.partition(".")[0] not in local:
                blocks[scope].flow.imports[key] = Symbol(target or "", name)
    for signal in analyze(tree, local):
        blocks[owners.get(signal.line, "")].signals.append(signal)
    return dict(blocks)


def _resolve(report, parsed, scripts, check):
    seeds = sorted(scripts.keys() & parsed.keys())
    if not seeds:
        candidates = [path for path, blocks in parsed.items()
                      if "@main" in blocks or ENTRY.match(posixpath.basename(path))]
        if candidates:
            depth = min(path.count("/") for path in candidates)
            seeds = [p for p in candidates if p.count("/") == depth]
            preferred = [p for p in seeds if posixpath.basename(p) in ("main.py", "__main__.py")]
            seeds = preferred or [p for p in seeds if ENTRY.match(posixpath.basename(p))] or seeds
        else:
            seeds = [p for p, blocks in parsed.items() if "/" not in p and blocks[""].edges]
    queue = deque((p, fn, "") for p in seeds for fn in sorted(scripts.get(p) or {"@main"}))
    seen = defaultdict(set)
    resolver = Resolver(parsed, check)
    while queue:
        check()
        path, scope, parent = queue.popleft()
        if path not in parsed or scope in seen[path]:
            continue
        report.primary.setdefault(path, parent)
        seen[path].add(scope)
        if scope:
            queue.append((path, "", path))
        if scope in parsed[path]:
            edges = parsed[path][scope].edges.union(resolver.follow(path, scope))
            for child, name in sorted(edges):
                queue.append((child, name, path))

    report.index.limited |= resolver.limited
    for path, blocks in parsed.items():
        check()
        active = seen.get(path, {""})
        signals, links, models, features = [], set(), set(), set()
        for scope, block in blocks.items():
            if scope in active:
                here = Symbol(path, scope)
                extra = resolver.signals.get(here, set()).difference(block.signals)
                signals.extend(block.signals)
                signals.extend(sorted(extra, key=lambda s: (s.line, s.category, s.label)))
                links.update(t.path for t in resolver.links.get(here, ()) if t.path != path)
                links.update(child for child, _ in block.edges if child != path)
                models.update(block.models)
                features.update(block.features)
            else:
                for item in block.signals:
                    if item.strength in ("call", "pattern"):
                        strength = "unlinked" if item.strength == "call" else "candidate"
                        signals.append(Signal(item.category, item.label, item.line, strength))
        report.modules[path] = Module(tuple(signals), tuple(sorted(links)), tuple(sorted(models)[:8]),
                                      tuple(sorted(features)))


def explore(root, trace=lambda text: None, check=lambda: None, *, cache=None):
    check()
    index = project_files.inventory(root, check)
    report = Scan(index)
    parsed, scripts = {}, {}
    files = frozenset(path for path in index.sizes if path.lower().endswith(".py"))
    scope = index.root, files
    previous = cache.get("modules", {}) if cache and cache.get("scope") == scope else {}
    current, reused = {}, 0
    trace(f"筛选 · {len(index.sizes)} 个源码和依赖候选文件")
    trace("跟踪 · 从入口解析本地导入、函数调用和脚本启动关系")
    shadowed = defaultdict(set)
    packages = {key.partition(".")[0] for key in (*PACKAGES, *DIRECT)}
    for path in files:
        folder, _, name = path.removesuffix(".py").rpartition("/")
        if name == "__init__":
            folder, _, name = folder.rpartition("/")
        if name in packages:
            shadowed[folder].add(name)
    roots = shadowed[""] | shadowed["src"]
    for path, raw in project_files.sources(index):
        check()
        if raw is None:
            report.skipped += 1
            continue
        key = path, sha256(raw).digest()
        try:
            if key in previous:
                current[key] = previous[key]
                reused += 1
            elif path in files:
                local = roots | shadowed.get(path.rpartition("/")[0], set())
                current[key] = _module(path, raw.decode("utf-8-sig"), files, local)
            else:
                current[key] = _declarations(path, raw.decode("utf-8-sig"))
        except (ValueError, TypeError, AttributeError, SyntaxError, RecursionError, OverflowError):
            current[key] = None
        if current[key] is None:
            report.skipped += 1
            continue
        if path in files:
            parsed[path] = current[key]
        else:
            report.manifests[path], entries = current[key]
            scripts.update(entries)
    if previous and len(previous) == reused == len(current):
        report.modules = cache["resolved"].copy()
        report.primary = cache["primary"].copy()
        report.index.limited |= cache["limited"]
    else:
        _resolve(report, parsed, scripts, check)
    trace(f"交叉核对 · {len(report.modules)} 份 Python 源码，{len(report.primary)} 个入口及关联模块")
    if cache is not None:
        trace(f"内容核验 · 复用 {reused} 份未变的解析结果，新解析 {len(current) - reused} 份")
        cache.update(scope=scope, modules=current, resolved=report.modules.copy(),
                     primary=report.primary.copy(), limited=report.index.limited)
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
