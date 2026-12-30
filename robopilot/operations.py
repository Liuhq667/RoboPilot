from dataclasses import dataclass, replace
import re
import sys

from . import pc_tools, ros_read, system_tools, telemetry

LOG_SOURCES = {**system_tools.SOURCES, "off": "未选择"}
TELEMETRY_SOURCES = {**telemetry.SOURCES, "off": "未选择"}


@dataclass(frozen=True)
class Sources:
    logs: str = "host"
    log_file: str | None = None
    service: str | None = None
    telemetry: str = "host"
    telemetry_file: str | None = None
    topic: str = "/imu/data"
    can: bool = False

    def __post_init__(self):
        system_tools.validate_service(self.service)
        if (self.logs not in LOG_SOURCES or self.telemetry not in TELEMETRY_SOURCES
                or (self.logs == "file") != bool(self.log_file)
                or (self.telemetry == "file") != bool(self.telemetry_file)
                or self.topic not in telemetry.TOPICS):
            raise ValueError("请核对数据源与文件是否配套，或用 --help 查看可用选项。")

    @property
    def label(self):
        if self.logs == self.telemetry == "host":
            return "本机只读"
        if self.telemetry == "off":
            return LOG_SOURCES[self.logs]
        if self.logs == "off":
            return TELEMETRY_SOURCES[self.telemetry]
        return f"{LOG_SOURCES[self.logs]} / {TELEMETRY_SOURCES[self.telemetry]}"

    def describe(self):
        serial = "仅按需枚举本机串口" if self.telemetry == "host" else TELEMETRY_SOURCES[self.telemetry]
        devices = TELEMETRY_SOURCES[self.telemetry] if self.telemetry in ("file", "ros2") else "未接入"
        if self.telemetry == "ros2" and not ros_read.available():
            devices = "检测不到 ROS 2 所需的 Python 接口"
        return [
            "系统版本、CPU、GPU、内存、磁盘与 Python　运行助手的主机",
            "系统日志　" + LOG_SOURCES[self.logs] + (f" · {self.service}" if self.service else ""),
            "串口　" + serial,
            "电机、IMU 与 ROS 2　" + devices +
            (f" · {self.topic}" if self.telemetry in ("file", "ros2") else ""),
            "CAN 检查　" + ("Linux can0 被动监听" if self.can and sys.platform == "linux" else "未启用"),
        ]

    def for_question(self, question):
        if self.logs != "host" or sys.platform != "linux" or ".service" not in question.casefold():
            return self
        units = re.findall(r"(?<![A-Za-z0-9_./@*?-])([A-Za-z0-9][A-Za-z0-9_.@-]*\.service)(?![A-Za-z0-9_./@*?-])", question)
        if (len(units) != question.casefold().count(".service") or len(set(units)) != 1
                or self.service and self.service != units[0]):
            raise ValueError("请指定单个有效的服务名，且与启动时的 --service 一致。")
        return replace(self, service=units[0])

    def functions(self):
        yield "get_system_info", pc_tools.get_system_info, DIAGNOSTICS["get_system_info"]
        yield "get_cpu_temperature", _temperature, "CPU 温度 · 仅运行助手的主机"
        if self.logs == "file" or (self.logs == "host" and sys.platform in system_tools.HOSTS):
            logs = system_tools.SystemTools(self.logs, path=self.log_file, service=self.service)
            for name, desc in LOGS.items():
                if name in JOURNAL and (self.logs != "host" or sys.platform != "linux"
                                        or self.service and name != "get_oom_logs"):
                    continue
                if name == "get_service_status" and self.logs != "file" and not (self.service and sys.platform == "linux"):
                    continue
                yield name, getattr(logs, name), desc + " · " + LOG_SOURCES[self.logs]
        bus = self.can and sys.platform == "linux"
        robot = telemetry.Telemetry("host" if self.telemetry == "off" else self.telemetry,
                                    path=self.telemetry_file, topic=self.topic, can_enabled=bus)
        if bus:
            yield "get_can_status", robot.get_can_status, "被动监听 Linux can0"
        if self.telemetry == "host":
            yield "get_serial_status", robot.get_serial_status, "仅枚举本机串口，不能证明电机在线"
        elif self.telemetry == "file" or (self.telemetry == "ros2" and ros_read.available()):
            for name in TELEMETRY:
                yield name, getattr(robot, name), DIAGNOSTICS[name] + " · " + TELEMETRY_SOURCES[self.telemetry]


