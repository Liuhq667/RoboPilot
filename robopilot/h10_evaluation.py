from collections import defaultdict
import math
import re


_SCHEMAS = {
    "balance": "method group condition seed ok",
    "confirm": "method condition n passed",
    "motion": "method mode h_mm seed passed strict",
    "stairs": "panel method mode h_mm edge_error_mm n crossed strict",
    "step": "policy n first passed strict",
    "higher": "task mm n all_edges passed strict",
}
_METHODS = {"ARS": "ARS", "LQR": "LQR", "START": "START"}
_GROUPS = {"normal": "常规", "stress": "压力", "negative": "负对照通过"}
_CONDITIONS = {"nominal": "标称", "bias": "传感器偏置", "coarse": "粗分辨率", "mixed": "混合扰动",
               "lag10": "短延迟", "lag20": "长延迟", "wheel10": "轮侧延迟"}
_COUNTS = {"ok", "n", "first", "passed", "strict", "all_edges", "crossed"}
_PASSED = {"balance": "ok", "stairs": "crossed"}
_PANEL = {"paired": "配对", "height": "高度", "position": "边沿位置", "flight": "连续台阶"}
_POLICY = {"plain": "无踢动", "initial": "初始", "best": "入选", "final": "末轮"}
_MODE = {"up": "上台阶", "down": "下台阶", "stairs": "连续台阶", "curb": "路缘"}
_TASK = {"up": "上台阶", "curb": "路缘", "flight_up": "连续上行", "flight_down": "连续下行"}
_MOTION = {"jump": "跳跃", "step": "迈步", "old": "旧策略"}
_STEP = {"initial": "初始", "old": "旧策略", "selected": "入选"}
_INTEGERS = set("seed n first passed strict all_edges crossed steps steps_L steps_R lost_packets".split())
_RATIOS = set("""wheel_sat servo_sat wheel_sat_fraction servo_sat_fraction mean_wheel_sat mean_servo_sat
                 max_wheel_sat max_servo_sat""".split())
_OPTIONAL = set("recovery_s first_touch_s tail_x_mm tail_pitch_deg tail_speed tail_rate tail_z_error_mm max_tail_x_mm".split())
_SIGNED = set("h_mm edge_error_mm score total_return end_x_mm end_x_m end_z_m max_com_mm quality base_quality".split())
_METRICS = set("""mm duration_s peak_abs_pitch_deg peak_abs_x_mm peak_roll_deg rmse_pitch_deg rmse_x_mm
    rmse_v_m_s peak_wheel_A peak_joint_Nm max_age_ms tail_pitchrate mean_peak_x_mm max_tail_rate_rad_s
    peak_l_mm peak_r_mm lead_l_mm lead_r_mm free_l_ms free_r_ms free_both_ms air_lift_mm support_l_mm
    support_r_mm near_l_mm near_r_mm dist_l_mm dist_r_mm peak_yaw_deg progress_mm peak_both_mm sustained_mm
    base_rise_mm peak_pitch_deg max_track_mm peak_leg_Nm max_pitch mean_peak_both_mm mean_sustained_mm
    mean_duration_s mean_peak_pitch_deg peak_deg""".split())
_NUMBERS = _RATIOS | _OPTIONAL | _SIGNED | _METRICS


