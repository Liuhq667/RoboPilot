from .tools import Tool
from .transport import ChatError
from .rl_signals import ALGORITHMS, DIRECT, PACKAGES
from .project_scan import FEATURES


CATEGORY = {"framework": "强化学习框架", "algorithm": "算法或控制方法", "simulator": "仿真与环境", "backend": "计算库"}
EVIDENCE = {"call": "源码调用", "pattern": "结构推断", "import": "仅见导入", "manifest": "依赖声明"}
WHY = {
    "ARS": "正负扰动、评分差与策略更新",
    "LQR": "Riccati 方程与反馈增益求解",
    "CEM": "采样、精英筛选与分布更新",
    "PPO": "新旧策略比率、裁剪与优势加权",
    "差分进化": "差分变异与候选选择",
}
PUBLIC_LABELS = {label for _, label in PACKAGES.values()} | set(ALGORITHMS.values()) | set(DIRECT.values()) | set(WHY)


def _ranked(signals):
    selected = {}
    for path, signal in signals:
        rank = (list(EVIDENCE).index(signal.strength), path.count("/"), len(path), signal.line)
        if signal.label not in selected or rank < selected[signal.label][0]:
            selected[signal.label] = rank, path, signal
    return [(path, signal) for _, path, signal in sorted(selected.values(), key=lambda s: (
        list(CATEGORY).index(s[2].category), s[0], s[2].label))]


def _line(path, signal):
    why = WHY.get(signal.label) if signal.strength == "pattern" else ""
    detail = EVIDENCE[signal.strength] + ("，" + why if why else "")
    return f"{signal.label}（{detail}） `{path}:{signal.line}`"


def _chain(scan, path):
    chain = []
    while path:
        chain.append(path)
        path = scan.primary.get(path)
    return " → ".join(f"`{p}`" for p in reversed(chain[-6:]))


def summarize(scan):
    main = _ranked(scan.signals(scan.primary or scan.modules))
    other = _ranked(scan.signals(set(scan.modules) - set(scan.primary))) if scan.primary else []
    declared = _ranked((p, s) for p, signals in scan.manifests.items() for s in signals)
    records = []
    result = {"来源": "本机项目源码", "记录": records}
    confirmed = [s.label for _, s in main if s.category == "framework" and s.strength == "call"]
    inferred = [s.label for _, s in main if s.category == "algorithm" and s.strength == "pattern" and s.label != "LQR"]
    called = [s.label for _, s in main if s.category == "algorithm" and s.strength == "call"]
    if confirmed:
        result["说明"] = "源码调用了 " + "、".join(confirmed) + " 框架。"
    elif inferred:
        result["说明"] = "未确认使用现成强化学习框架。源码中有自定义算法的实现特征。"
    else:
        result["说明"] = "未确认项目使用的强化学习框架。仅有导入或依赖声明不足以证明实际训练方式。"
        result["错误"] = "可将 /project 指向具体训练子目录，或核对训练入口。"
    if called:
        result["说明"] += "代码调用了 " + "、".join(called) + "。"
    if inferred:
        result["说明"] += "训练算法可能是 " + "、".join(inferred) + "。"
    if not scan.primary:
        records.append("没有定位到独立入口，以下为全项目候选。")
    else:
        candidates = [(p, s) for p, s in main if s.category in ("framework", "algorithm")
                      and s.strength in ("call", "pattern")]
        target = next((p for p, s in candidates if s.label != "LQR"), None)
        if target:
            records.append("入口引用链　" + _chain(scan, target))
    for key, heading in CATEGORY.items():
        values = [_line(p, s) for p, s in main if s.category == key]
        if values:
            records.extend(heading + "　" + value for value in values[:6])
    old = [_line(p, s) for p, s in other if s.label not in {i.label for _, i in main}]
    if old:
        records.append("其他未关联入口的模块，单独列出　" + "、".join(old[:6]))
    if declared:
        records.append("依赖声明　" + "、".join(f"{s.label} `{p}:{s.line}`" for p, s in declared[:8]))
    info = (f"解析 {len(scan.modules)} 个 Python 文件、{len(scan.manifests)} 份依赖清单，"
            f"跳过 {scan.skipped} 个无法解析的文件。")
    if scan.index.limited:
        info += "部分目录不可访问或达到扫描上限，结论仅覆盖已读文件。"
    records.append(info + "静态分析未运行项目、加载权重或读取训练记录。")
    return result


def render(result, title):
    parts = ["### " + title, result.get("说明"), result.get("错误")]
    parts.append("\n".join("- " + text for text in result.get("记录", [])))
    return "\n\n".join(part for part in parts if part)


def model_review(scan):
    candidates = sorted(scan.modules, key=lambda p: (
        p not in scan.primary,
        not any(s.category in ("algorithm", "framework") for s in scan.modules[p].signals),
        not scan.modules[p].signals, not scan.modules[p].features))
    identifiers = {path: f"M{number}" for number, path in enumerate(candidates[:40], 1)}
    facts = {}
    for path, code in identifiers.items():
        unit = scan.modules[path]
        if (any(item.label not in PUBLIC_LABELS or item.strength not in EVIDENCE for item in unit.signals)
                or not set(unit.features).issubset(FEATURES.values())):
            raise ChatError("存在未获准发送的项目字段，已停止在线复核。")
        facts[code] = {
            "范围": ("入口关联" if path in scan.primary else "其他模块") if scan.primary else "入口未知",
            "线索": [EVIDENCE[s.strength] + " " + s.label for _, s in _ranked((path, s) for s in unit.signals)],
            "操作特征": list(unit.features),
            "引用": [identifiers[link] for link in unit.links if link in identifiers][:12],
        }
    overview = [" ".join([code, item["范围"], *item["线索"]]) for code, item in facts.items()]
    question = ("分析 Python 项目中的强化学习框架、算法、仿真环境和数值库。"
                "以下仅为本机静态分析产生的匿名模块索引。按需用 inspect_module 查询操作和引用，"
                "主动追踪关联模块。简短中文回答，引用模块编号，区分调用、导入和推断，"
                "不要把其他模块或依赖声明当作入口结论，不猜测未观测的事实。\n" + "\n".join(overview))
    tools = {"inspect_module": Tool(lambda module: facts[module], "查看一个匿名模块的操作特征和引用编号",
                                   {"module": {"type": "string", "enum": list(facts)}})}
    return question, tools, identifiers