def _temperature():
    result = {"来源": "助手所在主机", **pc_tools.get_cpu_temperature()}
    if result.get("CPU 温度 (°C)") is None:
        result.pop("说明", None)
        result["错误"] = "检测不到可用的 CPU 温度读数。"
    return result


JOURNAL = {
    "get_oom_logs": "Linux 内存不足与 OOM 日志",
    "get_kernel_logs": "Linux 内核日志",
    "get_boot_logs": "Linux 本次启动日志",
}
LOGS = {
    **JOURNAL,
    "get_service_status": "服务状态",
    "get_system_logs": "系统日志摘要",
    "get_error_logs": "日志错误分类与排查建议",
}
DIAGNOSTICS = {
    **LOGS,
    "get_system_info": "操作系统版本、内核与架构",
    "get_serial_status": "USB 串口通信",
    "get_motor_status": "电机反馈",
    "get_imu_data": "IMU 惯性测量数据",
    "get_ros2_nodes": "ROS 2 节点",
    "get_ros2_logs": "ROS 2 日志",
    "get_topic_frequency": "话题到达频率",
    "get_can_status": "CAN 通信状态",
    "get_cpu_temperature": "CPU 温度",
}
HOST = {"get_cpu_info": "CPU 信息", "get_memory_info": "内存信息", "get_cpu_temperature": "CPU 温度"}
TELEMETRY = ("get_serial_status", "get_motor_status", "get_imu_data", "get_ros2_nodes",
             "get_ros2_logs", "get_topic_frequency")
CHECK_TOOLS = (*HOST, "get_error_logs")
CHECK_PROMPT = "运维体检"
SYSTEM_OVERVIEW = ("get_system_info", "get_cpu_info", "get_memory_info", "get_disk_info")
OS_NAME = (r"(?<![a-z])(?:(?:[a-z][a-z0-9_-]{0,31} ){0,2}linux|ubuntu|windows|debian|macos|fedora)(?![a-z])"
           r"(?: ?\d{1,4}(?:\.\d{1,4}){0,3}(?: lts)?)?")
OS_SUBJECT = rf"(?:{OS_NAME} ?(?:操作系统|系统)?|操作系统|系统|主机)"
OS_VERSION = re.compile(rf"(?:{OS_NAME} ?(?:系统)?|操作系统|系统|内核) ?的?版本|发行版|系统信息")
OS_QUERY = re.compile(
    r"(?:检查|查看|看看|检测|查一下|诊断|巡检|check|inspect) ?(?:一下|下)? ?(?:我的|这个|这台|当前|本机的?)? ?"
    rf"{OS_SUBJECT} ?(?:的?状态|的?情况|健康状况|有没有问题|是否正常)? ?[。？！.!?]*$"
    rf"|(?:^|我的|本机|当前|这台|这个|查看|检查|看看| ){OS_SUBJECT} ?(?:的?状态|健康状况|是否正常|怎么样|检查|巡检)"
)


PC_TOPICS = {
    "get_cpu_info": r"cpu|处理器|系统负载|load average",
    "get_gpu_info": r"显卡|gpu|显存|cuda|nvidia|集显|独显|\bvram\b",
    "get_memory_info": r"内存(?!不足日志|耗尽日志)|(?<![a-z])ram(?![a-z])|swap|交换空间|交换分区|cgroup|(?<!gpu )\bmemory\b",
    "get_disk_info": r"磁盘|硬盘|[a-z] ?盘|剩余空间|挂载|数据盘|inode|\b(?:disk|storage)\b",
    "get_python_env": "python|torch|(?<!cuda)环境",
}


