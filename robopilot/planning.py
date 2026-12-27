import re

from .operations import DIAGNOSTICS, HOST, JOURNAL, LOGS, pc_targets, targets
from . import ros_read


LABELS = {
    **HOST, **DIAGNOSTICS,
    "get_skill": "读取排查步骤", "read_robot_status": "获取关节快照",
    "diagnose_robot": "检查关节和末端配置", "search_knowledge": "查找排查依据",
    "inspect_training_run": "核对训练与部署摘要", "inspect_metrics": "分析训练曲线",
    "inspect_h10": "本地检查 H10 仿真记录",
    "inspect_rl_environment": "本地核对强化学习环境和项目依赖",
    "inspect_project": "从项目入口追踪源码、依赖与算法证据",
    "inspect_module": "由模型按匿名编号核对模块特征和引用关系",
    "inspect_sim2real": "对比仿真和实机指标", "get_disk_info": "磁盘容量",
    "get_gpu_info": "GPU 和显存", "get_python_env": "当前 Python 环境",
}


def is_concept(q):
    return bool(re.search("原理|什么是|区别|概念|是什么|包括|知识库|如何接入|怎么安装|如何安装|怎么配置|如何配置|怎样检查|如何检查|怎么检查|如何检测|怎么检测|怎么选|如何选择|能不能检查|可以检查", q) and not re.search(
        "什么原因|什么故障|什么错误|什么问题|帮我检查|查看当前|实测|排查当前|查询当前", q))


def training_task(q):
    return re.search(r"轮腿|强化学习|模仿学习|策略部署|训练日志|训练摘要|示教|"
                     r"(?<![a-z0-9_])(?:rl|il|ppo|mujoco)(?![a-z0-9_])", q)


def analysis_tasks(q):
    sim = re.search(r"sim\s*[- ]?(?:2|to)\s*[- ]?real|虚实迁移|仿真.{0,8}(?:实机|真机|现实)|仿真转实", q)
    metrics = re.search(r"训练曲线|学习曲线|奖励曲线|回报曲线|训练指标|曲线分析|(?:results|progress)\.csv|"
                        r"(?:ppo|yolo|强化学习|深度学习|训练).{0,24}(?:曲线|过拟合|发散|收敛|loss|map|精确率|召回率|奖励|回报)|"
                        r"(?:ppo|yolo).{0,8}(?:训练日志|训练结果)|"
                        r"(?:奖励|回报).{0,18}(?:上升|提高|增加|涨|跌倒|摔倒)", q)
    tasks = []
    if metrics:
        tasks.append("inspect_metrics")
    if sim:
        tasks.append("inspect_sim2real")
    if tasks and "训练摘要" in q:
        tasks.append("inspect_training_run")
    return tasks


def balance_task(q):
    return bool(re.search(r"失去.{0,2}平衡|失衡|站不稳|突然摔倒|突然跌倒|平衡异常|平衡故障|姿态失稳|突然倒地", q)
                and not re.search(r"不要|不用|只看|只查|仅检查|别查|仅看|无需|禁止", q))


DENY = r"不要(?:读取|读|查|检查|分析|调用|访问)?|不用|别查|不查|不读取|禁止|无需"
ONLY = r"(?:只|仅)(?:检查|查看|查询|读(?:取)?|分析|看|查)"


def scope(question, *, fold=True):
    q = question.casefold() if fold else question
    clauses = [part.strip() for part in re.split(r"[，,。；;！\n]|(?=" + DENY + "|" + ONLY + r")", q) if part.strip()]
    only = [part for part in clauses if re.match(ONLY, part)]
    denied = [part for part in clauses if re.match(DENY, part)]
    if not (denied or only):
        return q, False
    topics = only or [part for part in clauses if part not in denied]
    return "，".join(topics), True


GUARDED = set(DIAGNOSTICS) | {"read_robot_status", "diagnose_robot", "inspect_training_run",
                               "inspect_metrics", "inspect_sim2real"}


