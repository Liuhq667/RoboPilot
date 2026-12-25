# RoboPilot · 机器人状态与诊断

在项目目录打开 PowerShell，先对比两个可重复的例子。这里都使用合成数据，无需 API Key，也不会访问机器人。

```powershell
.\.venv\Scripts\python.exe -m robopilot --robot demo --ask '机器人诊断'
.\.venv\Scripts\python.exe -m robopilot --robot healthy --ask '机器人诊断'
```

| 场景 | 应答数 / 已采集数 | 本地规则的判断 |
| --- | --- | --- |
| `demo` | 8/10 | CANable 设备节点缺失，左臂 3、4 未应答，末端配置 `none` 与预期 `revo2` 不一致 |
| `healthy` | 10/10 | 设备节点存在，末端匹配，已检项目未见异常 |

故障例子把视频中的几种现象组合到同一份教学数据里，用于逐条验证规则。三条线索互相独立。设备节点缺失可能影响程序定位接口，单次未应答也可能有多种原因。这里没有证据证明其中一条导致了另外两条。

## 先读懂一个工具

[robot.py](../robopilot/robot.py) 中的 `Robot` 代表一个问题选定的观测来源。可以跳过大模型，直接看原始判断。

```powershell
.\.venv\Scripts\python.exe -c "from robopilot.robot import Robot; r = Robot(); print(r.read()); print(r.diagnose())"
```

1. `read()` 只采集一次。即使模型又调用 `diagnose()`，也会复用相同快照，避免两次读数来自不同时间。
2. `_summary()` 筛选字段并计算应答数。某个电机明确返回 `false` 才计为未应答，未采集或 `null` 则单列。例如只收到 `L1=true` 时，应答为 1/1，另有 9 个关节未知。
3. `diagnose()` 运行确定性规则。任一明确异常都会被报告。数据不全且没有明确异常时，结论是“证据不足”。全部检查通过时，结论仅限当前快照覆盖的项目。工具不判定设备可安全运动。

## 用自己的离线快照复现问题

```powershell
.\.venv\Scripts\python.exe -m robopilot --robot file --snapshot examples/robot.json --ask '机器人诊断'
```

[示例文件](../examples/robot.json) 是一个平铺的 UTF-8 JSON 对象，最多 8 KiB。启动时指定本地普通文件。模型无法指定路径。文件中的数值按历史观测解释，采集时间和真实性由提供方核对。

| 字段 | 允许值与含义 |
| --- | --- |
| `canable` | `true` 表示发现约定的设备节点，`false` 表示明确缺失 |
| `L1` 到 `L4`、`R1` 到 `R4`、`H1`、`H2` | 左臂、右臂、头部的项目编号。`true` 为收到应答，`false` 为已检查但未应答 |
| `configured_hand`、`expected_hand` | 现有配置与设备清单中的预期值，当前支持 `"none"` 和 `"revo2"` |

每个字段都可缺省或设为 `null` 表示未知。未知字段、重复键、错误类型和越界大小会被拒绝。编号是本项目的约定，接入其他机型前需根据它的设备清单映射。不要把未检查的关节填成 `false`。

## 选用 ROS 2

在已经授权接入的 ROS 2 环境中，使用能同时导入项目依赖、`rclpy` 和 `diagnostic_msgs` 的 Python，并确认 ROS 域与目标发布方一致。以下示例供已配置好的 Linux 终端使用。

```bash
python -m robopilot --robot ros2 --ask '机器人诊断'
```

适配器创建独立的 `robopilot_reader` 节点，按 [rclpy 的传感器 QoS 配置](https://github.com/ros2/rclpy/blob/jazzy/rclpy/rclpy/qos.py) 订阅 `/diagnostics`。等待首条 [DiagnosticArray](https://github.com/ros2/common_interfaces/blob/jazzy/diagnostic_msgs/msg/DiagnosticArray.msg) 消息最多 3 秒，不含节点初始化。ROS 2 会产生网络发现等通信。本程序没有运动指令发布器，也不调用机器人控制服务。

- 标准消息只汇总当前这一帧中 [DiagnosticStatus](https://github.com/ros2/common_interfaces/blob/jazzy/diagnostic_msgs/msg/DiagnosticStatus.msg) 的四个等级。最多处理 256 项。错误、警告会触发排查建议，`STALE` 表示数据过期。多个发布者的消息不会合并。这里只依据消息等级，未验证发布者身份或消息时间戳。
- 需要定位具体关节时，现场已有的发布端需将同一时刻的读数映射到一条 `name=robopilot/snapshot` 的状态。其 `values` 使用上表的键，布尔值编码为小写字符串 `"true"`、`"false"`，缺失项直接省略。过期状态中的字段不会用于诊断。该映射是本项目约定，ROS 2 并未标准化这些键。
- 工具结果不包含原始消息、设备唯一标识、任意状态名称、自由文本或本地路径。超时、缺少 ROS 2 包、消息异常都会返回错误，不会自动切换到模拟场景。

## 选用 SocketCAN

仅在已获授权且已配置好 `can0` 的 Linux 主机上运行。

```bash
python -m robopilot --robot socketcan --ask '机器人诊断'
```

适配器通过 [Python CAN_RAW 套接字](https://docs.python.org/3/library/socket.html#socket.AF_CAN) 等待首个经典 CAN 帧，最长 1 秒。它只报告是否观察到帧，不发送探测帧、不保存 ID 或载荷、不配置接口，也不解析厂商私有协议。[Linux SocketCAN 的本机回环机制](https://docs.kernel.org/networking/can.html#local-loopback-of-sent-frames) 意味着观察到帧不足以证明某个电机在线。同样，短时间无帧也不足以判定掉线。需要电机级诊断时，使用带关节映射的离线快照或 ROS 2 数据。

## 验证范围

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest tests.test_robot -v
```

测试覆盖合成快照、读本地文件、异常输入、过期数据、订阅与资源释放、接收超时和只读行为。ROS 2 与 SocketCAN 使用替身验证适配器，尚未在真实总线或机器人上联调。若启用在线模型，选中的工具摘要会随对话发送给模型服务。敏感现场应保留在离线环境中。
