# RoboPilot

RoboPilot 是一款在终端运行的机器人运维助手。用中文提问，即可检查主机资源和系统日志、分析机器人遥测和训练曲线，并核对工具调用记录与采集到的读数。

**本地诊断只读，无需 API 密钥。** 设备未接入时会提示缺少哪些数据。程序不会驱动电机或重启服务。

[界面预览](docs/home.svg) · [部署指南](docs/DEPLOY.md) · [树莓派](docs/PI.md) · [ROS 2 与遥测](docs/TELEMETRY.md) · [训练分析](docs/METRICS.md) · [性能实测](docs/PERFORMANCE.md) · [测试指南](docs/TESTING.md)

## 快速开始

在项目根目录打开终端。首次运行需联网安装依赖，之后只需执行对应平台的最后一行。

**Ubuntu 24.04** · Python 3.12 和 venv

```bash
python3 -m venv .venv
.venv/bin/python -I -m pip install --only-binary=:all: -r requirements.txt
./robopilot-ubuntu.sh
```

无参数启动进入在线聊天。首次使用点“添加 API”，选择服务商，在密钥框输入密钥并点“保存”，再选择模型。密钥存入[桌面密钥环](docs/DEPLOY.md#ubuntu-启动)，下次启动恢复最近的连接和模型。仅在本地排查请运行 `./robopilot-ubuntu.sh --plain`。

**Windows** · PowerShell 和 64 位 Python 3.14

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-windows.lock
.\RoboPilot.cmd
```

## 第一次诊断

在聊天框输入 `/sources` 查看可用数据源，再输入 `/check 检查系统日志和错误`。用 `/trace` 查看执行步骤，`/evidence` 核对读数，`/exit` 退出。

用 `/project 项目目录` [从 Python 源码识别强化学习框架](docs/PROJECTS.md)，用 `/project env` 核对依赖。先用 `/project preview` 在本机预览技术特征，`/project ai` 才会发给在线模型复核，可能计费。

训练摘要、曲线与仿真对照只在本机分析，结果不进入聊天历史或归档。接入 [EvoBot-H10](docs/H10.md) 后，用 `/h10` 在本机分析训练与评测结果，`/h10 list` 查看实验列表。

## 跟着源码学

聊天框输入 `/learn` 查看目录，`/learn 1` 从第一章开始，`/learn next` 继续。课程常驻本机，无需模型。也可直接阅读 [API 与执行循环](docs/LEARN_01.md)、[规划与记忆](docs/LEARN_06.md)、[工具与训练](docs/LEARN_11.md)、[部署与复盘](docs/LEARN_16.md)。

在项目根目录运行 `.venv/bin/python -B -m tools.build_course` 可生成本地阅读页 `dist/RoboPilot-Guide.html`，带目录、搜索和源码链接。

## 在线模型（可选）

Ubuntu 直接运行 `./robopilot-ubuntu.sh`，Windows 双击 `RoboPilot-Online.cmd`。可在“管理 API”中添加或删除连接。普通在线提问会将问题、相关上下文和允许的工具结果发给所选服务商，可能产生费用。请勿粘贴密钥或私人数据。

| 命令 | 用途 |
| --- | --- |
| `/refresh-models` | 向服务商获取模型列表 |
| `/models` | 查看本地模型列表 |
| `/model` | 核对请求的型号和接口返回的型号 |
| `/usage` | 查看本机用量与费用估算 |

连接失败时先看[代理与连接排查](docs/DEPLOY.md#代理与连接排查)。
