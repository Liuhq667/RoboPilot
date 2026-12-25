from dataclasses import dataclass
import re

from . import pc_tools, system_tools, telemetry

LOG_SOURCES = {**system_tools.SOURCES, "off": "未选择"}
TELEMETRY_SOURCES = {**telemetry.SOURCES, "off": "未选择"}


@dataclass(frozen=True)
class Sources:
    logs: str = "demo"
    log_file: str | None = None
    service: str = "robot.service"
    telemetry: str = "demo"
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
        a, b = LOG_SOURCES[self.logs], TELEMETRY_SOURCES[self.telemetry]
        return a if a == b else f"日志 {a} / 遥测 {b}"

    def describe(self):
        return [
            "CPU、内存与温度　运行助手的主机",
            "系统日志和服务　" + LOG_SOURCES[self.logs] +
            (f" · {self.service}" if self.logs == "host" else ""),
            f"串口、电机、IMU 和 ROS 2　{TELEMETRY_SOURCES[self.telemetry]} · {self.topic}",
            "CAN 检查　" + ("Linux can0 被动监听" if self.can else "未启用"),
        ]

    def functions(self):
        logs = None if self.logs == "off" else system_tools.SystemTools(
            self.logs, path=self.log_file, service=self.service)
        robot = telemetry.Telemetry("host" if self.telemetry == "off" else self.telemetry,
                                    path=self.telemetry_file, topic=self.topic,
                                    can_enabled=self.can)
        for name, desc in DIAGNOSTICS.items():
            if name == "get_cpu_temperature":
                yield name, _temperature, desc + " · 仅运行助手的主机"
            elif name in LOGS:
                yield name, getattr(logs, name) if logs else _off, desc + " · " + LOG_SOURCES[self.logs]
            else:
                label = TELEMETRY_SOURCES[self.telemetry]
                if name == "get_can_status":
                    label = "被动监听 can0" if self.can else "未启用"
                enabled = name == "get_can_status" or self.telemetry != "off"
                yield name, getattr(robot, name) if enabled else _off, desc + " · " + label


def _off():
    return {"来源": "未选择", "错误": "该来源未配置，未采集。用 /sources 查看当前选择。"}


def _temperature():
    return {"来源": "助手所在主机", **pc_tools.get_cpu_temperature()}


LOGS = {
    "get_service_status": "服务状态",
    "get_system_logs": "系统日志摘要",
    "get_error_logs": "日志错误分类与排查建议",
}
DIAGNOSTICS = {
    **LOGS,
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
CHECK_TOOLS = (*HOST, *(n for n in DIAGNOSTICS if n not in HOST and n != "get_system_logs"))
CHECK_PROMPT = ("请做一次运维体检，检查 CPU、内存、温度、服务和错误日志、ROS 2、"
                "USB 串口、电机、IMU 与 CAN，区分模拟和实测，按优先级给出排查建议。")


def targets(q):
    if re.search("整机体检|运维体检|整机巡检|全面巡检|全套检查", q):
        return list(CHECK_TOOLS)
    if "训练日志" in q or "训练摘要" in q:
        return []
    ros = bool(re.search(r"ros\s*2|rosout", q))
    selected = []
    if re.search(r"系统日志|服务日志|日志文件|journal", q) or ("日志" in q and not ros):
        selected.append("get_system_logs")
    if re.search("报错|错误|异常日志|error", q) and "训练" not in q and (not ros or selected):
        selected.append("get_error_logs")
    if re.search(r"服务状态|服务运行|服务正常|服务检查|检查服务|服务是否|systemd|systemctl|\.service", q):
        selected.append("get_service_status")
    if re.search("串口|usb|uart", q):
        selected.append("get_serial_status")
    if re.search("电机|左轮|右轮|轮速|编码器", q):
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
    if re.search(r"can(?!able)|总线监听", q):
        selected.append("get_can_status")
    if re.search("温度|温区|过热|主机体检", q):
        selected.append("get_cpu_temperature")
    if selected:
        if re.search(r"主机体检|(?:cpu|处理器)(?!\s*(?:的)?温度)", q):
            selected.append("get_cpu_info")
        if "内存" in q or "主机体检" in q:
            selected.append("get_memory_info")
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
    classes = data.get("get_error_logs", {}).get("分类", [])
    if whole:
        sources = dict.fromkeys(r.get("来源", "未知") for n, r in data.items()
                                if n not in HOST and n != "get_can_status")
        lines.append("主机信息来自运行助手的电脑。日志与遥测来源　" + "、".join(sources))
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
            fields = {k: v for k, v in fields.items() if k in ("错误", "记录数", "警告数", "错误数", "未分类数")}
        if "状态" in fields:
            fields = {"状态": fields.pop("状态"), **fields}
        label = HOST.get(name, DIAGNOSTICS.get(name, name))
        lines.append(f"**{label}**　{source}  \n" + _brief(fields))
        if not whole:
            for event in result.get("事件", []):
                lines.append("- " + _brief(event))
    for item in classes:
        first = item.get("首次") or "时间未知"
        lines.append(f"- {first}　{item['类型']} × {item['次数']}　{item['建议']}")
    if whole:
        lines.append("用 /evidence 核对读数。模拟数据和文件快照不能证明设备当前状态。")
    return "\n\n".join(lines)
