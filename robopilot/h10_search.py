import re

from .metrics import _metric


MOTIONS = {"jump": "跳跃", "step": "迈步"}


def _count(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}", value):
        raise ValueError
    return int(value)


def _score(value):
    number = _metric("验证均分", value) if isinstance(value, str) else None
    if number is None:
        raise ValueError
    return number


def _groups(rows, group, axis):
    if not rows:
        raise ValueError
    groups = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError
        key = row.get(group)
        if group == "kind":
            if not isinstance(key, str) or key not in MOTIONS:
                raise ValueError
        else:
            key = _count(key)
        series = groups.setdefault(key, [])
        if _count(row.get(axis)) != len(series):
            raise ValueError
        series.append(row)
    return groups.items()


def summarize_cem(rows: list[dict[str, str]]) -> list[str]:
    lines = []
    for kind, series in _groups(rows, "kind", "round"):
        peak = None
        for index, row in enumerate(series):
            score = _score(row.get("mean_val"))
            if peak is None or score > peak:
                peak, best = score, index
            if _count(row.get("best_iter")) != best or _score(row.get("best_mean")) != peak:
                raise ValueError
        note = "，趋势未知" if not index else ""
        lines.append(f"CEM {MOTIONS[kind]}（{kind}）已记录 {len(series)} 轮，最高验证均分 {peak:.6g}"
                     f"（轮次 {best}），末轮（轮次 {index}）验证均分 {score:.6g}{note}。")
    return lines


def _passes(row):
    passed = _count(row.get("passed"))
    strict = _count(row.get("strict"))
    if strict > passed:
        raise ValueError
    if "edges" in row:
        raw = row["edges"]
        if not isinstance(raw, str) or not re.fullmatch(r"\[[0-9]+(?:, *[0-9]+)*\]", raw):
            raise ValueError
        if passed > raw.count(",") + 1:
            raise ValueError
    return passed, strict


def summarize_climb(rows: list[dict[str, str]]) -> list[str]:
    lines = []
    for height, series in _groups(rows, "h_mm", "generation"):
        peak = None
        for index, row in enumerate(series):
            score = _score(row.get("mean_val"))
            selected = _count(row.get("best_gen"))
            passed, strict = _passes(row)
            if peak is None or score > peak:
                peak, best = score, index
            if selected != best and not (selected == index == len(series) - 1 and strict):
                raise ValueError
        note = "，趋势未知" if not index else ""
        lines.append(f"攀爬差分进化 {height} mm 已记录 {len(series)} 代，最高验证均分 {peak:.6g}"
                     f"（第 {best} 代），选定第 {selected} 代，末代（第 {index} 代）验证均分 {score:.6g}，"
                     f"通过 {passed} 次，其中严格通过 {strict} 次{note}。")
    return lines
