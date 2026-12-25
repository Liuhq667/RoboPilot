import json
from math import isfinite
from pathlib import Path
import re


DEMO = Path(__file__).resolve().parents[1] / "examples" / "training.json"


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError
    return dict(pairs)


def _number(x, *, integer=False, minimum=-1e12):
    if (type(x) not in (int, float) or (integer and type(x) is not int)
            or not isfinite(x) or not minimum <= x <= 1e12):
        raise ValueError
    return x


def _series(values, **bounds):
    if not isinstance(values, list) or not 2 <= len(values) <= 512:
        raise ValueError
    return [_number(v, **bounds) for v in values]


def _ids(items):
    if (not isinstance(items, list) or not items or
            not all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", i) for i in items)):
        raise ValueError
    return set(items)


def _rl(part, issues):
    if set(part) != {"mean_return", "episodes", "falls"}:
        raise ValueError
    returns = _series(part["mean_return"])
    episodes = _series(part["episodes"], integer=True, minimum=1)
    falls = _series(part["falls"], integer=True, minimum=0)
    rates = [f / n for f, n in zip(falls, episodes, strict=True)]
    if max(rates) > 1 or len(rates) != len(returns):
        raise ValueError
    if rates[-1] > rates[0]:
        issues.append("跌倒率上升。核对地形难度和终止条件，在相同评估集上复测。")
    return [f"强化学习 · 平均回报 {returns[0]:g} → {returns[-1]:g}，"
            f"跌倒率 {rates[0]:.1%} → {rates[-1]:.1%}（首末窗口分别为 {episodes[0]}、{episodes[-1]} 回合）。"]


def _il(part, issues):
    if set(part) != {"train_loss", "val_loss", "train_episodes", "val_episodes"}:
        raise ValueError
    train = _series(part["train_loss"], minimum=0)
    val = _series(part["val_loss"], minimum=0)
    if len(train) != len(val):
        raise ValueError
    overlap = len(_ids(part["train_episodes"]) & _ids(part["val_episodes"]))
    if overlap:
        issues.append(f"有 {overlap} 个示教回合同时出现在训练集和验证集。按完整回合重划后再评估。")
    if train[-1] < train[-2] and val[-1] > val[-2]:
        issues.append("末两次训练损失下降、验证损失上升。需复核泛化，单次波动不能证明过拟合。")
    return [f"模仿学习 · 最后两次训练损失 {train[-2]:g} → {train[-1]:g}，"
            f"验证损失 {val[-2]:g} → {val[-1]:g}，交叉回合数 {overlap}。"]


def _policy(part, issues):
    if set(part) != {"trained_obs_dim", "runtime_obs_dim", "trained_action_dim",
                     "runtime_action_dim", "inference_p99_ms", "policy_period_ms"}:
        raise ValueError
    rows = []
    for key, label in (("obs", "观测"), ("action", "动作")):
        expected = _number(part[f"trained_{key}_dim"], integer=True, minimum=1)
        actual = _number(part[f"runtime_{key}_dim"], integer=True, minimum=1)
        rows.append(f"{label}维度 · 训练 {expected}，运行端 {actual}。")
        if expected != actual:
            issues.append(f"{label}维度不匹配。先在仿真核对字段顺序、单位和归一化。")
    latency = _number(part["inference_p99_ms"], minimum=0)
    period = _number(part["policy_period_ms"], minimum=0)
    if period == 0:
        raise ValueError
    rows.append(f"推理延迟 P99 为 {latency:g} ms，策略周期 {period:g} ms。")
    if latency >= period:
        issues.append("推理 P99 已达到或超过策略周期，需测量含预处理与通信的端到端延迟。")
    return rows


def inspect_training_run(path=None):
    source = "训练模拟样例" if path is None else "本地训练摘要"
    try:
        file = DEMO if path is None else Path(path)
        if (file.suffix.lower() != ".json" or str(file).startswith(("\\\\", "//"))
                or file.is_symlink() or not file.is_file()):
            raise ValueError
        if file.resolve() in (DEMO, DEMO.with_name("training_comparison.json")):
            source = "训练模拟样例"
        with file.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        checks = {"rl": _rl, "il": _il, "policy": _policy}
        if not isinstance(data, dict) or not data or data.keys() - checks.keys():
            raise ValueError
        rows, issues = [], []
        for name, evaluate in checks.items():
            if name in data:
                rows.extend(evaluate(data[name], issues))
        return {"来源": source, "指标": rows, "待复核": issues,
                "未提供": sorted(checks.keys() - data.keys()),
                "限制": "只核对摘要，未训练、未运行策略，不能据此批准真机部署。"}
    except (OSError, ValueError, RecursionError, TypeError, OverflowError):
        return {"来源": source, "错误": "无法解析训练摘要，请对照 examples/training.json 检查字段、数值和 64 KiB 上限。"}