def excluded(question):
    blocked = set()
    for text in re.findall(r"(?:" + DENY + r")([^，,。；;！\n]+)", question.casefold()):
        exclusion = re.split(ONLY, text, maxsplit=1)[0]
        blocked.update(objectives(exclusion))
        if ".service" in exclusion:
            blocked.update(LOGS)
        if re.search(r"日志|journal|系统事件", exclusion) and not re.search(
                r"ros|训练|内核|启动|oom", exclusion):
            blocked.update(set(LOGS) - {"get_service_status"})
    return blocked


def restrict(question, tools):
    q, restricted = scope(question)
    allowed = set(objectives(q))
    if not restricted:
        if balance_task(q) and not is_concept(q):
            allowed.update(("get_topic_frequency", "get_serial_status", "get_service_status"))
        return {name: tool for name, tool in tools.items() if name not in GUARDED or name in allowed}
    allowed.difference_update(excluded(question))
    return {name: tool for name, tool in tools.items() if name in allowed}


def missing_inputs(question, tools):
    q, _ = scope(question)
    wanted = objectives(q)
    absent = set(wanted).intersection(GUARDED).difference(tools)
    if not absent:
        return "", False
    reasons = []
    blocked = absent.intersection(excluded(question))
    if blocked:
        reasons.append("本题排除了相关检查，未访问被排除的数据。")
        absent -= blocked
    if absent.intersection(("get_ros2_nodes", "get_ros2_logs", "get_topic_frequency")):
        reasons.append("未接入 ROS 2 网络，请确认环境后用 --telemetry ros2 启动。" if ros_read.available()
                       else "当前 Python 环境缺少 ROS 2 接口或消息包，无法读取节点、话题或日志。")
    if "get_motor_status" in absent:
        reasons.append("没有接入电机反馈，无法判断电机是否在线或故障。")
    if "get_imu_data" in absent:
        reasons.append("没有接入 IMU 遥测，无法判断姿态数据。")
    if "get_serial_status" in absent:
        reasons.append("没有可用的串口数据源。")
    if "get_can_status" in absent:
        reasons.append("未启用可用的 Linux CAN 接口，未监听总线。")
    if absent.intersection(("read_robot_status", "diagnose_robot")):
        reasons.append("未接入机器人关节数据。请指定真实快照或已配置的驱动接口。")
    if "get_service_status" in absent:
        reasons.append("没有可查的目标服务。Linux systemd 需要指定单个 .service 名称或使用 --service。")
    if absent.intersection(("get_error_logs", "get_system_logs")):
        reasons.append("未配置可用的系统日志来源。")
    if absent.intersection(JOURNAL):
        reasons.append("专项查询需要 Linux 主机日志。查询内核或本次启动时不能限定服务。")
    for name, flag in (("inspect_metrics", "metrics"), ("inspect_sim2real", "sim2real"),
                       ("inspect_training_run", "training")):
        if name in absent:
            reasons.append(f"未指定 --{flag}，无法{LABELS[name]}。")
    unavailable = not set(wanted).intersection(tools)
    if balance_task(q) and {"get_motor_status", "get_imu_data"} <= absent:
        unavailable = True
    return "检测不到所需数据。" + "".join(reasons), unavailable


def evidence_gap(data):
    return ("错误" in data or bool(re.search(r"未采集|未启用|证据不足|无消息|未收到日志|未知|跨度不足|未检出可见记录",
                                           str(data.get("状态", "")))))


def check_observations(question, result):
    q, _ = scope(question)
    if is_concept(q) or not re.search("检查|检测|查看|体检|排查|诊断|查询|读一下|查一下|看看|查下", q):
        return result["answer"]
    wanted = set(objectives(q)) - {"search_knowledge"}
    if not wanted:
        return result["answer"]
    observed = {n: data for (n, _), data in result["evidence"].items() if n in wanted}
    if not observed:
        return "本轮未取得对应的工具读数，无法确认实际状态。可用 /check 加问题在本地复核。"
    gaps = [f"{LABELS[name]} · {data.get('错误') or data.get('状态') or '未知'}"
            for name, data in observed.items() if evidence_gap(data)]
    unchecked = wanted - observed.keys()
    if "diagnose_robot" in observed:
        unchecked.discard("read_robot_status")
    gaps.extend(f"{LABELS[name]} · 未执行" for name in sorted(unchecked))
    if not gaps:
        return result["answer"]
    available = [LABELS[name] for name, data in observed.items() if not evidence_gap(data)]
    summary = "本轮未取得足够的观测数据，无法确认完整状态。"
    if available:
        summary += "已取证项目包括" + "、".join(available) + "，用 /evidence 查看。"
    pending = {step for (name, _), data in result["evidence"].items() if name == "propose_plan"
               for step in data.get("计划", [])} - {name for name, _ in result["evidence"]}
    if pending:
        summary += "\n\n计划中未执行的检查 · " + "、".join(sorted(pending))
    return summary + "\n\n" + "\n".join("- " + item for item in gaps)


