from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import sys
from threading import Lock

from . import ros_read
from .robot import Robot


TOPICS = ros_read.TOPICS
SOURCES = {"demo": "模拟故障", "healthy": "模拟正常",
           "file": "本地遥测快照", "ros2": "ROS 2 订阅 · 3 秒窗口", "host": "本机系统"}
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "telemetry.json"
SERIAL = {"ok": "USB 串口正常", "jitter": "USB 串口抖动", "offline": "USB 串口离线",
          "missing": "未发现 USB 串口设备", "fault": "USB 串口报错"}
WHEEL = {"ok": "反馈正常", "timeout": "反馈超时", "offline": "离线", "fault": "驱动报错"}
IMU = {"stable": "IMU 稳定", "unstable": "IMU 不稳", "missing": "未发现 IMU", "fault": "IMU 报错"}
FLAGS = {"serial": SERIAL, "left": WHEEL, "right": WHEEL, "imu": IMU}
LOG_KEYS = {*ros_read.LEVELS.values(), "OTHER", *ros_read.KEYWORDS}


def _demo(healthy):
    return {
        "nodes": list(ros_read.NODES[:4]), "node_count": 4,
        "logs": {"WARN": 0, "ERROR": 0, "FATAL": 0, "INFO": 4} if healthy else
                {"WARN": 3, "ERROR": 1, "FATAL": 0, "serial": 2, "timeout": 1, "imu": 1},
        "topics": {"/imu/data": [201 if healthy else 81, 2000],
                   "/joint_states": [101 if healthy else 31, 2000], "/diagnostics": [3, 2000],
                   "/rosout": [4, 1800], "/odom": [41, 2000], "/cmd_vel": [0, 0]},
        "driver": {"serial": "ok" if healthy else "jitter", "baud": 115200,
                   "max_gap_ms": 11 if healthy else 148, "left": "ok" if healthy else "timeout",
                   "right": "ok", "right_rad_s": 1.25, "imu": "stable" if healthy else "unstable"},
        "imu": {"gyro_count": 201 if healthy else 81, "gyro_rms_rad_s": 0.03 if healthy else 0.74,
                "accel_count": 201 if healthy else 81, "accel_mean_m_s2": 9.81 if healthy else 9.92},
    }


