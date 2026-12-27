import csv
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
import re
import stat

from .metrics import _metric


CONFIG = Path(__file__).resolve().parents[1] / ".robopilot" / "h10.local"
MAX_BYTES = 2 * 1024 * 1024
LAB = Path("hardware/Project/experiments/h10_loop")
TABLES = {
    "base": ("平衡基线 · ARS", "training/rounds.csv"),
    "ars": ("平衡短训 · ARS", "training/rounds.csv"),
    "stairs": ("台阶 · ARS", "training/rounds.csv"),
    "50mm": ("高台阶 · ARS", "training/rounds.csv"),
    "cem": ("动作搜索 · CEM", "cem/rounds.csv"),
    "climb": ("爬升课程 · 差分进化", "climb/rounds.csv"),
    "eval": ("平衡对照", "evaluation/metrics.csv"),
    "confirm": ("独立种子复核", "confirmation/summary.csv"),
    "test": ("台阶测试", "test/summary.csv"),
    "higher": ("高度测试", "higher/summary.csv"),
    "frozen": ("冻结策略评测", "frozen/metrics.csv"),
}
TRAINING = {"base", "ars", "stairs", "50mm", "cem", "climb"}
RUN_NAME = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})_([0-9]{2})([0-9]{2})([0-9]{2})_([a-z0-9]+)(?:_[\w-]+)?")
H10_NAME = re.compile(r"(?i)(?<![a-z0-9])(?:evo[\s_-]*bot[\s_-]*)?h[\s_-]*10(?![a-z0-9])")
RL_NAME = re.compile(r"强化学习|(?<![a-z0-9])(?:rl|mujoco|ars)(?![a-z0-9])", re.I)
LIMIT = "仿真记录只反映对应工况，不能证明已经收敛或可直接上实机。"
FRAMEWORK = ("H10 平衡主线用 MuJoCo 仿真，基于 NumPy 实现 ARS 成对随机搜索，LQR 用于对照。"
             "动作实验还包括 CEM 交叉熵法与爬升课程的差分进化。")


def local_root():
    try:
        if CONFIG.is_symlink() or not CONFIG.is_file() or CONFIG.stat().st_size > 4096:
            return None
        raw = CONFIG.read_text(encoding="utf-8").strip()
        if raw.isprintable() and not raw.startswith(("//", "\\")) and Path(raw).is_absolute():
            return Path(raw)
    except (OSError, ValueError):
        pass
    return None


def query(text):
    op, _, rest = text.strip().partition(" ")
    if op.lower() == "/h10":
        return rest.strip().lower()
    if op.startswith("/") and op != "/check":
        return None
    named = bool(H10_NAME.search(text))
    environment = bool(re.search("环境|依赖|能否运行|能不能运行|安装情况", text))
    if not named and (not environment or not RL_NAME.search(text)
                      or re.search(r"什么是|原理|概念|怎么搭建|如何搭建|如何安装|环境设计|PPO|Isaac|Gymnasium|YOLO", text, re.I)):
        return None
    if re.search(r"不(?:要|需要|用)?(?:读|检查|分析|查|访问|看)|禁止(?:读取|访问|检查)|别查|无需检查", text):
        return "skip"
    if environment:
        return "env"
    for pattern, key in (("框架|什么算法", "framework"), ("列表|有哪些实验", "list"), ("冻结|frozen", "frozen"),
                         ("差分进化|爬升|climb", "climb"), ("cem|交叉熵|跳跃|迈步", "cem"),
                         ("新种子|复核|confirm", "confirm"), ("lqr|对照|平衡评测", "eval"),
                         ("更高|高度测试", "higher"), ("台阶测试", "test"), ("50\\s*(?:mm|毫米)", "50mm"),
                         ("台阶|越障", "stairs"), ("短训|短训练", "ars"), ("最近|最新", "latest"),
                         ("平衡|ars|基线|主线", "base")):
        if re.search(pattern, text, re.I):
            return key
    return ""