def _parse(row, kind):
    result = {}
    for key, value in row.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError
        if key == "ok" or (kind == "motion" and key in ("passed", "strict")):
            if value not in ("True", "False"):
                raise ValueError
            result[key] = int(value == "True")
        elif key in _INTEGERS:
            if not re.fullmatch(r"[0-9]{1,12}", value):
                raise ValueError
            result[key] = int(value)
        elif key in _NUMBERS:
            if not value and key in _OPTIONAL:
                continue
            if len(value) > 48 or not re.fullmatch(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
                raise ValueError
            number = float(value)
            low = -1e12 if key in _SIGNED else 0
            if not math.isfinite(number) or not low <= number <= (1 if key in _RATIOS else 1e12):
                raise ValueError
            result[key] = number
        else:
            result[key] = value
    if "condition" in result and not result["condition"].strip():
        raise ValueError
    return result


def _group(kind, r):
    if kind == "balance":
        return "平衡留出 · " + _METHODS[r["method"]], _GROUPS[r["group"]], (r["condition"], r["seed"])
    if kind == "confirm":
        return "平衡复核 · " + _METHODS[r["method"]], "", r["condition"]
    if kind == "motion":
        title = "冻结越障 · " + _MOTION[r["method"]] + " · " + _MODE[r["mode"]]
        return title, r["h_mm"], (r["seed"], r.get("edge_error_mm", 0))
    if kind == "stairs":
        title = "越障留出 · " + _PANEL[r["panel"]] + " · " + _POLICY[r["method"]]
        return title, _MODE[r["mode"]], (r["h_mm"], r["edge_error_mm"])
    if kind == "step":
        return "越障留出 · " + _STEP[r["policy"]], "", None
    return "冻结越障 · 加高复测 · " + _TASK[r["task"]], "", r["mm"]


def _summarize(kind, label, cases):
    n = sum(r.get("n", 1) for r in cases)
    passed = sum(r[_PASSED.get(kind, "passed")] for r in cases)
    if kind == "balance":
        return f"{label} {passed}/{n}"
    if kind == "confirm":
        summary = f"{len(cases)} 种工况共通过 {passed}/{n}"
        worst = min(cases, key=lambda r: r["passed"] / r["n"])
        condition = _CONDITIONS.get(worst["condition"])
        if condition and passed < n and len(cases) > 1:
            summary += f"，最低通过率工况之一为{condition}（{worst['passed']}/{worst['n']}）"
        return summary
    strict = sum(r["strict"] for r in cases)
    prefix = ""
    if kind == "motion":
        prefix = f"{label:g} mm，"
    elif kind == "stairs":
        prefix = label + "，"
    elif kind == "step":
        prefix = f"首级 {sum(r['first'] for r in cases)}/{n}，"
    elif kind == "higher":
        heights = [r["mm"] for r in cases]
        prefix = f"{min(heights):g}–{max(heights):g} mm，全部边沿 {sum(r['all_edges'] for r in cases)}/{n}，"
    return f"{prefix}宽松 {passed}/{n}，严格 {strict}/{n}"


def summarize_evaluation(rows, table=None):
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise ValueError
    keys = rows[0].keys()
    kinds = [kind for kind, schema in _SCHEMAS.items() if set(schema.split()) <= keys]
    if len(kinds) != 1 or (keys & _COUNTS) - set(_SCHEMAS[kinds[0]].split()):
        raise ValueError
    kind = kinds[0]
    expected = {"eval": ("balance",), "confirm": ("confirm",), "frozen": ("motion",),
                "test": ("stairs", "step"), "higher": ("higher",)}
    if table is not None and kind not in expected.get(table, ()):
        raise ValueError
    grouped = defaultdict(lambda: defaultdict(list))
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != keys:
            raise ValueError
        parsed = _parse(row, kind)
        try:
            title, label, case = _group(kind, parsed)
        except KeyError:
            raise ValueError from None
        identity = title, label, case
        if identity in seen:
            raise ValueError
        seen.add(identity)
        n = parsed.get("n", 1)
        passed = parsed[_PASSED.get(kind, "passed")]
        edges = parsed.get("first", parsed.get("all_edges", n))
        if n == 0 or not 0 <= parsed.get("strict", 0) <= passed <= edges <= n:
            raise ValueError
        grouped[title][label].append(parsed)
    if len(grouped) > 10 or any(len(parts) > 6 for parts in grouped.values()):
        raise ValueError
    return [title + " · " + " / ".join(_summarize(kind, label, cases) for label, cases in parts.items()) + "。"
            for title, parts in grouped.items()]
