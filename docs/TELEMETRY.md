# RoboPilot · 机器人遥测与只读排查

在项目目录中运行。前两条使用合成数据，第三条回放本地样例。无需密钥、真实设备或 ROS 2。

```powershell
.\.venv\Scripts\python.exe -m robopilot --telemetry demo --ask '检查电机和 IMU'
.\.venv\Scripts\python.exe -m robopilot --telemetry healthy --ask '检查电机和 IMU'
.\.venv\Scripts\python.exe -m robopilot --telemetry file --telemetry-file examples/telemetry.json --topic /imu/data --ask '检查电机和 IMU'
```

样例采用左右轮电机和 IMU，可以单独检查串口、ROS 2 或传感器。故障场景给出 USB 串口抖动、左轮反馈超时和 IMU 不稳。模拟串口最大收包间隔为 148 ms，IMU 话题在首末 2 秒间收到 81 条消息，即 40 Hz。正常场景为 201 条，即 100 Hz。两种频率只用于对照。驱动上报的三个状态是独立线索，不能证明彼此有因果关系。

## 接入方式

| 参数 | 实际观测范围 |
| --- | --- |
| `--telemetry host` | 串口工具只统计 Windows 注册串口数或 Linux 的 ttyUSB、ttyACM 候选设备数。未确认设备身份，ROS 2 读数显示未采集 |
| `--telemetry file --telemetry-file examples/telemetry.json` | 从本机文件读取设备驱动或桥接工具导出的遥测快照 |
| `--telemetry ros2` | 在已授权的 ROS 2 Jazzy 环境创建独立接收节点。每题订阅约 3 秒，不含节点初始化。ROS 会产生发现通信。需要当前 Python 能导入 `rclpy` 和相应消息包 |
| `--topic /imu/data` | 选择统计频率的话题，另可选 `/joint_states`、`/diagnostics`、`/rosout`、`/odom`、`/cmd_vel`。最后两者分别按 Odometry 和 Twist 接收，仅计数 |
| `--can` | 独立开关。仅在调用 CAN 工具时被动监听 Linux 已配置的 `can0`，最多等 1 秒。即使使用模拟场景，此开关也指向本机真实接口。默认关闭 |

Agent 工具不打开串口、不发送 CAN 帧、不发布运动指令。只观察到 CAN 帧不能证明电机在线。在线模式会把工具返回的摘要发送给模型服务。保密环境请使用离线模式。

## 手动采集 USB 串口快照

[独立采集工具](../robopilot/serial_capture.py) 只能由人启动。先通过管线验证整个流程。下面两行会把模拟样例压成一行 NDJSON，写入新文件，再交给 Agent 诊断。全程不访问串口。

```powershell
Get-Content -Raw -Encoding utf8 -LiteralPath .\examples\telemetry.json | ConvertFrom-Json | ConvertTo-Json -Depth 6 -Compress | .\.venv\Scripts\python.exe -X utf8 -m robopilot.serial_capture --stdin --output .\telemetry-sample.json
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --telemetry-file .\telemetry-sample.json --ask '检查电机和 IMU'
```

采集器只处理收到的第一行。每行是一份 UTF-8 JSON 快照，必须有非空的 `driver` 或 `imu`，以换行符结束，含换行最多 8 KiB。读取超时参数为 3 秒。缺少换行、重复键、未知字段和自报来源都会被拒绝。只新建本地 `.json` 文件，重复运行需换文件名。输出不含原始日志、端口号或设备序列号。Agent 将生成文件显示为“本地遥测快照”，这个标签只说明读取途径，示例依旧是模拟数据。

**实物联调前请先确认串口归属，确保设备可安全复位。** `--port` 需要可选依赖 `pyserial`，只接受 [USB 枚举](https://pyserial.readthedocs.io/en/latest/tools.html#serial.tools.list_ports.comports) 能识别的 Windows COM 口或 Linux `/dev/ttyUSB*`、`/dev/ttyACM*`。USB 标识不能验证设备身份。程序不发送串口数据，但打开设备时系统或驱动可能短暂切换 [DTR/RTS](https://pyserial.readthedocs.io/en/latest/pyserial_api.html#serial.Serial.open)，导致控制器复位。请勿与正在使用该接口的控制程序争用串口。

确认安全且设备主动按上述协议上报后，才在相应环境单独运行 `python -m robopilot.serial_capture --port COM7 --baud 115200 --output capture.json`。Linux 示例端口为 `/dev/ttyUSB0`。请替换为实物端口和波特率。若已有串口桥接程序，优先让它导出快照，避免重复开口。

## 快照格式

参考 [telemetry.json](../examples/telemetry.json)。UTF-8 本地普通文件，最多 256 KiB。支持一个 JSON 对象，或每行一份完整快照的 JSONL 文件。只读取最后一个非空记录，末行损坏时返回错误。省略未测项，不要填零代替未知。

| 字段 | 数据约定 |
| --- | --- |
| `nodes`、`node_count` | 已发现的白名单节点名列表和总节点数。其余节点只计数，名单见 [ros_read.py](../robopilot/ros_read.py) |
| `logs` | `DEBUG INFO WARN ERROR FATAL OTHER` 分级计数和 `serial timeout imu` 关键词命中条数。命中可重叠 |
| `topics` | 每个话题存 `[样本数, 首末间隔毫秒]`。频率为 `1000 × (样本数 - 1) / 首末间隔毫秒`。少于两条或间隔为零时频率未知 |
| `driver` | `serial` 取 `ok/jitter/offline/missing/fault`，`left`、`right` 取 `ok/timeout/offline/fault`，`imu` 取 `stable/unstable/missing/fault`。另可填 `baud`、`max_gap_ms`、`left_rad_s`、`right_rad_s` |
| `imu` | `gyro_count` 和 `gyro_rms_rad_s` 表示角速度模长样本数及均方根，单位 rad/s。`accel_count` 和 `accel_mean_m_s2` 表示加速度模长样本数及平均值，单位 m/s² |

## ROS 2 字段映射

订阅 [Log](https://github.com/ros2/rcl_interfaces/blob/jazzy/rcl_interfaces/msg/Log.msg)、[Imu](https://github.com/ros2/common_interfaces/blob/jazzy/sensor_msgs/msg/Imu.msg)、[JointState](https://github.com/ros2/common_interfaces/blob/jazzy/sensor_msgs/msg/JointState.msg) 和 [DiagnosticArray](https://github.com/ros2/common_interfaces/blob/jazzy/diagnostic_msgs/msg/DiagnosticArray.msg)。日志按每条消息前 1024 个字符统计关键词，不返回正文、路径或设备编号。频率使用本机单调时钟记录消息到达时间，可能受丢包和调度影响。IMU 忽略协方差首项为 -1 的分量。

RoboPilot 的轮式电机样例从 `/joint_states` 中读取 `left_wheel_joint` 和 `right_wheel_joint` 的角速度。要接收串口、轮电机及 IMU 状态，驱动需在 `/diagnostics` 中提供名为 `robot/telemetry` 的状态，`values` 包含上表 `driver` 中的状态、波特率与收包间隔，值用字符串表示。旧驱动和其他命名需先适配。过期状态会被丢弃。缺少映射时，程序不会仅凭转速或加速度推断超时或不稳。即使设备没有这些驱动字段，节点、日志、话题频率和 IMU 样本仍可独立读取。

运行 `python -m unittest tests.test_telemetry tests.test_serial_capture` 可检查管线、快照解析、统计、超时和只读约束。物理串口、ROS 2 与 CAN 使用模拟传输测试，真实设备尚未联调。
