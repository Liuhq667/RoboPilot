import json
from math import isclose, isfinite
from pathlib import Path
import re


DEMO = Path(__file__).resolve().parents[1] / "examples" / "sim2real.json"
UNITS = {"1", "rad", "deg", "rad/s", "deg/s", "m", "mm", "m/s", "m/s^2", "N", "N*m", "A", "V", "rpm"}
VECTORS = {"observation": "观测", "action": "动作"}
PARAMETERS = {
    "period_ms": ("控制周期", " ms", "period_pct", "核对仿真步长与策略降采样倍数。"),
    "mass_kg": ("质量", " kg", "mass_pct", "核对负载、配重和模型惯性参数。"),
    "friction": ("摩擦系数", "", "friction_abs", "复查接触材料和摩擦系数测量口径。"),
    "gyro_bias_rad_s": ("陀螺仪零偏", " rad/s", "gyro_bias_rad_s", "复查同轴静止数据和偏置补偿。"),
}
RATES = {
    "falls": ("跌倒率", "fall_increase_pp", "上升", "按场景复查失稳前的观测和时序。"),
    "successes": ("任务成功率", "success_drop_pp", "下降", "分任务对照失败回合的终止条件。"),
}
LIMITS = {key for _, _, key, _ in PARAMETERS.values()} | {key for _, key, _, _ in RATES.values()}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _number(value, low=0, high=1e9):
    if type(value) not in (int, float) or not isfinite(value) or not low <= value <= high:
        raise ValueError


