import re
from typing import NamedTuple

from .operations import DIAGNOSTICS, HOST, JOURNAL, LOGS, SYSTEM_OVERVIEW, pc_targets, report, targets
from . import ros_read
from .rl_signals import ALGORITHMS


LABELS = {
    **HOST, **DIAGNOSTICS,
    "get_skill": "读取排查步骤", "read_robot_status": "获取关节快照",
    "diagnose_robot": "检查关节和末端配置", "search_knowledge": "查找排查依据",
    "inspect_training_run": "核对训练与部署摘要", "inspect_metrics": "分析训练曲线",
    "inspect_rl_environment": "本地核对强化学习环境和项目依赖",
    "inspect_project": "从项目入口追踪源码、依赖与算法证据",
    "inspect_module": "由模型按匿名编号核对模块特征和引用关系",
    "inspect_sim2real": "对比仿真和实机指标", "get_disk_info": "磁盘容量",
    "get_gpu_info": "GPU 和显存", "get_python_env": "当前 Python 环境",
}


def is_concept(q):
    if "是什么" in q and re.search("我的|这台|当前|现在|本机", q):
        return False
    return bool(re.search("原理|什么是|区别|概念|是什么|包括|知识库|如何接入|怎么安装|如何安装|怎么配置|如何配置|怎样检查|如何检查|怎么检查|如何检测|怎么检测|怎么选|如何选择|能不能检查|可以检查", q) and not re.search(
        "什么原因|什么故障|什么错误|什么问题|帮我检查|查看当前|实测|排查当前|查询当前", q))


RL_TOPIC = re.compile(
    r"强化学习|reinforcement[ -]learning|(?<![a-z0-9_])(?:rl|"
    + "|".join(sorted(set(ALGORITHMS.values()))) + r")(?![a-z0-9_])", re.I)
COMPUTER = re.compile(r"电脑|计算机|机器(?!人)|主机|笔记本|工作站|硬件|本机|配置|设备|显卡|显存|处理器|内存|"
                      r"(?<![a-z])(?:cpu|gpu|pc|computer|laptop|workstation|machine|hardware)(?![a-z])")
CAPABILITY = re.compile(r"能否|能不能|可不可以|可以|是否能|能(?:跑|做|用|训练|进行|带动|支持|运行|胜任|满足)|跑得动|带得动|"
                        r"够不够|够用|够吗|足够|行不行|行吗|合适|适合|支持|胜任|可行|评估|满足|怎么样|看看|检查|想在|打算在|"
                        r"\b(?:can|capable|enough|suitable|support|handle)\b")
CAPACITY_TOOLS = ("get_cpu_info", "get_memory_info", "get_disk_info", "get_gpu_info", "get_python_env")


def rl_request(q):
    if not RL_TOPIC.search(q) or re.search(r"训练的?(?:摘要|记录|曲线|日志|情况|结果|数据|指标|表现)|部署摘要", q):
        return None
    if re.search(r"(?:需要|要用)什么.{0,5}(?:电脑|配置|硬件|显卡)|配置要求|硬件要求|推荐配置|最低配置", q):
        return "concept"
    if (COMPUTER.search(q) and CAPABILITY.search(q)
            and not re.search(r"环境|依赖|安装|源码|项目|日志|温度|摘要|系统版本", q)):
        return "rl_capacity"
    if re.search(r"入门|怎么学|如何学|学习路线|讲讲|介绍|你会|请教|我想(?:做|学)|打算学", q):
        return "concept"


def training_task(q):
    if RL_TOPIC.search(q) and re.search(r"检查|诊断|检测|核对|复查|分析|实验|训练|日志|记录|数据|部署|进度|表现|权重|结果", q):
        return True
    return re.search(r"轮腿|模仿学习|策略部署|示教|训练(?:的)?(?:日志|摘要|数据|情况|记录|结果|表现|怎么样)|"
                     r"\btraining (?:summary|records?|results?)\b|"
                     r"(?<![a-z0-9_])(?:il|mujoco)(?![a-z0-9_])", q)


