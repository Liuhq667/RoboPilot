import csv
from io import StringIO
from math import isfinite
from pathlib import Path
import re
from statistics import fmean


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 50000
LOSSES = ("box", "cls", "dfl", "obj")
YOLO = {
    "mAP50-95": ("metrics/map50-95(b)", "metrics/map50-95", "metrics/map_0.5:0.95"),
    "mAP50": ("metrics/map50(b)", "metrics/map50", "metrics/map_0.5"),
    "精确率": ("metrics/precision(b)", "metrics/precision"),
    "召回率": ("metrics/recall(b)", "metrics/recall"),
    **{f"{label} {loss} 损失": (f"{stage}/{loss}_loss",)
       for loss in LOSSES for stage, label in (("train", "训练"), ("val", "验证"))},
}
PPO = {
    "采样回报": ("rollout/ep_rew_mean", "ep_rew_mean"),
    "评估回报": ("eval/mean_reward", "eval/mean_return"),
    "回报": ("mean_reward", "mean_return"),
    "评估跌倒率": ("eval/fall_rate",),
    "采样跌倒率": ("rollout/fall_rate",),
    "跌倒率": ("fall_rate",),
    "近似 KL": ("train/approx_kl", "approx_kl"),
    "熵损失": ("train/entropy_loss", "entropy_loss"),
    "价值损失": ("train/value_loss", "value_loss"),
    "解释方差": ("train/explained_variance", "explained_variance"),
    "裁剪比例": ("train/clip_fraction", "clip_fraction"),
}
RATIOS = {"mAP50-95", "mAP50", "精确率", "召回率", "评估跌倒率", "采样跌倒率", "跌倒率", "裁剪比例"}
AXES = {
    "ppo": ("time/total_timesteps", "total_timesteps", "timesteps", "global_step", "step", "iteration"),
    "yolo": ("epoch", "step"),
}


def _columns(header, schema):
    result = {}
    for label, names in schema.items():
        matches = [header.index(name) for name in names if name in header]
        if len(matches) > 1:
            raise ValueError
        if matches:
            result[label] = matches[0]
    return result


def _metric(label, raw):
    if len(raw) > 64 or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", raw):
        return None
    value = float(raw)
    if not isfinite(value) or abs(value) > 1e12:
        return None
    if label in RATIOS and not 0 <= value <= 1:
        return None
    if value < 0 and (label == "近似 KL" or label.endswith("损失") and label != "熵损失"):
        return None
    if label == "解释方差" and value > 1:
        return None
    return value


