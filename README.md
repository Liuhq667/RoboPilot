# RoboPilot · 通用机器人运维 Agent

从自然语言问题出发，按需读取主机、系统日志、机器人状态或训练摘要，给出带来源的诊断。默认只读。程序不会清理磁盘、重启服务、训练模型或驱动电机。

## 快速开始

### Ubuntu 24.04

已在项目根目录配置好环境时，运行 `./robopilot-ubuntu.sh` 即可进入本地聊天。若解压工具丢失了执行权限，可用 `sh robopilot-ubuntu.sh`。首次部署需 Python 3.12、venv 和可访问的 Python 包源。以下命令适用于新检出的项目。

```bash
python3 -m venv .venv
.venv/bin/python -I -m pip install --only-binary=:all: -r requirements.txt
.venv/bin/python -I -m pip check
./robopilot-ubuntu.sh --stateless --ask '只检查内存，不要检查其他设备'
./robopilot-ubuntu.sh
```

在聊天中输入 `/sources` 查看数据源。输入 `/check 检查系统最近有没有报错`，再用 `/trace` 查看调用顺序、`/evidence` 核对分类和时间范围。`/exit` 退出。也可在终端使用以下命令。

```bash
./robopilot-ubuntu.sh --plain
./robopilot-ubuntu.sh --stateless --ask '检查我的显卡和显存'
./robopilot-ubuntu.sh --stateless --ask '系统有没有出现过 OOM'
./robopilot-ubuntu.sh --stateless --ask '只看 CPU 温度'
```

无密钥时可使用全部本地检查。Linux 的 API 连接暂用环境变量或交互式隐藏输入，默认不访问云端。启动脚本只在子进程中清除 `PYTHONHOME` 和 `PYTHONPATH`，避免系统 ROS 包干扰独立环境。要接入已授权的 ROS 2 网络，请参阅[独立接入方式](docs/PI.md)，直接使用已配置的 Python 环境。轻量部署可使用 `requirements-pi.txt`，检索自动使用 Python 实现。详见[主机读数和日志](docs/SYSTEM.md)及[Ubuntu 验证报告](docs/UBUNTU_VALIDATION.md)。

### Windows

在 Windows 上安装 64 位 Python 3.14 和 Python 启动器。解压源码或克隆仓库后，在项目根目录打开 PowerShell。建议将项目解压到空间充足的数据盘。安装依赖需要联网，离线诊断无需密钥。

```powershell
New-Item -ItemType Directory -Force .\.robopilot\tmp | Out-Null
$env:TEMP = $env:TMP = $env:TMPDIR = (Resolve-Path .\.robopilot\tmp).Path
$env:PIP_CACHE_DIR = Join-Path $PWD '.robopilot\pip-cache'
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-windows.lock
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --ask '/check 检查磁盘剩余空间'
```

第一次诊断读取运行程序的主机。用 `/sources` 核对已启用的数据源，再按[读数核对步骤](docs/WALKTHROUGH.md)查看工具调用和返回值。Linux ARM64 用户请参考[树莓派部署](docs/PI.md)。

## 交互界面

![RoboPilot 对话首页](docs/home.svg)

**[在线启动](RoboPilot-Online.cmd)**　直接进入聊天。初次使用点下方[添加 API](docs/chooser.svg)，只在专用输入框中粘贴密钥。核对服务商后点“保存”。无需预先填写内置型号。点输入框下方的型号即可切换，重启会恢复上次使用的连接。点“管理 API”可删除。详见[添加与管理](docs/DEPLOY.md)。

**[离线启动](RoboPilot.cmd)**　输入 `/check 检查 Windows 系统日志`，再输入 `/evidence` 核对摘要。没有电机反馈时，[界面会直接提示缺少数据](docs/diagnosis.svg)。更多[试用题与核对方法](docs/TESTING.md)。

发送后可以看到当前步骤。点“执行记录”查看本轮计划与工具调用，点“停止”取消后续步骤。已经发出的请求仍可能计费。点“新对话”清空本轮上下文并保留未发送的草稿。

