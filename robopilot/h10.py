import csv
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
import re
import tomllib

from .adapters import Adapter
from .metrics import _metric
from .privacy import read_local


CONFIG = Path(__file__).resolve().parents[1] / ".robopilot" / "h10.local"
LABEL = "本地检查 H10 仿真记录"
MAX_BYTES = 2 * 1024 * 1024
DEFAULT_LAYOUT = Path(__file__).with_name("experiment_layout.toml")
LOCAL_LAYOUT = CONFIG.with_name("experiment_layout.toml")
TRAINING = {"base", "rounds", "ars", "stairs", "50mm", "cem", "climb"}
EVALUATION = {"eval", "confirm", "test", "higher", "frozen"}
RUN_NAME = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})_([0-9]{2})([0-9]{2})([0-9]{2})_([a-z0-9]+)(?:_[\w-]+)?")
H10_NAME = re.compile(r"(?i)(?<![a-z0-9])(?:evo[\s_-]*bot[\s_-]*)?h[\s_-]*10(?![a-z0-9])")
LIMIT = "仿真记录只反映对应工况，不能证明已经收敛或可直接上实机。"


def local_root():
    try:
        raw = read_local(CONFIG, 4096, ".local").decode("utf-8").strip()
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
    if not H10_NAME.search(text):
        return None
    if re.search(r"(?:不(?:要|需要|用)?|禁止|别|无需)(?:再|去|帮我|自动|直接|擅自)*"
                 r"(?:读|检查|分析|查|访问|看|打开|加载|扫描|采集|获取|调用|使用)", text):
        return "skip"
    if re.search(r"(?:不要|禁止|别|无需|不用).{0,32}(?:上传|分享|发送|外发)", text):
        return "skip"
    if re.search("什么是|介绍|原理|概念|如何(?:使用|训练|查看|配置|开始)|怎么用", text):
        return "info"
    if re.search("环境|依赖|能否运行|安装情况", text):
        return "env"
    if re.search("框架|算法|训练入口|训练方式|源码|技术栈|framework|algorithm", text, re.I):
        return "framework"
    if "是什么" in text:
        return "info"
    if not re.search("训练|结果|记录|实验|验证|评测|搜索|对照|复核|曲线|列表|测试", text):
        return "info"
    for pattern, key in (("列表|有哪些实验", "list"), ("冻结|frozen", "frozen"),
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
    batch: Path
    title: str

    @property
    def label(self):
        return f"{self.date} · {self.title}"


def _layout():
    path = LOCAL_LAYOUT if LOCAL_LAYOUT.exists() or LOCAL_LAYOUT.is_symlink() else DEFAULT_LAYOUT
    data = tomllib.loads(read_local(path, 16 * 1024, ".toml").decode("utf-8"))
    tables = data["tables"]
    if not isinstance(tables, dict) or not tables.keys() <= TRAINING | EVALUATION:
        raise ValueError
    for group in ("baseline_tables", "batch_tables"):
        keys = data[group]
        if not isinstance(keys, list) or len(keys) != len(set(keys)) or not set(keys) <= tables.keys():
            raise ValueError
    tags = data["batch_types"]
    if not isinstance(tags, dict) or not set(tags.values()) <= (TRAINING & tables.keys()):
        raise ValueError
    for key in ("baseline", "batches"):
        _validate_relative(data[key])
    for entry in tables.values():
        if not isinstance(entry, list) or len(entry) != 2:
            raise ValueError
        title, name = entry
        if not isinstance(title, str) or not re.fullmatch(r"[\w ·-]{1,40}", title):
            raise ValueError
        _validate_relative(name)
        if not name.endswith(".csv"):
            raise ValueError
    return data


def _validate_relative(name):
    if not isinstance(name, str) or len(name) > 300 or not all(
            re.fullmatch(r"[\w-][\w. -]{0,79}", part) for part in name.split("/")):
        raise ValueError


def _safe_path(root, part):
    path = root
    for name in Path(part).parts:
        path = path / name
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError
    return path


def _tables(root, layout):
    entries = []

    def add(folder, date, keys):
        for kind in dict.fromkeys(keys):
            title, relative = layout["tables"][kind]
            file = _safe_path(folder, relative)
            if file.is_file():
                entries.append(Table(kind, date, file, folder, title))

    baseline = layout["baseline"]
    lab = root if root.name == Path(baseline).name else _safe_path(root, baseline)
    add(lab, "项目基线", layout["baseline_tables"])
    results = _safe_path(root, layout["batches"])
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
            kind = layout["batch_types"].get(task, "rounds")
            keys = [kind] if kind in layout["tables"] else []
            add(folder, date, keys + layout["batch_tables"])
    return entries


def _read(file):
    data = read_local(file, MAX_BYTES, ".csv")
    if b"\x00" in data:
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


def _rounds(rows, kind):
    if kind in ("base", "rounds", "ars"):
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
        return _rounds(rows, table.kind)
    from .h10_evaluation import summarize_evaluation
    return summarize_evaluation(rows, table.kind)


def _select(tables, selector):
    if re.fullmatch(r"[1-9][0-9]{0,4}", selector):
        return tables[int(selector) - 1:int(selector)]
    if selector in TRAINING | EVALUATION:
        return [t for t in tables if t.kind == selector][-1:]
    if selector not in ("", "latest"):
        return []
    training = [t for t in tables if t.kind in TRAINING]
    selected = [t for t in training if t.kind == "base" and not selector]
    if training:
        batch = training[-1].batch
        selected.extend(t for t in training if t.batch == batch and t not in selected)
    return selected


def inspect(root, selector=""):
    try:
        layout = _layout()
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, RecursionError):
        return {"错误": "实验目录配置无效，请核对 experiment_layout.toml。未读取结果表。"}
    if selector == "help":
        return {"来源": "H10 适配说明", "说明": "用 /h10 查看基线和最近一批训练，/h10 list 查看编号，"
                "/h10 编号 选择记录。指定类型时取该类型最近的表。",
                "记录": ["/h10 env　检查强化学习环境", "/h10 framework　从项目源码识别框架",
                         *[f"/h10 {key}　{definition[0]}" for key, definition in layout["tables"].items()]]}
    if not root:
        return {"错误": "尚未配置 H10 项目。启动时请用 --h10 指定本机项目根目录。"}
    try:
        if str(root).startswith(("//", "\\")):
            raise ValueError
        root = Path(root)
        test_root = Path(__file__).resolve().parents[1] / "tests"
        if root.resolve() != root.absolute() or not root.is_dir() or root.resolve().is_relative_to(test_root):
            raise ValueError
        tables = _tables(root, layout)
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
    lines = ["### EvoBot-H10 · 仅本地分析"]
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


ADAPTER = Adapter(
    "h10", "EvoBot-H10", LABEL, "- H10 实验记录　/h10　/h10 list　/h10 编号，仅在本地检查",
    "EvoBot-H10 项目根目录，使用 /h10 仅在本地分析结果表",
    query, lambda root, selector: inspect(root, selector), render, lambda: local_root(),
    {"skip": "本题未读取 H10 实验数据，未发送在线请求。",
     "info": "未读取实验记录，未联网。用 /project 加目录检查源码，或用 /h10 help 查看本地实验命令。"})