def _vector(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 256:
        raise ValueError
    vector = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {"name", "unit", "scale"}:
            raise ValueError
        name, unit, scale = item["name"], item["unit"], item["scale"]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", name) or name in vector or unit not in UNITS:
            raise ValueError
        _number(scale, -1e9)
        if abs(scale) < 1e-9:
            raise ValueError
        vector[name] = (unit, scale)
    return vector


def _validate(side):
    allowed = VECTORS.keys() | PARAMETERS.keys() | RATES.keys() | {"latency_p99_ms", "episodes"}
    if not isinstance(side, dict) or side.keys() - allowed:
        raise ValueError
    for key, value in side.items():
        if key in VECTORS:
            side[key] = _vector(value)
        elif key in RATES or key == "episodes":
            if type(value) is not int:
                raise ValueError
            _number(value, 1 if key == "episodes" else 0, 10**9 if key == "episodes" else side["episodes"])
        else:
            low = -1e9 if key == "gyro_bias_rad_s" else 1e-9 if key in ("mass_kg", "period_ms") else 0
            _number(value, low)
    return side


def _interface(label, sim, real, rows, urgent):
    rows.append(f"{label}维度 {len(sim)} → {len(real)}。")
    if len(sim) != len(real):
        urgent.append(f"{label}维度不一致，核对展开方式与历史帧堆叠。")
    if sim.keys() != real.keys():
        urgent.append(f"{label}字段缺少 {len(sim.keys() - real.keys())} 项，新增 {len(real.keys() - sim.keys())} 项。核对映射表。")
    elif list(sim) != list(real):
        pos = next(i for i, (a, b) in enumerate(zip(sim, real), 1) if a != b)
        target = list(real).index(list(sim)[pos-1]) + 1
        urgent.append(f"{label}顺序不一致，仿真第 {pos} 项对应目标端第 {target} 项。按同名通道核对索引。")
    for idx, field, advice in ((0, "单位", "检查换算"), (1, "尺度", "检查归一化和正负方向")):
        changes = [i for i, key in enumerate(sim, 1) if key in real and sim[key][idx] != real[key][idx]]
        if changes:
            key = list(sim)[changes[0] - 1]
            a, b = sim[key][idx], real[key][idx]
            urgent.append(f"{label}{field}不一致共 {len(changes)} 项，首处为仿真第 {changes[0]} 项"
                          f"（{a} → {b}）。{advice}。")


def _review(delta, limit, summary, unit, label, advice, rows, issues, missing):
    if limit is None:
        missing.append(label + "阈值")
        rows.append(summary)
        return
    rows.append(f"{summary}复核阈值 {limit:g}{unit}。")
    if delta > limit and not isclose(delta, limit, rel_tol=1e-12):
        issues.append(f"{label}超阈值。{advice}")


def _compare(sim, real, limits, comparable, source):
    rows, urgent, issues, missing = [], [], [], []
    for key, label in VECTORS.items():
        if key in sim and key in real:
            _interface(label, sim[key], real[key], rows, urgent)
        else:
            missing.append(label + "双侧接口")
    for key, (label, unit, setting, advice) in PARAMETERS.items():
        if key not in sim or key not in real:
            missing.append(label + "双侧读数")
            continue
        a, b = sim[key], real[key]
        relative = setting.endswith("_pct")
        delta = abs(b - a) * (100 / a if relative else 1)
        gap_unit = "%" if relative else unit
        row = f"{label} {a:g}{unit} → {b:g}{unit}，差异 {delta:.5g}{gap_unit}。"
        _review(delta, limits.get(setting), row, gap_unit, label + "差异", advice, rows, issues, missing)
    for label, side in (("仿真端", sim), ("目标端", real)):
        if "latency_p99_ms" not in side or "period_ms" not in side:
            missing.append(label + "延迟与周期配对数据")
            continue
        latency, period = side["latency_p99_ms"], side["period_ms"]
        rows.append(f"{label} · 端到端延迟 P99 为 {latency:g} ms，周期 {period:g} ms，余量 {period-latency:g} ms。")
        if latency >= period:
            urgent.append(f"{label}的端到端延迟 P99 已达或超过控制周期。分段核对采集、推理与通信耗时。")
    for key, (label, setting, direction, advice) in RATES.items():
        if key not in sim or key not in real:
            missing.append(label + "双侧统计")
            continue
        a, b = sim[key] / sim["episodes"], real[key] / real["episodes"]
        counts = f"仿真 {sim[key]}/{sim['episodes']}，目标端 {real[key]}/{real['episodes']}"
        if not comparable:
            rows.append(f"{label} · {counts}，评估口径未确认一致，不计算差值。")
            missing.append(label + "同口径确认")
            continue
        delta = (b - a) * 100
        row = f"{label} {a:.1%} → {b:.1%}（{counts}），变化 {delta:+.3g} 个百分点。"
        adverse = delta if key == "falls" else -delta
        _review(adverse, limits.get(setting), row, " 个百分点", label + direction + "幅度",
                advice, rows, issues, missing)
    state = "优先复核" if urgent else "建议复核" if issues else "证据不足" if missing else "已检项未触发规则"
    return {"来源": source, "状态": state, "指标": rows, "未提供": missing,
            "待复核": ["优先 · " + item for item in urgent] + ["建议 · " + item for item in issues],
            "限制": "仅比较摘要，差异不能证明因果。未连接硬件或运行策略，不能据此批准真机部署。"}


def inspect_sim2real(path=None):
    source = "Sim2Real 合成样例" if path is None else "本地 Sim2Real 摘要"
    try:
        file = DEMO if path is None else Path(path)
        if (file.suffix.lower() != ".json" or str(file).startswith(("\\\\", "//"))
                or file.is_symlink() or not file.is_file()):
            raise ValueError
        with file.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        fields = {"schema_version", "synthetic", "sim", "real", "thresholds", "same_protocol"}
        if (not isinstance(data, dict) or data.keys() - fields
                or type(data["schema_version"]) is not int or data["schema_version"] != 1
                or type(data["synthetic"]) is not bool or type(data.get("same_protocol", False)) is not bool):
            raise ValueError
        sim, real = _validate(data.get("sim", {})), _validate(data.get("real", {}))
        limits = data.get("thresholds", {})
        if not (sim or real) or not isinstance(limits, dict) or limits.keys() - LIMITS:
            raise ValueError
        for key, value in limits.items():
            _number(value, high=100 if key.endswith("_pp") else 1e9)
        if data["synthetic"] or file.resolve() == DEMO:
            source = "Sim2Real 合成样例"
        return _compare(sim, real, limits, data.get("same_protocol", False), source)
    except (OSError, KeyError, ValueError, RecursionError, TypeError, OverflowError):
        return {"来源": source, "错误": "无法解析 Sim2Real 摘要，请对照 examples/sim2real.json 检查字段、单位、数值与 64 KiB 上限。"}