粘贴多行报错会将各行合并为一条可编辑的问题。发送前请去掉私人路径、密钥和其他敏感信息，整条问题限 4000 字。

### 0.8.0 试用路径

| 想试的能力 | 输入或入口 | 观察重点 |
| --- | --- | --- |
| [主机体检](docs/AGENT.md) | `/check`，再输入 `/trace` | CPU、内存、温度和系统错误日志。不会主动探测 ROS 或机器人 |
| [系统日志](docs/SYSTEM.md) | `/check 检查系统日志与错误` | Windows 只查 System 通道，Linux 使用 journal。留意时间范围、采样上限与读取权限 |
| [缺少设备](docs/TELEMETRY.md) | `/check 检查电机` | 没接入反馈时说明无法判断，串口可见也不能证明电机在线 |
| [长期记忆](docs/AGENT.md) | `/remember 设备 训练机 = RTX 4060`，再输入 `/recall 显卡` | 仅在这条信息符合实际时保存，按连接隔离 |
| [训练曲线](docs/METRICS.md) | 启动时用 `--metrics` 指定自己的 CSV，再输入 `/check PPO 训练曲线` | 结合奖励、跌倒率和训练步数看趋势 |
| [仿真到实机](docs/SIM2REAL.md) | 用 `--sim2real` 指定对照文件，输入 `/check Sim2Real 检查` | 对比观测顺序、动作尺度、控制周期与时延 |
| [本地 MCP](docs/MCP.md) | 用 `--mcp` 指定自己的配置，再输入 `/mcp` | 仅启用已配置、已审阅的工具 |

用 `/check` 加问题可强制本地诊断。先按当前平台、配置和提问筛选工具，再检查证据。缺少权限、接口或文件时会明确提示。测试数据只放在 `tests/fixtures/`，正式启动不加载，运行镜像不包含测试集。

## 架构和阅读顺序

```text
robopilot-ubuntu.sh  /  RoboPilot-Online.cmd  /  RoboPilot.cmd  /  robopilot-pi.sh
                        ↓
                robopilot/__main__.py
                 Textual 或命令行
                        ↓
                session.py  会话与路由
                 ├─ /usage、/history 等 → 本地 SQLite 与会话
                 └─ 普通问题、/check
                        ↓
                graph.py  LangGraph
         ┌──→ plan  选择下一步
         │      ├─ 在线 → meter → providers → transport → 所选 API
         │      ├─ 离线或 /check → offline 本地规则
         │      ├─ 已有结论 → finish → 显示回答与来源
         │      └─ 需要工具 → tools.validate 整批校验
         │                            ↓
         └── reflect 更新计划 ← execute 执行登记的工具
```

### 跟一遍“检查我的 C 盘”

1. [界面](robopilot/ui.py)把问题交给 [Session.ask](robopilot/session.py)。`/check C盘` 强制走本地规则。在线普通提问会带上最近的完整问答、当前连接的显式偏好、最多三条相关分类记忆和可用工具说明。
2. [run_turn](robopilot/graph.py) 为这一题建立状态图。模型可以直接回答，也可以请求一个或多个工具。假设请求了 `get_disk_info()`，程序会校验函数名、参数和调用编号。
3. [工具注册表](robopilot/tools.py)找到 [pc_tools.get_disk_info](robopilot/pc_tools.py)。Windows 下读取固定盘总容量、剩余空间，不遍历个人目录。模型拿到的是读数，单凭这些读数无法给文件夹占用排序。
4. 图把工具结果按调用编号回传，决定补查还是总结。同题同参数复用证据，一整批都没有新证据时转入总结。一次工具批次再总结，通常需要两次在线请求。用 `/trace` 查执行顺序，`/evidence` 查证据，`/usage` 核对计量。

### 按功能找代码

