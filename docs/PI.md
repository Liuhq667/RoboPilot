# 在树莓派上运行 RoboPilot

目标环境为树莓派上的 Ubuntu 24.04 ARM64。仅查看本机状态、回放文件和运行示例时，无需 ROS 2 或模型密钥。订阅话题时使用 [ROS 2 Jazzy 支持的 Ubuntu Noble ARM64 平台](https://github.com/ros-infrastructure/rep/blob/master/rep-2000.rst#jazzy-jalisco-may-2024---may-2029)。

## 1. 准备项目环境

将项目源码、示例和文档复制到树莓派，保留脚本的 LF 换行。跳过 Windows 的 `.venv`、密钥和聊天数据库。在项目根目录用普通用户运行以下命令。系统需已有 `python3-venv`，安装项目依赖时需要访问软件源。

```sh
uname -m
/usr/bin/python3 --version
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements-pi.txt
.venv/bin/python -m pip check
```

预期架构为 `aarch64`，系统 Python 为 3.12。使用[与 ROS 2 二进制包匹配的系统解释器](https://github.com/ros2/ros2_documentation/blob/jazzy/source/How-To-Guides/Using-Python-Packages.rst)，通过 [`--system-site-packages`](https://docs.python.org/3.12/library/venv.html#creating-virtual-environments) 让虚拟环境能读取系统包。项目依赖装在 `.venv`。轻量依赖清单不要求 FAISS 或 NumPy，缺少时知识检索使用 Python 计算 TF-IDF。

## 2. 首次离线验收

以下命令明确覆盖日志和遥测两个来源，`--stateless` 让会话数据库留在内存中。无需接入机器人。

```sh
sh robopilot-pi.sh --logs demo --telemetry demo --stateless --ask '/sources'
sh robopilot-pi.sh --logs demo --telemetry demo --stateless --ask '检查系统日志与报错'
sh robopilot-pi.sh --logs healthy --telemetry healthy --stateless --ask '检查系统日志与报错'
```

第一条应显示日志和遥测均来自模拟故障样例。第二条预期有 2 条警告和 4 条错误，可见左轮反馈超时。第三条预期两项都为 0。这只能验证示例链路。

## 3. 选择本机或文件

启动脚本默认使用 `--logs host --telemetry host`，仅在调用对应工具时采集。显式指定日志、遥测、机器人来源或文件时，脚本会把选择交给 RoboPilot 处理。只传遥测文件时不会额外查询主机日志。直接运行 `sh robopilot-pi.sh` 打开 Textual 界面，SSH 终端可用 `--plain`。输入 `/sources` 核对来源，`/check` 做本地体检，`/exit` 退出。

```sh
sh robopilot-pi.sh --plain
sh robopilot-pi.sh --service robot.service --ask '检查系统日志与报错、服务状态'
sh robopilot-pi.sh --logs file --log-file examples/robot-demo.log \
  --telemetry file --telemetry-file examples/telemetry.json --ask '/check'
```

- 把 `robot.service` 换成已授权查看的实际系统服务。本机日志只查询该服务。若权限不足或没有记录，保留未知，改用获准读取的本地文件。无需提权或修改用户组。详见[日志范围和过滤规则](SYSTEM.md)。
- `host` 遥测只统计串口候选设备，不打开串口，无法据此确认电机和 IMU 正常。CPU、内存、磁盘和温度始终指运行助手的主机。文件路径相对项目根目录。
- 默认离线，示例都不传 `--live`。显式开启在线模式后，提问和工具摘要可能发送到模型服务。请勿在启动参数或普通对话中粘贴密钥。

## 4. 订阅 ROS 2 话题（可选）

仅在已安装 Jazzy 且有权接入该 ROS 2 网络的终端中运行。先确认消息包在项目环境可导入，再选 `ros2` 来源。日志仍为本机目标服务。

```sh
. /opt/ros/jazzy/setup.sh
.venv/bin/python -c 'import rclpy, diagnostic_msgs.msg, rcl_interfaces.msg, sensor_msgs.msg'
sh robopilot-pi.sh --logs host --telemetry ros2 --topic /imu/data --ask '检查 IMU 和话题频率'
```

接收节点会产生 ROS 2 发现通信。未收到消息时先核对驱动是否发布、话题名和域配置。程序不发布运动指令，默认不监听 CAN。更多细节见[遥测与驱动字段约定](TELEMETRY.md)。实际板卡、服务权限和 ROS 2 网络仍需现场验证。