def pc_targets(q):
    selected = [name for name, pattern in PC_TOPICS.items() if re.search(pattern, q)]
    if not selected and re.search("电脑|计算机|本机|硬件|主机配置", q):
        return list(pc_tools.TOOLS)
    return selected


def journal_targets(q):
    selected = []
    if not re.search("训练|显存|cuda|gpu", q) and re.search(
            r"(?<![a-z])oom(?![a-z])|out of memory|内存不足(?:日志|事件)|内存耗尽", q):
        selected.append("get_oom_logs")
    if re.search("内核日志|内核报错|内核错误|kernel log", q):
        selected.append("get_kernel_logs")
    if not re.search(r"服务|\.service", q) and re.search(r"(?:启动|开机|引导).{0,8}(?:日志|异常|错误|报错|失败)|boot log", q):
        selected.append("get_boot_logs")
    return selected


def targets(q):
    q = re.sub(r"(?<![a-z0-9_.@-])[a-z0-9_.@-]+\.service", "指定服务状态", q.casefold())
    if re.search(r"cpu|gpu|处理器|显卡", q):
        q = re.sub(r"\btemp(?:erature)?s?\b|几度|多少度|多热|烫不烫", "温度", q)
        q = re.sub(r"(cpu|处理器)\s*(?:(?:现在|当前)\s*)?(?:的\s*)?温度", r"\1温度", q)
    if re.search("整机体检|运维体检|整机巡检|全面巡检|全套检查|系统体检", q):
        return list(CHECK_TOOLS)
    if "训练日志" in q or "训练摘要" in q:
        return []
    ros = bool(re.search(r"(?<![a-z])ros(?:\s*2|out)?(?![a-z])", q))
    selected = [] if ros else journal_targets(q)
    focused = bool(selected)
    faults = not ros and "串口" not in q and re.search(
        r"(?:usb|驱动|网络|磁盘|硬盘|权限|服务.{0,6}启动).{0,6}(?:异常|错误|失败|故障|报错|问题)", q)
    if not focused and not faults and ((not ros and re.search(r"日志|系统事件|事件查看器|journal", q))
                                       or re.search(r"windows.{0,5}(日志|事件)", q)):
        selected.append("get_system_logs")
    component = ros or re.search("电机|轮速|编码器|imu|串口|机器人|关节|显卡|cuda|python", q)
    host_failure = re.search(r"蓝屏|死机|异常重启|意外关机|(?:电脑|系统|主机|windows).{0,5}故障", q)
    error = host_failure or re.search("报错|错误|异常日志|error|警告|严重事件", q)
    if not focused and "训练" not in q and (faults or error and (selected or not component)):
        selected.append("get_error_logs")
    if re.search(r"服务状态|服务运行|服务正常|服务检查|检查服务|服务是否|systemd|systemctl|\.service", q):
        selected.append("get_service_status")
    if re.search("串口|uart", q) or "usb" in q and not (faults or selected):
        selected.append("get_serial_status")
    if re.search(r"电机|左轮|右轮|轮速|编码器|\bmotors?\b", q):
        selected.append("get_motor_status")
    if re.search("imu|惯性|陀螺仪|加速度计", q):
        selected.append("get_imu_data")
    if re.search("话题|topic|发布频率", q):
        selected.append("get_topic_frequency")
    if ros:
        if "节点" in q:
            selected.append("get_ros2_nodes")
        if re.search("日志|rosout|报错|错误", q):
            selected.append("get_ros2_logs")
        if not selected:
            selected.extend(("get_ros2_nodes", "get_ros2_logs", "get_topic_frequency"))
    if re.search(r"(?<![a-z])(?:socket)?can(?![a-z]|\s+(?:you|i|we|it)\b)|总线监听", q):
        selected.append("get_can_status")
    if (re.search("温度|温区|过热|主机体检", q)
            and (not re.search(PC_TOPICS["get_gpu_info"], q) or re.search("cpu|处理器", q))):
        selected.append("get_cpu_temperature")
    if selected:
        if "主机体检" in q:
            q += " cpu 内存"
        resources = re.sub(r"(?:cpu|处理器)温度|内存不足|内存耗尽|out of memory|环境", "", q)
        selected.extend(name for name, pattern in PC_TOPICS.items() if re.search(pattern, resources))
    elif not re.search("训练|机器人|机械臂|关节|嵌入式", q):
        normalized = " ".join(q.split())
        if OS_VERSION.search(normalized):
            return ["get_system_info", *(n for n, pattern in PC_TOPICS.items() if re.search(pattern, q))]
        if OS_QUERY.search(normalized) and not any(re.search(p, q) for p in PC_TOPICS.values()):
            return list(SYSTEM_OVERVIEW)
    return selected