@dataclass(frozen=True)
class Table:
    kind: str
    date: str
    file: Path

    @property
    def label(self):
        return f"{self.date} · {TABLES[self.kind][0]}"


def _safe_path(root, part):
    path = root
    for name in Path(part).parts:
        path = path / name
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError
    return path


def _tables(root):
    entries = []

    def add(folder, date, keys):
        for kind in keys:
            file = _safe_path(folder, TABLES[kind][1])
            if file.is_file():
                entries.append(Table(kind, date, file))

    lab = root if root.name == "h10_loop" else _safe_path(root, LAB)
    add(lab, "项目基线", ("base", "eval", "confirm"))
    results = _safe_path(root, "handoff_results")
    if results.is_dir():
        batches = []
        for folder in results.iterdir():
            match = RUN_NAME.fullmatch(folder.name)
            if not match:
                continue
            if len(batches) >= 500:
                raise ValueError
            folder = _safe_path(results, folder.name)
            if folder.is_dir():
                batches.append((folder, match))
        for folder, match in sorted(batches):
            y, m, d, hour, minute, second, task = match.groups()
            date = f"{y}-{m}-{d} {hour}:{minute}:{second}"
            training = task if task in ("stairs", "50mm") else "ars"
            add(folder, date, (training, "cem", "climb", "eval", "confirm", "test", "higher", "frozen"))
    return entries


def _read(file):
    info = file.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
        raise ValueError
    with file.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or b"\x00" in data:
        raise ValueError
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = reader.fieldnames
    if not header or len(header) > 128 or len(set(header)) != len(header) or "" in header:
        raise ValueError
    rows = []
    for row in reader:
        if len(rows) >= 10000 or None in row or None in row.values():
            raise ValueError
        rows.append(row)
    if not rows:
        raise ValueError
    return rows


def _uint(value):
    if not re.fullmatch(r"[0-9]{1,12}", value):
        raise ValueError
    return int(value)


def _ars(rows, kind):
    if kind in ("base", "ars"):
        count, strict = "val_pass", None
    elif kind == "stairs":
        count, strict = "val_crossed", "val_strict"
    else:
        count, strict = "passed", "strict"
    previous = best = None
    for index, row in enumerate(rows):
        n = _uint(row["episodes"])
        quality = _metric("验证质量", row["val_quality"])
        if _uint(row["iteration"]) != index or n <= (previous or 0) or quality is None:
            raise ValueError
        passed = _uint(row[count])
        if strict:
            exact = _uint(row[strict])
            if exact > passed or passed > n - (previous or 0):
                raise ValueError
            status = f"越障 {passed} 次，严格通过 {exact} 次"
        else:
            total = _uint(row["val_n"])
            if not 0 < total <= n or passed > total:
                raise ValueError
            if (index == 0 and (total != n or row["train_mean_score"])) or (index and n - previous <= total):
                raise ValueError
            status = f"验证通过 {passed}/{total}"
        if not index:
            start = quality
        if best is None or quality > best[0]:
            best = quality, index, status
        if "best_round" in row and _uint(row["best_round"]) != best[1]:
            raise ValueError
        previous = n
    result = [f"第 0 轮初始验证质量 {start:.5g}，更新 {index} 轮，累计 {n} 回合（含验证）。",
              f"最佳为第 {best[1]} 轮，验证质量 {best[0]:.5g}，{best[2]}。"]
    if index != best[1]:
        result.append(f"末轮为第 {index} 轮，验证质量 {quality:.5g}，{status}。")
    if quality < best[0]:
        result.append("末轮验证质量较最佳轮回落，建议在独立种子下复核两轮策略。")
    if not strict:
        scores = [_metric("训练分数", row["train_mean_score"]) for row in rows[1:]]
        if None in scores:
            raise ValueError
        if scores:
            result.append(f"训练均分（首次更新 → 末轮）{scores[0]:.5g} → {scores[-1]:.5g}，与验证质量分开比较。")
    return result