def _unique(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError
    return obj


def _file(path):
    path = Path(path)
    ext = path.suffix.lower()
    if (ext not in {".json", ".jsonl"} or str(path).startswith(("\\\\", "//"))
            or path.is_symlink() or not path.is_file()):
        raise ValueError
    with path.open("rb") as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise ValueError
    text = raw.decode("utf-8-sig").strip()
    if ext == ".jsonl":
        text = text.splitlines()[-1]
    return json.loads(text, object_pairs_hook=_unique), path.resolve() == EXAMPLE


def _count(n):
    return type(n) is int and 0 <= n <= 10_000_000


def _number(n, low=0):
    return type(n) in (float, int) and low <= n <= 100_000_000 and math.isfinite(n)


def _checked(data):
    if not isinstance(data, dict) or data.keys() - {"nodes", "node_count", "logs", "topics", "driver", "imu"}:
        raise ValueError
    nodes = data.get("nodes", [])
    count = data.get("node_count", len(nodes))
    if (not isinstance(nodes, list) or set(nodes) - set(ros_read.NODES) or len(nodes) != len(set(nodes))
            or not _count(count) or count < len(nodes)):
        raise ValueError
    logs = data.get("logs", {})
    if not isinstance(logs, dict) or logs.keys() - LOG_KEYS or not all(map(_count, logs.values())):
        raise ValueError
    topics = data.get("topics", {})
    if not isinstance(topics, dict) or topics.keys() - set(TOPICS):
        raise ValueError
    for pair in topics.values():
        if (not isinstance(pair, list) or len(pair) != 2 or not _count(pair[0])
                or not _number(pair[1]) or (pair[0] < 2 and pair[1] != 0)):
            raise ValueError
    driver = data.get("driver", {})
    if not isinstance(driver, dict) or driver.keys() - FLAGS.keys() - {"baud", "max_gap_ms", "left_rad_s", "right_rad_s"}:
        raise ValueError
    for key, value in driver.items():
        if key in FLAGS:
            if value not in FLAGS[key]:
                raise ValueError
        elif key == "baud":
            if not _count(value) or value == 0:
                raise ValueError
        elif not _number(value, -100000 if key.endswith("_rad_s") else 0):
            raise ValueError
    imu = data.get("imu", {})
    if not isinstance(imu, dict) or imu.keys() - {"gyro_count", "gyro_rms_rad_s", "accel_count", "accel_mean_m_s2"}:
        raise ValueError
    for n, key in (("gyro_count", "gyro_rms_rad_s"), ("accel_count", "accel_mean_m_s2")):
        if n in imu or key in imu:
            if not _count(imu.get(n)) or imu[n] == 0 or not _number(imu.get(key)):
                raise ValueError
    return data


def _host_serial():
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                count = winreg.QueryInfoKey(key)[1]
        except FileNotFoundError:
            count = 0
        scope = "Windows 注册串口"
    elif sys.platform.startswith("linux"):
        count = sum(bool(re.fullmatch(r"tty(?:USB|ACM)[0-9]+", n)) for n in os.listdir("/dev"))
        scope = "Linux ttyUSB / ttyACM"
    else:
        return {"状态": "未采集", "说明": "当前平台无串口枚举适配。"}
    return {"状态": "发现候选串口" if count else "未发现候选串口", "范围": scope, "数量": count,
            "说明": "仅统计候选端口，未打开串口，设备身份和链路状态未知。"}


def _report(kind, data, topic):
    driver = data.get("driver", {})
    if kind == "nodes" and ("nodes" in data or "node_count" in data):
        nodes = data.get("nodes", [])
        count = data.get("node_count", len(nodes))
        return {"状态": "已发现节点" if count else "未发现其他节点",
                "节点数": count, "白名单节点": nodes, "其余节点数": count - len(nodes)}
    if kind == "logs" and data.get("logs"):
        logs = data["logs"]
        return {"状态": "已汇总" if any(logs.values()) else "未收到日志",
                "话题": "/rosout", "等级计数": {k: v for k, v in logs.items() if k.isupper()},
                "关键词命中条数（可重叠）": {k: v for k, v in logs.items() if k.islower()}}
    if kind == "frequency" and topic in data.get("topics", {}):
        n, span = data["topics"][topic]
        result = {"话题": topic, "样本数": n, "首末间隔 (ms)": round(span, 3)}
        if n < 2 or span <= 0:
            return {**result, "状态": "无消息" if n == 0 else "样本或时间跨度不足，频率未知"}
        hz = 1000 * (n - 1) / span
        if not math.isfinite(hz):
            raise ValueError
        return {**result, "状态": "到达频率", "频率 (Hz)": round(hz, 3)}
    if kind == "serial" and driver.keys() & {"serial", "baud", "max_gap_ms"}:
        result = {"状态": SERIAL.get(driver.get("serial"), "串口状态未知")}
        if "baud" in driver:
            result["波特率 (Bd)"] = driver["baud"]
        if "max_gap_ms" in driver:
            result["最大收包间隔 (ms)"] = driver["max_gap_ms"]
        return result
    if kind == "motors" and driver.keys() & {"left", "right", "left_rad_s", "right_rad_s"}:
        result, status = {}, []
        for side, name in (("left", "左轮"), ("right", "右轮")):
            status.append(name + WHEEL.get(driver.get(side), "反馈状态未知"))
            if side + "_rad_s" in driver:
                result[name + "末次角速度 (rad/s)"] = round(driver[side + "_rad_s"], 4)
        return {"状态": "，".join(status), **result}
    if kind == "imu" and ("imu" in driver or data.get("imu")):
        imu = data.get("imu", {})
        result = {"状态": IMU.get(driver.get("imu"), "有 IMU 读数，稳定性未知")}
        if "gyro_count" in imu:
            result["角速度样本数"] = imu["gyro_count"]
            result["角速度模长 RMS (rad/s)"] = round(imu["gyro_rms_rad_s"], 4)
        if "accel_count" in imu:
            result["加速度样本数"] = imu["accel_count"]
            result["加速度模长均值 (m/s²)"] = round(imu["accel_mean_m_s2"], 4)
        return result
    return {"状态": "未采集", "说明": "无对应观测，不能判断设备是否离线。"}


class Telemetry:
    def __init__(self, source="demo", *, path=None, topic="/imu/data", can_enabled=False):
        if source not in SOURCES or topic not in TOPICS or type(can_enabled) is not bool:
            raise ValueError("遥测来源、话题或 CAN 开关无效。")
        self.source, self.path, self.topic = source, path, topic
        self.label = SOURCES[source]
        self._lock = Lock()
        self._snapshot = None
        self._can = Robot("socketcan") if can_enabled else None

    def _collect(self):
        if self.source == "file":
            data, example = _file(self.path)
            if example:
                self.label = "模拟故障 · 文件样例"
            return _checked(data)
        if self.source == "ros2":
            return _checked(ros_read.sample(self.topic))
        if self.source == "host":
            return {}
        return _demo(self.source == "healthy")

    def _read(self, kind):
        with self._lock:
            if self._snapshot is None:
                try:
                    self._snapshot = self._collect()
                except ImportError:
                    self._snapshot = {"错误": "缺少 ROS 2 Python 接口或消息包，请核对 Jazzy 环境。"}
                except Exception:
                    self._snapshot = {"错误": "遥测快照不可读或字段无效。" if self.source == "file"
                                      else "采集失败，请核对 ROS 2 环境和驱动字段。"}
            data = self._snapshot
            try:
                if kind == "serial" and self.source == "host":
                    if "ports" not in data:
                        data["ports"] = _host_serial()
                    summary = data["ports"]
                else:
                    summary = data if "错误" in data else _report(kind, data, self.topic)
            except Exception:
                summary = {"错误": "读取或汇总失败，本项未知。"}
            return {"来源": self.label, **deepcopy(summary)}

    def get_ros2_nodes(self):
        return self._read("nodes")

    def get_ros2_logs(self):
        return self._read("logs")

    def get_topic_frequency(self):
        return self._read("frequency")

    def get_can_status(self):
        if self._can is None:
            return {"来源": "本机选项", "状态": "未启用", "说明": "未开启 CAN 监听，无法判断总线状态。"}
        return self._can.read()

    def get_motor_status(self):
        return self._read("motors")

    def get_imu_data(self):
        return self._read("imu")

    def get_serial_status(self):
        return self._read("serial")
