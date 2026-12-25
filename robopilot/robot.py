from contextlib import ExitStack
from copy import deepcopy
import json
from pathlib import Path
import socket
from threading import Lock
import time


SOURCES = {
    "off": "未选择",
    "demo": "模拟故障", "healthy": "模拟正常", "file": "本地快照",
    "ros2": "ROS 2 /diagnostics", "socketcan": "SocketCAN can0",
}
GROUPS = {"L": "左臂", "R": "右臂", "H": "头部"}
JOINTS = ("L1", "L2", "L3", "L4", "R1", "R2", "R3", "R4", "H1", "H2")
FLAGS = {"canable", *JOINTS}
HANDS = {"configured_hand", "expected_hand"}
LEVELS = ("OK", "WARN", "ERROR", "STALE")


def _demo(healthy):
    return {
        "canable": healthy,
        **{name: healthy or name not in ("L3", "L4") for name in JOINTS},
        "configured_hand": "revo2" if healthy else "none",
        "expected_hand": "revo2",
    }


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _file(path):
    path = Path(path)
    if (path.suffix.lower() != ".json" or str(path).startswith(("\\\\", "//"))
            or path.is_symlink() or not path.is_file()):
        raise ValueError
    with path.open("rb") as stream:
        payload = stream.read(8193)
    if len(payload) > 8192:
        raise ValueError
    return json.loads(payload.decode("utf-8-sig"), object_pairs_hook=_unique)


def _receive_ros():
    from diagnostic_msgs.msg import DiagnosticArray
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data

    received = []
    with ExitStack() as resources:
        context = Context()
        context.init(args=[], initialize_logging=False)
        resources.callback(context.try_shutdown)
        node = Node("robopilot_reader", context=context, use_global_arguments=False,
                    enable_rosout=False, start_parameter_services=False)
        resources.callback(node.destroy_node)
        node.create_subscription(DiagnosticArray, "/diagnostics", received.append,
                                 qos_profile_sensor_data)
        executor = SingleThreadedExecutor(context=context)
        resources.callback(executor.shutdown)
        executor.add_node(node)
        deadline = time.monotonic() + 3.0
        while not received:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            executor.spin_once(timeout_sec=left)
        return received[0]


def _ros_fields(message):
    if not 1 <= len(message.status) <= 256:
        raise ValueError
    counts = dict.fromkeys(LEVELS, 0)
    fields = None
    for status in message.status:
        level = status.level
        if isinstance(level, bytes) and len(level) == 1:
            level = level[0]
        if type(level) is not int or not 0 <= level < len(LEVELS):
            raise ValueError
        counts[LEVELS[level]] += 1
        if status.name != "robopilot/snapshot" or level == 3:
            continue
        if fields is not None or len(status.values) > len(FLAGS | HANDS):
            raise ValueError
        fields = _unique((pair.key, pair.value) for pair in status.values)
        for key in fields.keys() & FLAGS:
            fields[key] = {"true": True, "false": False}[fields[key]]
    return fields or {}, counts


def _socketcan():
    with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as channel:
        channel.settimeout(1.0)
        channel.bind(("can0",))
        try:
            if len(channel.recv(16)) != 16:
                raise ValueError
            return "已监听到"
        except TimeoutError:
            return "1 秒内未监听到"


def _joint_names(data, value):
    groups = []
    for prefix, label in GROUPS.items():
        indices = [j[1:] for j in JOINTS if j.startswith(prefix) and data.get(j) is value]
        if indices:
            groups.append(label + " " + "、".join(indices))
    return "，".join(groups) or "无"


def _summary(data):
    if not isinstance(data, dict) or data.keys() - FLAGS - HANDS:
        raise ValueError
    for key, value in data.items():
        if value is None:
            continue
        if key in FLAGS and type(value) is not bool:
            raise ValueError
        if key in HANDS and value not in ("none", "revo2"):
            raise ValueError
    seen = sum(data.get(j) is not None for j in JOINTS)
    ok = sum(data.get(j) is True for j in JOINTS)
    return {
        "CANable 设备节点": {True: "存在", False: "缺失", None: "未知"}[data.get("canable")],
        "电机应答": f"{ok}/{seen}" if seen else "未知",
        "未应答": _joint_names(data, False),
        "未采集": _joint_names(data, None),
        "末端配置": data.get("configured_hand") or "未知",
        "预期末端": data.get("expected_hand") or "未知",
    }