def _summarize(table):
    rows = _read(table.file)
    if table.kind in ("cem", "climb"):
        from .h10_search import summarize_cem, summarize_climb
        return (summarize_cem if table.kind == "cem" else summarize_climb)(rows)
    if table.kind in TRAINING:
        return _ars(rows, table.kind)
    from .h10_evaluation import summarize_evaluation
    return summarize_evaluation(rows, table.kind)


def _select(tables, selector):
    if re.fullmatch(r"[1-9][0-9]{0,4}", selector):
        return tables[int(selector) - 1:int(selector)]
    if selector in TABLES:
        return [t for t in tables if t.kind == selector][-1:]
    if selector not in ("", "latest"):
        return []
    training = [t for t in tables if t.kind in TRAINING]
    selected = [t for t in training if t.kind == "base" and not selector]
    if training:
        batch = training[-1].file.parent.parent
        selected.extend(t for t in training if t.file.parent.parent == batch and t not in selected)
    return selected


def inspect(root, selector=""):
    if selector == "env":
        from .rl_environment import inspect as inspect_environment
        return inspect_environment(root)
    if selector == "framework":
        return {"来源": "H10 适配说明", "说明": FRAMEWORK}
    if selector == "help":
        return {"来源": "H10 适配说明", "说明": "用 /h10 查看基线和最近一批训练，/h10 list 查看编号，"
                "/h10 编号 选择记录。指定类型时取该类型最近的表。",
                "记录": ["/h10 env　检查强化学习环境", "/h10 framework　查看框架说明",
                         *[f"/h10 {key}　{definition[0]}" for key, definition in TABLES.items()]]}
    if not root:
        return {"错误": "尚未配置 H10 项目。启动时请用 --h10 指定本机项目根目录。"}
    try:
        if str(root).startswith(("//", "\\")):
            raise ValueError
        root = Path(root)
        test_root = Path(__file__).resolve().parents[1] / "tests"
        if root.is_symlink() or not root.is_dir() or root.resolve().is_relative_to(test_root):
            raise ValueError
        tables = _tables(root)
    except (OSError, ValueError, RuntimeError):
        return {"错误": "无法安全访问 H10 结果目录，请核对路径、权限与链接。"}
    if not tables:
        return {"错误": "未找到 H10 结果表。请检查项目根目录，或等待训练写完 CSV。"}
    if selector == "list":
        return {"来源": "本机 H10 结果目录", "记录": [
            f"`/h10 {i}`　{table.label}" for i, table in enumerate(tables, 1)][-30:]}
    chosen = _select(tables, selector)
    if not chosen:
        return {"错误": "未找到指定的 H10 记录。请用 /h10 list 查看可用编号。"}
    result = {"来源": "本机 H10 仿真结果", "记录": []}
    if not selector:
        result["说明"] = FRAMEWORK
    for table in chosen:
        try:
            lines = _summarize(table)
        except (OSError, csv.Error, ValueError, TypeError, KeyError, IndexError, ArithmeticError):
            result["错误"] = "无法解析指定结果表，请核对列名、数值、轮次或文件是否写完。"
            result["记录"].append((table.label, ["数据无效，未使用其他记录代替。"]))
        else:
            result["记录"].append((table.label, lines))
    return result


def render(result):
    title = "强化学习环境" if result.get("来源") == "本机强化学习环境" else "EvoBot-H10"
    lines = [f"### {title} · 仅本地分析"]
    if "说明" in result:
        lines.append(result["说明"])
    if "错误" in result:
        lines.append(result["错误"])
    records = result.get("记录", ())
    if records and isinstance(records[0], str):
        lines.append("\n".join("- " + value for value in records))
    else:
        for item in records:
            label, details = item
            lines.append("#### " + label)
            lines.append("\n".join("- " + detail for detail in details))
    if records and "仿真结果" in result["来源"]:
        lines.append(LIMIT + " 用 /h10 list 查看记录编号。")
    return "\n\n".join(lines)
