# RoboPilot · 通用机器人运维 Agent

从自然语言问题出发，按需读取主机、系统日志、机器人状态或训练摘要，给出带来源的诊断。默认只读。程序不会清理磁盘、重启服务、训练模型或驱动电机。

## 快速开始

在 Windows 上安装 64 位 Python 3.14 和 Python 启动器。解压源码或克隆仓库后，在包含 `README.md` 的目录打开 PowerShell。安装依赖需要联网，离线诊断无需密钥。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-windows.lock
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --ask '机器人诊断'
```

首次诊断使用模拟数据。预期 10 个电机中有 8 个应答，左臂 3、4 号未应答。跟着[一次机器人诊断的完整流程](docs/WALKTHROUGH.md)切换到正常样例，对照工具选择和诊断结论。Linux ARM64 用户请参考[树莓派部署](docs/PI.md)。

## 交互界面

![RoboPilot 对话首页](docs/home.svg)

**[在线启动](RoboPilot-Online.cmd)**　直接进入聊天。初次使用点下方[添加 API](docs/chooser.svg)，只在专用输入框中粘贴密钥。核对服务商后点“保存”。无需预先填写内置型号。点输入框下方的型号即可切换，重启会恢复上次使用的连接。点“管理 API”可删除。详见[添加与管理](docs/DEPLOY.md)。

**[离线启动](RoboPilot.cmd)**　输入 `/check 机器人诊断` 再输入 `/evidence`，对照模拟故障与证据。输入 `/sample healthy` 后复测，最后用 `/sample demo` 切回。更多[试用题与参考答案](docs/TESTING.md)。

发送后可以看到当前步骤。点“执行记录”查看本轮计划与工具调用，点“停止”取消后续步骤。已经发出的请求仍可能计费。点“新对话”清空本轮上下文并保留未发送的草稿。

粘贴多行报错会将各行合并为一条可编辑的问题。发送前请去掉私人路径、密钥和其他敏感信息，整条问题限 4000 字。

### 0.6.0 试用路径

| 想试的能力 | 输入或入口 | 观察重点 |
| --- | --- | --- |
| [动态排查](docs/AGENT.md) | `/check 机器人突然失去平衡`，再输入 `/plan` | 比较模拟故障和正常场景下的补查步骤 |
| [长期记忆](docs/AGENT.md) | `/remember 设备 训练机 = RTX 4060`，再输入 `/recall 显卡` | 按连接隔离，重复写入同类同名记录会更新 |
| [训练曲线](docs/METRICS.md) | `/check YOLO 训练曲线` 或 `/check PPO 训练曲线` | 训练和验证损失是否背离，奖励和跌倒率是否同时上升 |
| [仿真到实机](docs/SIM2REAL.md) | `/check Sim2Real 检查` | 对比观测顺序、动作尺度、控制周期与时延 |
| [本地 MCP](docs/MCP.md) | 用 `--mcp examples/mcp.json` 启动后输入 `/mcp mcp_demo_health` | 用独立进程读取演示站点的模拟状态 |

在输入框里直接描述现象即可。用 `/check` 加问题可强制本地诊断。训练和迁移示例默认使用合成数据，分析自己的文件前先用 `/sources` 核对来源。

## 架构和阅读顺序

```text
RoboPilot-Online.cmd  /  RoboPilot.cmd  /  robopilot-pi.sh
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
| 训练运行分析 | [训练摘要](robopilot/training.py) · [样例](examples/training.json) · [指标口径](docs/LOCOMOTION.md) |
| 知识库和 Skills | [检索实现](robopilot/knowledge.py) · [参考资料](knowledge/) · [技能步骤](skills/) · [扩展说明](docs/KNOWLEDGE.md) |
| 回归验证 | [自动化测试](tests/) · [内置离线验收](robopilot/evaluation.py) · [手动试用](docs/TESTING.md) |

## 使用和扩展

- **连接与费用**　[模型列表](docs/picker.svg)支持搜索和收藏。[设置](docs/settings.svg)可设深度思考、每题模型和工具次数、单次输出与月预算。次数填 0 表示不限，单次输出默认 4096 Token。月预算默认关闭。在线请求可能计费，[本机用量估算](docs/USAGE.md)以服务商账单为准。
- **接入设备**　先用 `/sources` 核对数据源。[终端首页](docs/home.svg)无账户即可打开，文档中的模型清单使用示例连接。默认启动时，主机读数来自运行进程的电脑，日志、关节和遥测使用样例。详见[状态快照](docs/ROBOT.md)、[遥测和 ROS 2](docs/TELEMETRY.md)、[树莓派](docs/PI.md)。实机需要另行联调。
- **新增工具**　先写只读函数与测试，在 [registry](robopilot/tools.py) 或 [Sources.functions](robopilot/operations.py) 登记能力与参数。需要离线支持时再添加规则和示例。用 `/tools` 检查注册，验证缺数据、异常和重复调用。
- **本地文件**　`.venv/` 是运行环境，`.robopilot/` 存放本项目的偏好、计量和可选归档。连接目录及 Windows 凭据单独存放。跨设备部署只复制项目源码和公开样例。

在项目根目录运行以下命令可做离线验证。环境安装和 Docker 用法见[部署说明](docs/DEPLOY.md)。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest -q
.\.venv\Scripts\python.exe -B -X utf8 -m robopilot --eval
```

`--eval --json` 输出可解析的[离线验收报告](docs/TESTING.md)。这些用例验证本地规则和工具流程。云端模型能力、树莓派性能和真实设备的可靠性需要单独评测。

在项目根目录执行 `python tools/package_source.py` 可生成源码 ZIP 和 SHA-256 校验文件。打包只收录清单中的文件，会去除 Python 注释和文档字符串，并校验程序结构。公开示例若被替换成自己的数据，请先还原再打包。