| 想改什么 | 主要文件 |
| --- | --- |
| 启动、终端布局、设置面板 | [入口](robopilot/__main__.py) · [UI](robopilot/ui.py) · [样式](robopilot/ui.tcss) · [设置](robopilot/settings_panel.py) |
| 连接、模型目录、收藏 | [添加和管理](robopilot/chooser.py) · [存取和删除](robopilot/profiles.py) · [同步](robopilot/catalog.py) · [选择器](robopilot/model_picker.py) |
| 多家 API、深度思考 | [厂商适配](robopilot/providers.py) · [HTTPS 传输](robopilot/transport.py) · [Responses](robopilot/openai_responses.py) · [型号说明](docs/MODELS.md) |
| 会话、上下文和工具循环 | [会话](robopilot/session.py) · [LangGraph](robopilot/graph.py) · [离线规则](robopilot/offline.py) · [校验与执行](robopilot/tools.py) |
| 记忆、输入保护、费用 | [SQLite](robopilot/memory.py) · [敏感信息检查](robopilot/privacy.py) · [计量](robopilot/meter.py) · [参考费率](robopilot/pricing.py) |
| CPU、GPU、磁盘、系统和日志 | [硬件](robopilot/pc_tools.py) · [运维工具与数据源](robopilot/operations.py) · [日志和服务](robopilot/system_tools.py) · [接入说明](docs/SYSTEM.md) |
| 机器人快照、串口、CAN、ROS 2 | [快照](robopilot/robot.py) · [遥测](robopilot/telemetry.py) · [ROS 2](robopilot/ros_read.py) · [串口采集](robopilot/serial_capture.py) |
| 训练运行分析 | [训练摘要](robopilot/training.py) · [训练曲线](docs/METRICS.md) · [指标口径](docs/LOCOMOTION.md) |
| 知识库和 Skills | [检索实现](robopilot/knowledge.py) · [参考资料](knowledge/) · [技能步骤](skills/) · [扩展说明](docs/KNOWLEDGE.md) |
| 回归验证 | [自动化测试](tests/) · [内置离线验收](tests/evaluation.py) · [手动试用](docs/TESTING.md) |

## 使用和扩展

- **连接与费用**　[模型列表](docs/picker.svg)支持搜索和收藏。[设置](docs/settings.svg)可设深度思考、每题模型和工具次数、单次输出与月预算。次数填 0 表示不限，单次输出默认 4096 Token。月预算默认关闭。在线请求可能计费，[本机用量估算](docs/USAGE.md)以服务商账单为准。
- **接入设备**　先用 `/sources` 核对数据源。[终端首页](docs/home.svg)无账户即可打开，模型列表截图展示内置的未验证候选。系统日志取自主机可见记录，关节和遥测要显式接入。详见[状态快照](docs/ROBOT.md)、[遥测和 ROS 2](docs/TELEMETRY.md)、[树莓派](docs/PI.md)。实机需要另行联调。
- **新增工具**　先写只读函数与测试，在 [registry](robopilot/tools.py) 或 [Sources.functions](robopilot/operations.py) 登记能力与参数。需要离线支持时再添加规则和示例。用 `/tools` 检查注册，验证缺数据、异常和重复调用。
- **本地文件**　`.venv/` 是运行环境，`.robopilot/` 存放连接目录、偏好、计量和可选归档。Windows 启动脚本将进程的临时目录设置在项目内，API Key 仍由当前用户的 Windows 凭据管理器保管。跨设备部署只复制源码，重新添加密钥。

在项目根目录运行以下命令可做离线验证。环境安装和 Docker 用法见[部署说明](docs/DEPLOY.md)。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest -q
.\.venv\Scripts\python.exe -B -X utf8 -m robopilot --eval
```

`--eval --json` 输出可解析的[离线验收报告](docs/TESTING.md)。这些用例验证本地规则和工具流程。云端模型能力、树莓派性能和真实设备的可靠性需要单独评测。

在项目根目录执行 `python tools/package_source.py` 可生成源码 ZIP 和 SHA-256 校验文件。打包只收录清单中的文件，会去除 Python 注释和文档字符串，并校验程序结构。新版回读校验通过后，自动清理同一 `dist/` 中版本更低、校验文件匹配且包内版本一致的源码包及其校验文件。不要把个人数据放进测试目录。