class Robot:

    def __init__(self, source="demo", *, path=None):
        if source not in SOURCES:
            raise ValueError("未知机器人数据源。")
        self.source = source
        self.path = path
        self._lock = Lock()
        self._snapshot = None

    def _collect(self):
        if self.source == "off":
            return {"错误": "当前没有关节快照。可用 /check 查看已选日志与遥测，或启动时指定 --robot。"}
        if self.source == "file":
            return _summary(_file(self.path))
        if self.source == "ros2":
            fields, counts = _ros_fields(_receive_ros())
            return {"ROS 2 分级": counts, **_summary(fields)}
        if self.source == "socketcan":
            return {"经典 CAN 帧": _socketcan()}
        return _summary(_demo(self.source == "healthy"))

    def read(self):
        with self._lock:
            if self._snapshot is None:
                try:
                    data = self._collect()
                except ImportError:
                    data = {"错误": "请在已安装 rclpy 和 diagnostic_msgs 的 ROS 2 环境运行。"}
                except TimeoutError:
                    data = {"错误": "3 秒内未收到 ROS 2 诊断消息，设备状态未知。"
                            if self.source == "ros2" else "采集超时，设备状态未知。"}
                except Exception:
                    data = {"错误": {
                        "file": "无法读取快照，请核对本地 JSON 文件、字段和 8 KiB 大小限制。",
                        "socketcan": "无法监听，请核对 Linux SocketCAN 与 can0 可用性。",
                        "ros2": "ROS 2 订阅失败或消息格式无效，设备状态未知。",
                    }.get(self.source, "采集失败，设备状态未知。")}
                self._snapshot = {"来源": SOURCES[self.source], **data}
            return deepcopy(self._snapshot)

    def diagnose(self):
        data = self.read()
        if "错误" in data:
            return data
        if "经典 CAN 帧" in data:
            return {"来源": data["来源"], "状态": "证据不足",
                    "发现": [data["经典 CAN 帧"] + "经典 CAN 帧。"],
                    "建议": ["帧活动可能来自本机回环。请结合带关节标识的应答记录判断。"]}

        findings, advice = [], []
        counts = data.get("ROS 2 分级", {})
        if data["CANable 设备节点"] == "缺失":
            findings.append("CANable 设备节点缺失。")
            advice.append("核对设备枚举记录与 udev 节点映射。")
        if data["未应答"] != "无":
            findings.append(f"电机应答 {data['电机应答']}，{data['未应答']} 未应答。")
            advice.append("核对关节 ID、总线映射及同一时段的应答日志，单次未应答无法确定硬件损坏。")
        actual, expected = data["末端配置"], data["预期末端"]
        if "未知" not in (actual, expected) and actual != expected:
            findings.append(f"末端配置 {actual} 与预期 {expected} 不一致。")
            advice.append("对照设备清单和 EndEffectorType 配置，确认预期型号。")

        abnormal = bool(findings or counts.get("WARN") or counts.get("ERROR"))
        incomplete = counts.get("STALE") or "未知" in data.values() or data["未采集"] != "无"
        if counts:
            findings.append(f"本帧 ROS 2 有 {counts['OK']} 项正常、{counts['WARN']} 项警告、"
                            f"{counts['ERROR']} 项错误、{counts['STALE']} 项过期。")
            if counts.get("WARN") or counts.get("ERROR"):
                advice.append("在本地核对对应诊断项的时间和来源。")
        if incomplete:
            advice.append("部分数据缺失或过期，请补充同一时段的完整快照。")
        if abnormal:
            state = "发现异常"
        elif incomplete:
            state = "证据不足"
            findings.append("现有数据不足以判断整机状态。")
        else:
            state = "已检项目未见异常"
            findings.append(f"电机应答 {data['电机应答']}，CANable 设备节点存在，末端配置与预期一致。")
        return {"来源": data["来源"], "状态": state, "发现": findings, "建议": advice}
