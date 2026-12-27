# RoboPilot

RoboPilot 是一款在终端运行的机器人运维助手。用中文提问，即可检查主机资源和系统日志、分析机器人遥测和训练曲线，并核对工具调用记录与采集到的读数。

**默认离线、只读，无需 API 密钥。** 设备未接入时会提示缺少哪些数据。程序不会驱动电机或重启服务。

[界面预览](docs/home.svg) · [部署指南](docs/DEPLOY.md) · [树莓派](docs/PI.md) · [ROS 2 与遥测](docs/TELEMETRY.md) · [训练分析](docs/METRICS.md) · [Ubuntu 验证报告](docs/UBUNTU_VALIDATION.md)

## 快速开始

在项目根目录打开终端。首次运行需联网安装依赖，之后只需执行对应平台的最后一行。

**Ubuntu 24.04** · Python 3.12 和 venv

```bash
python3 -m venv .venv
.venv/bin/python -I -m pip install --only-binary=:all: -r requirements.txt
./robopilot-ubuntu.sh
```

**Windows** · PowerShell 和 64 位 Python 3.14

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-windows.lock
.\RoboPilot.cmd
```

## 第一次诊断

在聊天框输入 `/sources` 查看可用数据源，再输入 `/check 检查系统日志和错误`。用 `/trace` 查看执行步骤，`/evidence` 核对读数，`/exit` 退出。

## 在线模型（可选）

Ubuntu 运行 `./robopilot-ubuntu.sh --live --provider openai`，Windows 双击 `RoboPilot-Online.cmd`。只在隐藏输入提示或专用密钥框中填写 API 密钥。在线提问会将问题、相关上下文和工具结果发给所选服务商，可能产生费用。

| 命令 | 用途 |
| --- | --- |
| `/refresh-models` | 向服务商获取模型列表 |
| `/models` | 查看本地模型列表 |
| `/model` | 核对请求的型号和接口返回的型号 |
| `/usage` | 查看本机用量与费用估算 |

连接失败时先看[代理与连接排查](docs/DEPLOY.md#代理与连接排查)。