def propose(available, steps):
    names = [step.strip() for step in steps.split(",")]
    if (not 1 <= len(names) <= 8 or len(names) != len(set(names))
            or any(name not in available for name in names)):
        return {"错误": "计划只能包含最多 8 个不重复的已登记检查名称。未执行任何检查。"}
    return {"计划": names, "说明": "仅登记候选步骤。需要实际调用对应工具后才有读数。"}


def balance_steps(observed):
    checks = {"get_imu_data": "核对姿态传感器", "get_motor_status": "核对左右轮反馈",
              "get_error_logs": "查找同一时段的错误"}
    imu = observed.get("get_imu_data", {}).get("状态", "")
    motor = observed.get("get_motor_status", {}).get("状态", "")
    errors = observed.get("get_error_logs", {}).get("分类", [])
    kinds = {row.get("类型") for row in errors}
    if re.search(r"不稳|报错|未发现|未知", imu):
        checks["get_topic_frequency"] = "姿态数据异常，补查话题到达频率"
    if re.search(r"超时|离线|报错", motor) or "USB 串口断连" in kinds:
        checks["get_serial_status"] = "反馈或通信异常，补查串口"
    if any("服务" in kind for kind in kinds if isinstance(kind, str)):
        checks["get_service_status"] = "服务报错，补查运行状态"
    return checks


def objectives(question, observed=None):
    q, _ = scope(question)
    tasks = analysis_tasks(q)
    ops = targets(q)
    if is_concept(q):
        names = ["search_knowledge"]
    elif tasks:
        names = tasks
    elif balance_task(q):
        return balance_steps(observed or {})
    elif ops:
        names = ops
    elif training_task(q):
        names = ["inspect_training_run"]
    elif re.search("机器人|关节|机械臂|末端|canable|总线", q) and not re.search("yolo|深度学习", q):
        names = ["read_robot_status", "diagnose_robot"]
    elif re.search("yolo|深度学习", q):
        names = ["get_gpu_info", "get_python_env", "get_cpu_info", "get_memory_info", "get_disk_info"]
    else:
        names = pc_targets(q)
    return {name: LABELS.get(name, name) for name in names}


def review(question, evidence, available):
    observed = {name: value for (name, _), value in evidence.items()}
    tasks = objectives(question, observed)
    for (name, _), data in evidence.items():
        if name == "propose_plan":
            for step in data.get("计划", []):
                tasks.setdefault(step, LABELS.get(step, "模型计划中的扩展工具"))
    for name in observed:
        if name != "propose_plan":
            tasks.setdefault(name, LABELS.get(name, "调用已登记工具"))
    plan = {}
    for name, goal in tasks.items():
        data = observed.get(name)
        if name not in available:
            status = "未启用"
        elif data is None:
            status = "待检查"
        elif evidence_gap(data):
            status = "证据不足"
        elif name == "search_knowledge" and not data.get("结果"):
            status = "未命中"
        else:
            status = "已取证"
        plan[name] = {"目标": goal, "进度": status}
    return plan


def describe(plan, preview=False):
    title = "计划预览 · 尚未执行" if preview else "本轮计划与证据"
    lines = [f"### {title}"]
    for name, item in plan.items():
        status = item["进度"]
        if not preview and status == "待检查":
            status = "未执行"
        lines.append(f"- {status}　{item['目标']}　`{name}`")
    if not plan:
        lines.append("未预设诊断步骤。一般问答可直接回复，模型也可按需选择工具。")
    elif preview:
        lines.append("\n执行时根据读数调整。用 /check 加原问题在本地运行。")
    else:
        lines.append("\n已取证只表示工具返回了数据。用 /evidence 核对读数和来源。")
    return "\n".join(lines)