def _window(values):
    size = min(5, len(values) // 2)
    return size, fmean(values[:size]), fmean(values[-size:])


def _summary(label, points, axis):
    values = list(points.values())
    spec = ".1%" if label in RATIOS else ".5g"
    text = f"{label} · {len(values)} 点，末个有效值 {values[-1]:{spec}}"
    if len(values) > 1:
        n, first, last = _window(values)
        text += f"，首末各 {n} 点均值 {first:{spec}} → {last:{spec}}"
    else:
        text += "，趋势未知"
    if label.startswith("mAP"):
        best = max(points, key=points.get)
        text += f"，最高 {points[best]:{spec}}（{axis} {best}）"
    return text


def _aligned(data, left, right):
    pairs = [(value, data[right][step]) for step, value in data[left].items() if step in data[right]]
    if len(pairs) < 4:
        return None
    return tuple(_window(column) for column in zip(*pairs))


def _increased(before, after, spec=".5g"):
    return after > before and format(before, spec) != format(after, spec)


def _review_yolo(data, issues, missing):
    compared, divergent = [], []
    for loss in LOSSES:
        pair = _aligned(data, f"训练 {loss} 损失", f"验证 {loss} 损失")
        if pair:
            compared.append(loss)
            (_, a, b), (_, c, d) = pair
            if _increased(b, a) and _increased(c, d):
                divergent.append(loss)
    if divergent:
        issues.append("、".join(divergent) + " 的训练损失下降而验证损失上升，有过拟合迹象。"
                      "请复核数据划分、标签质量及固定验证集上的 mAP。")
    if not compared:
        missing.append("缺少至少 4 个对齐的同类训练与验证损失点，泛化趋势未知。")
    if not data["mAP50-95"]:
        missing.append("缺少 mAP50-95。")


def _review_ppo(data, issues, missing):
    for fall, reward in (("评估跌倒率", "评估回报"), ("采样跌倒率", "采样回报"), ("跌倒率", "回报")):
        if not data[fall]:
            continue
        if not data[reward]:
            missing.append(f"{fall}与{reward}口径未对齐或回报列不可用。不同来源的指标仅并列展示，不能归因。")
            continue
        pair = _aligned(data, reward, fall)
        if pair is None:
            missing.append(f"{reward}与{fall}未对齐或有效记录不足 4 对，无法判断两者的关联。")
            continue
        (size, a, b), (_, c, d) = pair
        if _increased(c, d, ".1%"):
            alert = "回报上升但跌倒率也上升" if _increased(a, b) else "跌倒率上升"
            issues.append(f"{alert}。按共同记录首末各 {size} 点，{reward} {a:.5g} → {b:.5g}，"
                          f"{fall} {c:.1%} → {d:.1%}。核对采样与评估场景、奖励分项及终止条件。")
    if not (data["评估跌倒率"] or data["采样跌倒率"] or data["跌倒率"]):
        missing.append("缺少有效跌倒率，不能仅凭回报推断稳定性。")


def _analyze(raw, source, kind):
    reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    header = [s.strip().lower() for s in next(reader)]
    if not 1 <= len(header) <= 512 or len(header) != len(set(header)) or b"\x00" in raw:
        raise ValueError
    yolo, ppo = _columns(header, YOLO), _columns(header, PPO)
    if bool(yolo) == bool(ppo):
        return {"来源": source, "错误": "未能唯一识别 YOLO 或 PPO 曲线，请核对列名并分开导出。"}
    found, schema, columns = ("yolo", YOLO, yolo) if yolo else ("ppo", PPO, ppo)
    if kind not in ("auto", found):
        return {"来源": source, "错误": f"文件识别为 {found.upper()}，与要求的曲线类型不同。"}
    axis = next((x for x in AXES[found] if x in header), None)
    index = header.index(axis) if axis else None
    axis = axis or "记录序号"
    data = {label: {} for label in schema}
    invalid = {}
    count = 0
    start = end = None
    for row in reader:
        if not row:
            continue
        count += 1
        if count > MAX_ROWS or len(row) != len(header):
            raise ValueError
        step = row[index].strip() if index is not None else str(count)
        if not re.fullmatch(r"[0-9]{1,15}(?:\.0+)?", step):
            raise ValueError
        point = int(step.split(".")[0])
        if end is not None and point <= end:
            return {"来源": source, "错误": "横轴重复或回退。请先分离不同训练运行，再按步数递增导出。"}
        if start is None:
            start = point
        end = point
        for label, col in columns.items():
            value = row[col].strip()
            if not value:
                continue
            number = _metric(label, value)
            if number is None:
                invalid.setdefault(label, [0, point])[0] += 1
            else:
                data[label][point] = number
    if not count:
        raise ValueError
    issues, missing, summaries = [], [], []
    if index is None:
        missing.append("没有 epoch 或步数列，按文件顺序比较。")
    for label in columns:
        if label in invalid:
            bad, first = invalid[label]
            issues.append(f"{label} 有 {bad} 个异常值（非有限、非数字或越界），首次在 {axis} {first}。"
                          "该列不参与联合判断。")
        if data[label]:
            summaries.append(_summary(label, data[label], axis))
        else:
            missing.append(f"{label} 无有效记录。")
        if label in invalid:
            data[label].clear()
    if found == "yolo":
        _review_yolo(data, issues, missing)
    else:
        _review_ppo(data, issues, missing)
    return {"来源": source, "类型": found.upper(), "记录数": count, "横轴": f"{axis} {start} → {end}",
            "指标": summaries, "待复核": issues, "未提供": missing,
            "限制": "只分析已记录的有效值，均值按记录等权。趋势不能证明因果或批准真机部署。"}


def inspect_metrics(path=None, *, kind="auto"):
    source = "训练曲线模拟样例" if path is None else "本地训练曲线"
    try:
        if kind not in ("auto", "ppo", "yolo"):
            raise ValueError
        file = Path(path) if path is not None else EXAMPLES / ("yolo.csv" if kind == "yolo" else "ppo.csv")
        if (file.suffix.lower() != ".csv" or str(file).startswith(("\\\\", "//"))
                or file.is_symlink() or not file.is_file()):
            raise ValueError
        if file.resolve() in (EXAMPLES / "yolo.csv", EXAMPLES / "ppo.csv"):
            source = "训练曲线模拟样例"
        with file.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError
        return _analyze(raw, source, kind)
    except (OSError, ValueError, csv.Error, OverflowError, TypeError, StopIteration, RuntimeError):
        return {"来源": source, "错误": "无法解析训练曲线。请核对本机 UTF-8 CSV、列数和步数，限 8 MiB、5 万行。"}
