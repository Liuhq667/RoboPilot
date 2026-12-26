from contextlib import ExitStack
import importlib.util
from math import hypot, isfinite, sqrt
from time import monotonic


TOPICS = ("/imu/data", "/joint_states", "/diagnostics", "/rosout", "/odom", "/cmd_vel")
NODES = ("serial_bridge", "motor_driver", "imu_filter", "robot_state_publisher",
         "joint_state_publisher", "controller_manager", "ekf_filter_node", "esp32_bridge")
LEVELS = {10: "DEBUG", 20: "INFO", 30: "WARN", 40: "ERROR", 50: "FATAL"}
KEYWORDS = {"serial": ("serial", "usb", "uart", "串口"),
            "timeout": ("timeout", "timed out", "超时"), "imu": ("imu", "惯性")}
READER = "robopilot_telemetry"


def available():
    try:
        return all(importlib.util.find_spec(name) is not None for name in
                   ("rclpy", "diagnostic_msgs", "rcl_interfaces", "sensor_msgs"))
    except (AttributeError, ImportError, OSError, ValueError):
        return False


def _driver(msg):
    if len(msg.status) > 256:
        return {}
    matches = [s for s in msg.status if s.name == "robot/telemetry"]
    if not matches:
        return None
    status = matches[0]
    if (len(matches) != 1 or len(status.values) > 32
            or status.level not in (0, 1, 2, b"\0", b"\1", b"\2")):
        return {}
    result = {}
    for pair in status.values:
        if pair.key in result or len(pair.value) > 32:
            return {}
        if pair.key in ("serial", "imu", "left", "right"):
            result[pair.key] = pair.value
        elif pair.key in ("baud", "max_gap_ms"):
            result[pair.key] = int(pair.value) if pair.key == "baud" else float(pair.value)
    return result


def _norm(vector):
    n = hypot(vector.x, vector.y, vector.z)
    return n if isfinite(n) and n <= 100000 else None


class Window:

    def __init__(self, topic):
        self.topic = topic
        self.count = 0
        self.last = self.first = 0.0
        self.logs = dict.fromkeys((*LEVELS.values(), "OTHER", *KEYWORDS), 0)
        self.driver = {}
        self.wheels = {}
        self.gyro_n = self.accel_n = 0
        self.gyro_sum_sq = self.accel_sum = 0.0

    def receive(self, topic, msg):
        if topic == self.topic:
            self.last = monotonic()
            if not self.count:
                self.first = self.last
            self.count += 1
        if topic == "/rosout":
            self.logs[LEVELS.get(msg.level, "OTHER")] += 1
            text = msg.msg[:1024].casefold()
            for key, words in KEYWORDS.items():
                self.logs[key] += int(any(word in text for word in words))
        elif topic == "/diagnostics":
            values = _driver(msg)
            if values is not None:
                self.driver = values
        elif topic == "/joint_states":
            self.wheels = {}
            if len(msg.name) == len(msg.velocity) <= 256:
                for side in ("left", "right"):
                    name = side + "_wheel_joint"
                    if msg.name.count(name) == 1:
                        value = msg.velocity[msg.name.index(name)]
                        if isfinite(value) and abs(value) <= 100000:
                            self.wheels[side + "_rad_s"] = value
        elif topic == "/imu/data":
            if msg.angular_velocity_covariance[0] != -1:
                gyro = _norm(msg.angular_velocity)
                if gyro is not None:
                    self.gyro_sum_sq += gyro ** 2
                    self.gyro_n += 1
            if msg.linear_acceleration_covariance[0] != -1:
                accel = _norm(msg.linear_acceleration)
                if accel is not None:
                    self.accel_sum += accel
                    self.accel_n += 1

    def snapshot(self, names):
        names = [n for n in names if n != READER]
        imu = {}
        if self.gyro_n:
            imu.update(gyro_count=self.gyro_n, gyro_rms_rad_s=sqrt(self.gyro_sum_sq / self.gyro_n))
        if self.accel_n:
            imu.update(accel_count=self.accel_n, accel_mean_m_s2=self.accel_sum / self.accel_n)
        return {
            "nodes": [name for name in NODES if name in names], "node_count": len(names),
            "logs": self.logs, "topics": {self.topic: [self.count, (self.last - self.first) * 1000]},
            "driver": {**self.driver, **self.wheels}, "imu": imu,
        }


def sample(topic):
    if topic not in TOPICS:
        raise ValueError
    from diagnostic_msgs.msg import DiagnosticArray
    from rcl_interfaces.msg import Log
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import Imu, JointState

    subscriptions = {"/imu/data": Imu, "/joint_states": JointState,
                     "/diagnostics": DiagnosticArray, "/rosout": Log}
    if topic == "/odom":
        from nav_msgs.msg import Odometry
        subscriptions[topic] = Odometry
    elif topic == "/cmd_vel":
        from geometry_msgs.msg import Twist
        subscriptions[topic] = Twist

    window = Window(topic)

    def receiver(name):
        def callback(msg):
            window.receive(name, msg)
        return callback

    with ExitStack() as cleanup:
        context = Context()
        context.init(args=[], initialize_logging=False)
        cleanup.callback(context.try_shutdown)
        node = Node(READER, context=context, use_global_arguments=False,
                    enable_rosout=False, start_parameter_services=False)
        cleanup.callback(node.destroy_node)
        for name, cls in subscriptions.items():
            node.create_subscription(cls, name, receiver(name), qos_profile_sensor_data)
        executor = SingleThreadedExecutor(context=context)
        cleanup.callback(executor.shutdown)
        executor.add_node(node)
        deadline = monotonic() + 3.0
        while (left := deadline - monotonic()) > 0:
            executor.spin_once(timeout_sec=left)
        return window.snapshot(node.get_node_names())