def _brief(value):
    if isinstance(value, list):
        return "、".join(map(_brief, value)) or "无"
    if isinstance(value, dict):
        return "　".join(k + " " + _brief(v) for k, v in value.items()) or "无"
    return "未知" if value is None else str(value)


def report(data):
    whole = data.keys() >= set(CHECK_TOOLS)
    lines = ["### " + ("RoboPilot · 运维体检" if whole else "专项检查")]
    classes = [item for name, result in data.items() if name == "get_error_logs" or name in JOURNAL
               for item in result.get("分类", [])]
    if whole:
        sources = dict.fromkeys(r.get("来源", "未知") for n, r in data.items()
                                if n not in HOST and n != "get_can_status")
        lines.append("主机信息来自运行助手的电脑。日志来源　" + "、".join(sources))
        findings = [c["类型"] for c in classes if c["类型"] != "未分类"]
        if findings:
            lines.append("**日志线索**　" + " → ".join(findings) + "。顺序不能证明因果。")
        if "USB 串口断连" in findings and "左轮反馈超时" in findings:
            lines.append("先对齐串口断连与左右轮反馈的时间，再核对 IMU 采样和服务退出原因。仅凭超时无法断定电机损坏。")
        elif "错误" in data.get("get_error_logs", {}):
            lines.append("**缺少系统日志**　请核对文件或服务读取权限，无法判断系统是否正常。")
        elif not classes:
            lines.append("未提取到已分类的异常。请核对下方采样范围、读数与缺失项。")
    skipped = {"来源", "事件", "分类"}
    if whole:
        skipped.add("说明")
    for name, result in data.items():
        source = result.get("来源", "助手所在主机" if name in HOST else "未取得")
        fields = {k: v for k, v in result.items() if k not in skipped}
        if whole and name == "get_error_logs":
            fields = {k: v for k, v in fields.items() if k in ("错误", "记录数", "警告数", "错误数", "严重数", "未分类数", "范围", "状态", "采集时间")}
        if "状态" in fields:
            fields = {"状态": fields.pop("状态"), **fields}
        label = HOST.get(name, DIAGNOSTICS.get(name, name))
        lines.append(f"**{label}**　{source}  \n" + _brief(fields))
        if not whole:
            for event in result.get("事件", []):
                lines.append("- " + _brief(event))
    for item in classes:
        first = item.get("首次") or "时间未知"
        ids = "、".join(map(str, item.get("事件 ID", [])))
        event_ids = f"（事件 ID {ids}）" if ids else ""
        lines.append(f"- {first}　{item['类型']}{event_ids} × {item['次数']}　{item['建议']}")
    if whole:
        lines.append("用 /evidence 核对读数。历史日志和文件快照不能证明设备当前状态。")
    return "\n\n".join(lines)
