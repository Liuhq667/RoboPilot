# 在树莓派上运行 RoboPilot

目标环境为树莓派上的 Ubuntu 24.04 ARM64。仅查看本机状态或回放文件时，无需 ROS 2 或模型密钥。订阅话题时使用 [ROS 2 Jazzy 支持的 Ubuntu Noble ARM64 平台](https://github.com/ros-infrastructure/rep/blob/master/rep-2000.rst#jazzy-jalisco-may-2024---may-2029)。

## 1. 准备项目环境

将项目源码、依赖清单和文档复制到树莓派，保留脚本的 LF 换行。跳过 Windows 的 `.venv`、密钥和聊天数据库。在项目根目录用普通用户运行以下命令。系统需已有 `python3-venv`，安装项目依赖时需要访问软件源。

```sh
uname -m
/usr/bin/python3 --version
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements-pi.txt
.venv/bin/python -m pip check
```

预期架构为 `aarch64`，系统 Python 为 3.12。使用[与 ROS 2 二进制包匹配的系统解释器](https://github.com/ros2/ros2_documentation/blob/jazzy/source/How-To-Guides/Using-Python-Packages.rst)，通过 [`--system-site-packages`](https://docs.python.org/3.12/library/venv.html#creating-virtual-environments) 让虚拟环境能读取系统包。项目依赖装在 `.venv`。轻量依赖清单不要求 FAISS 或 NumPy，缺少时知识检索使用 Python 计算 TF-IDF。

## 2. 首次启动

```sh
sh robopilot-pi.sh --stateless --ask '/sources'
sh robopilot-pi.sh --stateless --ask '/check'
sh robopilot-pi.sh --stateless --ask '/check 检查电机'
```

第一条列出数据源，第二条在本机检查 CPU、内存、温度和错误日志。第三条在未配置电机反馈时应说明缺少数据，不能推断设备是否掉线。这些命令无需连接模型或机器人，也不会为普通主机体检启动 ROS 2、扫描串口或打开 CAN。

直接运行 `sh robopilot-pi.sh` 打开 Textual 界面。通过 SSH 访问时也可使用 `sh robopilot-pi.sh --plain`。输入 `/sources` 查看来源，`/evidence` 核对上次工具读数，`/exit` 退出。

## 3. 查看系统日志或已采集的文件

```sh
sh robopilot-pi.sh --stateless --ask '检查系统日志和错误'
sh robopilot-pi.sh --service robot.service --ask '检查服务状态和错误日志'
sh robopilot-pi.sh --log-file ./robot.log --ask '检查日志和报错'
sh robopilot-pi.sh --telemetry-file ./telemetry.json --ask '检查电机和 IMU'
```

- 默认按当前账号的权限查询近期系统告警。若指定服务，把 `robot.service` 换成实际存在且有权查看的 systemd 单元。没有权限时请使用获准读取的本地文件，详见[系统日志](SYSTEM.md)。
- 后两条命令分别读取指定的文本日志和遥测快照，请换成自己的路径。文件是历史记录，不能证明设备当前状态。指定日志文件不会自动连接硬件。
- 默认离线。开启 `--live` 后，提问和工具摘要可能发送到模型服务。请勿在启动参数或普通对话中粘贴密钥。

## 4. 订阅 ROS 2 话题（可选）

仅在已安装 Jazzy 且有权接入该 ROS 2 网络的终端中运行。先确认消息包在项目环境可导入，再选 `ros2` 来源。`/rosout` 消息和 Linux 系统日志是不同来源。

```sh
. /opt/ros/jazzy/setup.sh
.venv/bin/python -c 'import rclpy, diagnostic_msgs.msg, rcl_interfaces.msg, sensor_msgs.msg'
sh robopilot-pi.sh --telemetry ros2 --ask '检查 ROS 2 节点和日志'
sh robopilot-pi.sh --telemetry ros2 --topic /imu/data --ask '检查 IMU 和话题频率'
```

实际调用遥测工具时才创建接收节点，触发 ROS 2 发现通信。每次取样约 3 秒，日志统计只涵盖窗口内收到的 `/rosout` 消息，不回溯历史文件。未收到消息时先核对驱动是否发布、话题名和域配置。程序不发布运动指令，默认不监听 CAN。更多细节见[遥测与驱动字段约定](TELEMETRY.md)。实际板卡、服务权限和 ROS 2 网络仍需现场验证。