def analysis_tasks(q):
    sim = re.search(r"sim\s*[- ]?(?:2|to)\s*[- ]?real|虚实迁移|仿真.{0,8}(?:实机|真机|现实)|仿真转实", q)
    metrics = re.search(r"训练曲线|学习曲线|奖励曲线|回报曲线|训练指标|曲线分析|(?:results|progress)\.csv|"
                        r"\btraining (?:metrics|curves?)\b|"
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


DENY = (r"(?:不要|不需要|不用|禁止|无需|请勿|勿|不允许|不许|不得|不准|别(?=(?:再|去|帮我|自动|直接|擅自)*(?:读|查|检查|分析|调用|访问|看|打开|加载)))"
        r"(?:再|去|帮我|自动|直接|擅自)*(?:读取|读|查看|查|检查|分析|调用|访问|看|打开|加载)?|不查|不读取")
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


PRIVATE_TOOLS = frozenset({"inspect_training_run", "inspect_metrics", "inspect_sim2real"})
GUARDED = set(DIAGNOSTICS) | {"read_robot_status", "diagnose_robot"} | PRIVATE_TOOLS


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


def restrict(intent, tools, blocked):
    allowed = set(intent.names)
    if not intent.restricted and intent.kind != "rl_capacity":
        if intent.kind == "balance":
            allowed.update(("get_topic_frequency", "get_serial_status", "get_service_status"))
        return {name: tool for name, tool in tools.items() if name not in GUARDED or name in allowed}
    allowed.difference_update(blocked)
    return {name: tool for name, tool in tools.items() if name in allowed}


def missing_inputs(intent, tools, denied):
    wanted = intent.names
    absent = set(wanted).intersection(GUARDED).difference(tools)
    if not absent:
        return "", False
    reasons = []
    blocked = absent.intersection(denied)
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
    if intent.kind == "balance" and {"get_motor_status", "get_imu_data"} <= absent:
        unavailable = True
    return "检测不到所需数据。" + "".join(reasons), unavailable


def evidence_gap(data):
    fields = (v for k, v in data.items() if k not in {"来源", "采集时间", "说明"})
    return ("错误" in data or all(value is None for value in fields)
            or bool(re.search(r"未采集|未启用|证据不足|无消息|未收到日志|未知|跨度不足|未检出可见记录",
                              str(data.get("状态", "")))))


STATUS = re.compile(r"在线|离线|过热|故障|(?<!是否)(?:正常|异常)|运行中|已停止|"
                    r"\b(?:online|offline|overheating|healthy|running|stopped)\b")
MEASUREMENT = re.compile(r"\d\s*(?:°\s*[cf]|℃|摄氏度|度|%|[kmgt]i?b|hz)|"
                         r"(?:温度|使用率|利用率|剩余|频率)\s*[为是:：]?\s*\d")


def _volunteered_observation(answer, explanatory):
    direct = re.search(r"你的|您的|当前|本机|实测|检测到|\b(?:your|measured)\b", answer)
    if not direct and (explanatory or re.search(r"例如|举例|示例|假设|一般|通常|是否|\bexample\b", answer)):
        return set()
    if STATUS.search(answer) or MEASUREMENT.search(answer) or direct and re.search(r"\d|型号|可用", answer):
        if re.search(r"机器人|关节|机械臂|\brobot\b", answer):
            return {"diagnose_robot"}
        return set(targets(answer) or pc_targets(answer))
    return set()


def check_observations(question, result):
    intent = analyze(question)
    q = intent.text
    current = re.search(r"实测|帮我检查|查看当前|查询当前|(?:我的|当前|现在|本机).{0,20}(?:多少|几度|如何了|是否正常)", q)
    advice = not current and (intent.kind == "concept" or re.search(
        r"(?:如何|怎样|怎么)(?!样|[？?]|$)|一般|通常|正常范围|举例|假设|算例|解释|讲解|编程|写.{0,20}(?:代码|脚本|函数)|"
        r"\b(?:how (?:to|do|can|should)|what is an?|explain|write)\b", q))
    wanted = set() if advice else set(intent.names) - {"search_knowledge"}
    body = result["answer"].casefold()
    if any("来源" in data for data in result["evidence"].values()):
        body = body.rsplit("\n\n参考来源 · ", 1)[0]
    if not wanted:
        wanted = _volunteered_observation(body, advice)
    if not wanted:
        return result["answer"]
    overview = intent.names == SYSTEM_OVERVIEW and not advice
    if overview and not intent.restricted:
        wanted.update(name for name, _ in result["evidence"] if name in ("get_gpu_info", "get_python_env"))
    observed = {n: data for (n, _), data in result["evidence"].items() if n in wanted}
    if not observed:
        return "本轮未取得对应的工具读数，无法确认实际状态。可用 /check 加问题在本地复核。"
    gaps = [f"{LABELS[name]} · {data.get('错误') or data.get('状态') or '未知'}"
            for name, data in observed.items() if evidence_gap(data)]
    unchecked = wanted - observed.keys()
    if "diagnose_robot" in observed:
        unchecked.discard("read_robot_status")
    gaps.extend(f"{LABELS[name]} · 未执行" for name in sorted(unchecked))
    readings = {n if n in DIAGNOSTICS or n in HOST else LABELS[n]: data
                for n, data in observed.items() if not evidence_gap(data)}
    if not gaps:
        if overview or "get_system_info" in wanted or STATUS.search(body) or re.search(r"\d|摄氏度|型号|可用", body):
            return report(readings)
        return result["answer"]
    summary = "本轮未取得足够的观测数据，无法确认完整状态。"
    if readings:
        summary = report(readings) + "\n\n**以下项目缺少读数，无法确认完整状态。**"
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


class Intent(NamedTuple):
    text: str
    restricted: bool
    kind: str
    names: tuple


def analyze(question):
    if isinstance(question, Intent):
        return question
    q, restricted = scope(question)
    request = rl_request(q)
    if is_concept(q) or request == "concept":
        return Intent(q, restricted, "concept", ("search_knowledge",))
    if tasks := analysis_tasks(q):
        return Intent(q, restricted, "analysis", tuple(tasks))
    if request == "rl_capacity":
        names = CAPACITY_TOOLS
        if restricted and re.match(ONLY, q):
            selected = targets(q) or pc_targets(q)
            if selected:
                names = tuple(n for n in selected if n in CAPACITY_TOOLS)
        return Intent(q, restricted, request, names)
    if balance_task(q):
        return Intent(q, restricted, "balance", tuple(balance_steps({})))
    if ops := targets(q):
        return Intent(q, restricted, "operations", tuple(ops))
    if training_task(q):
        return Intent(q, restricted, "training", ("inspect_training_run",))
    if RL_TOPIC.search(q):
        return Intent(q, restricted, "concept", ("search_knowledge",))
    if re.search("yolo|深度学习", q):
        return Intent(q, restricted, "yolo", ("get_gpu_info", "get_python_env", "get_cpu_info",
                                              "get_memory_info", "get_disk_info"))
    if re.search("机器人|关节|机械臂|末端|canable|总线", q):
        return Intent(q, restricted, "robot", ("read_robot_status", "diagnose_robot"))
    return Intent(q, restricted, "pc", tuple(pc_targets(q)))


def objectives(question, observed=None):
    intent = analyze(question)
    if intent.kind == "balance":
        return balance_steps(observed or {})
    return {name: LABELS.get(name, name) for name in intent.names}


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
    return progress(tasks, observed, available)


def progress(tasks, observed, available):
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
