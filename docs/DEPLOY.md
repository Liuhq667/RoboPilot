# RoboPilot · 启动、验证与部署

## Ubuntu 启动

在项目根目录运行 `./robopilot-ubuntu.sh` 进入在线聊天，等同于 `./robopilot-ubuntu.sh --live --provider menu`。首次安装见[快速开始](../README.md#快速开始)。

1. 打开“管理 API”或“添加 API”，选择服务商，在专用密钥框输入密钥并核对接收主机。“测试连接”只查询模型目录，不保存密钥。
2. 点“保存”将密钥存入当前用户的桌面密钥环。保存时会查询模型目录，不发送聊天。返回聊天界面后，点输入框下方的型号选择模型。普通在线提问可能计费。
3. 下次无参数启动会恢复最近使用的连接和模型。目录为空或缓存已满 24 小时时会自动刷新。要移除本机连接及密钥，在“管理 API”中点“删除 API”并确认。服务商端的密钥仍有效。

**保存条件**　Ubuntu 桌面需要 `/usr/bin/python3`、`python3-gi`、`gir1.2-secret-1` 及提供 Secret Service 的已解锁密钥环。保存失败不会改用明文文件。连接名称、服务地址和模型目录等元数据位于 `$XDG_DATA_HOME/robopilot/`，未设置时位于 `~/.local/share/robopilot/`。

**命令行直连**　`./robopilot-ubuntu.sh --live --provider openai` 使用相应环境变量或终端隐藏输入。隐藏输入只在本次进程中有效，不会自动绑定菜单连接。若想下次自动恢复，请在菜单中另行添加并保存。请勿把密钥写入聊天框、启动参数或脚本。

**本地诊断**　运行 `./robopilot-ubuntu.sh --plain` 进入离线命令行。单独使用 `--ask` 或 `--eval` 不会开启在线模式。在线聊天中也可用 `/check` 本地排查。[`/h10`](H10.md) 和通过 `--training`、`--metrics`、`--sim2real` 接入的实验记录只在本机分析，结果不进入模型上下文或问答归档。普通聊天可能发送手动输入的内容，勿粘贴个人数据。

### 代理与连接排查

聊天和模型列表查询共用启动终端的 `HTTPS_PROXY`，未设置时读取 `ALL_PROXY`。同名变量以小写为准。支持不含账号密码的 HTTP 代理，格式为 `http://主机:端口`。未配置代理或目标匹配 `NO_PROXY` 时直连。

程序通过 CONNECT 建立隧道，验证目标服务的 HTTPS 证书后才发送 API 请求。代理连接失败时不会自动重试或改走直连。调整代理后重新启动 RoboPilot，在聊天框输入 `/refresh-models` 查询目录，再用 `/models` 查看结果。

建立连接或校验证书失败时，程序会释放本次预算预留。请求已发出但未收到用量回执时，程序可能保留预估金额。实际费用以服务商账单为准。

## Windows 启动

首次解压或克隆项目时，请先按[快速开始](../README.md#快速开始)创建虚拟环境、安装依赖。

双击 [RoboPilot.cmd](../RoboPilot.cmd)，输入 `/sources` 核对数据源，然后发送 `检查 Windows 系统日志`。打开“执行记录”查看调用的工具，输入 `/evidence` 核对返回的摘要。只列出有权限读取的系统事件。没有连接机器人时，询问电机状态应提示缺少反馈。输入 `/exit` 退出。

| 入口 | 行为 |
| --- | --- |
| [RoboPilot-Online.cmd](../RoboPilot-Online.cmd) | 直接进入聊天，添加 API、选择模型或管理已有连接 |
| [RoboPilot.cmd](../RoboPilot.cmd) | 使用本地规则诊断，不需要 API Key。即使已经配置密钥，也不会自动切换到在线模型 |

两个启动脚本把本次进程的临时目录设为项目内的 `.robopilot/tmp/`，不修改系统环境变量。脚本均调用项目内的 `.venv\Scripts\python.exe`，不自动安装依赖。

### 添加、切换和删除 API

Windows 打开[在线入口](../RoboPilot-Online.cmd)直接进入[聊天首页](home.svg)。没有保存过连接时不显示任何厂商的可用模型，也不会发出网络请求。用 `/check` 可以先体验本地诊断。

1. 点输入框下方的“添加 API”，在[专用输入框](chooser.svg)填写密钥。密钥只显示掩码，自动识别在本机进行。若前缀不足以区分厂商或区域，请搜索并选择服务商。测试或保存前核对弹窗下方显示的服务商和接收主机。自定义接口才需要地址，模型名可选。
2. “测试连接”只向选中的服务请求模型目录，不保存连接或发送聊天。目录成功不代表推理或工具一定可用。测试可跳过。部分服务只开放聊天，没有目录权限，需核对官方模型 ID。
3. 点“保存”。程序向选定的厂商查询目录，将凭据写入 Windows 凭据管理器并回读核对。遇到 401 拒绝新增。内置厂商目录不可读时保留未验证的候选和提示。自定义地址未给型号且无法取得列表时，需补充型号。
4. 保存后回到聊天窗口。点输入框下方的模型名打开[模型列表](picker.svg)，搜索或按服务商浏览。点型号切换，点该行的 ☆ 收藏，点 ★ 取消收藏。重名连接按添加顺序编号，例如 DeepSeek、DeepSeek 2。同一连接切换型号保留上下文。切换 API 时清空旧对话和证据，未发送草稿按连接保留在进程内，切回时恢复。删除连接或退出后相应草稿消失。新连接的偏好和预算独立，请在设置中核对。
5. 重开程序会优先连接上次使用的型号。目录为空、时间异常或缓存已满 24 小时时会自动刷新该连接。也可点“刷新”或输入 `/refresh-models`。刷新失败保留旧清单。其他服务的密钥不会被拿来试错。
6. 右上角“管理 API”列出已保存的连接。窄窗口可从模型列表进入“管理 API”。点对应的“删除 API”，核对连接名和服务商，再点“确认删除”。默认焦点为“取消”。确认后只清除该连接与本机对应凭据，不会撤销服务商的 Key 或删除其他连接、环境变量、独立凭据、用量和历史。其他已打开窗口若在使用该连接，也应一并关闭。
7. `/model` 查看连接保存状态、请求型号和最近一次回复中的接口声明，`/model 模型ID` 可指定同服务下的其他 ID。点击“设置”配置[深度思考](MODELS.md)与[用量预算](USAGE.md)。

| 模型旁的标签 | 依据 |
| --- | --- |
| 曾成功调用 | 该连接用这个 ID 完成过在线问答 |
| 接口列出 | 目录里有这个 ID，尚未记录成功问答 |
| 未验证 | 内置候选、手填 ID 或缺少来源记录的旧缓存 |

自定义接口需要可信的 HTTPS Base URL、OpenAI 兼容的 Chat Completions 和 Function Calling。可填写形如 `https://api.example.com/v1` 的地址，不能带密码、查询参数或 Key。模型列表取自同一地址下的 `/models`。首次可留空模型 ID，由程序使用返回清单的首项。若没有可读取的目录，请填写该服务提供的准确型号。修改自定义地址后必须重新输入凭据。

部分服务无法列出全部模型。程序按 [DeepSeek](https://api-docs.deepseek.com/zh-cn/api/list-models/)、[OpenAI](https://developers.openai.com/api/reference/resources/models/methods/list) 等兼容格式读取清单，千问北京兼容路径不存在时会尝试同主机[百炼目录](https://help.aliyun.com/zh/model-studio/list-models)。清单限制读取页数并过滤明显不适用的模型。查询失败时可使用内置或手填候选。列出模型不代表账号一定有权限、余额或所需的工具调用能力。不同模型的费用以对应服务商为准。

**本机存储**　连接名称、服务地址、默认模型和模型清单保存在程序根目录下的 `.robopilot/connections.sqlite3`。项目在 `D:\agent` 时，连接库位于 `D:\agent\.robopilot\connections.sqlite3`。首次访问连接且目标文件不存在时，程序会尝试从旧的 `%LOCALAPPDATA%\RoboPilot\connections.sqlite3` 只读复制记录。原文件保留，不复制凭据。请勿把 `.robopilot` 目录提交到仓库。

API Key 单独保存在当前用户的 Windows 凭据管理器，使用 [CRED_PERSIST_LOCAL_MACHINE](https://learn.microsoft.com/en-us/windows/win32/api/wincred/ns-wincred-credentialw)。凭据存储由操作系统管理。换电脑或 Windows 用户后需重新添加。复制项目或源码包不会带上密钥。请使用个人 Windows 账号打开在线入口。

在线请求会把问题、近期对话、当前连接的固定偏好、最多三条匹配的分类记忆、技能摘要和所选工具结果发送给服务商。离线和不同已保存连接的记忆彼此分开。默认保留 `/remember` 显式写入的记录、设置和用量。使用 `--save-history` 可额外归档对话。`--stateless` 使用独立的内存数据库，无法读取持久月预算，退出即丢失本次用量。该参数不清除单独管理的连接及凭据。项目数据库位于 `.robopilot/memory.sqlite3`，请把它视为私人文件。`/check` 不调用云端，也不会自动进入后续提问。


### 命令行的独立凭据

若使用命令行直连（不加入聊天界面的已保存列表），希望下次直连自动识别 DeepSeek 凭据，可在项目目录运行下面的命令，按隐藏提示输入密钥。该操作会在当前 Windows 用户的凭据管理器中保存或替换专用条目。

```powershell
.\.venv\Scripts\python.exe -m robopilot --provider deepseek --key set
```

如需移除该条目，运行 `.\.venv\Scripts\python.exe -m robopilot --provider deepseek --key delete`。已设置的环境变量仍优先生效。

`.\.venv\Scripts\python.exe -m robopilot --live --provider auto` 检查内置服务环境变量和旧版专用凭据。有多家或没有配置时需要手动选择。使用新保存的 API 请运行 `.\.venv\Scripts\python.exe -m robopilot --live --provider menu`。识别到配置无法保证密钥有效或账户有余额。

## 在另一台 Windows 电脑复现

复制项目源码和依赖清单，排除 `.venv`、`.robopilot`、`.env` 和私人资料。在新副本的项目根目录打开 PowerShell。最后两条命令用于开发测试，需要完整的 `tests` 目录。以下操作要求已安装 64 位 Python 3.14 和 Windows Python 启动器。安装依赖时需要访问软件包源。

```powershell
New-Item -ItemType Directory -Force .\.robopilot\tmp | Out-Null
$env:TEMP = $env:TMP = $env:TMPDIR = (Resolve-Path .\.robopilot\tmp).Path
$env:PIP_CACHE_DIR = Join-Path $PWD '.robopilot\pip-cache'
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-windows.lock
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m unittest -q
.\.venv\Scripts\python.exe -X utf8 -m robopilot --eval
```

[requirements-windows.lock](../requirements-windows.lock) 固定本机虚拟环境中直接和间接依赖的版本，不含安装包哈希。[requirements.txt](../requirements.txt) 只固定直接依赖，跨平台重建时由 pip 解析间接依赖。Windows 凭据模块 `pywin32` 仅在 Windows 安装。

## 无交互验证

这些命令使用本地工具，不请求在线模型。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --ask '/sources'
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --ask '/check'
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --ask '/check 检查系统日志和错误'
.\.venv\Scripts\python.exe -X utf8 -m robopilot --stateless --ask '/check 检查电机'
```

`/check` 单独使用时只检查 CPU、内存、温度和错误日志。指定 `--log-file`、`--telemetry-file`、`--training` 等数据来源后，只对已选来源进行相应分析。额外使用主机日志或串口时分别显式指定 `--logs host`、`--telemetry host`。`--logs off` 和 `--telemetry off` 可关闭相应来源。详情见[系统日志](SYSTEM.md)、[机器人状态](ROBOT.md)、[遥测数据](TELEMETRY.md)和[训练摘要](LOCOMOTION.md)。

`--eval` 只供源码仓库内的离线回归测试，测试资料和正式输入隔离。测试通过率和耗时不能代表在线模型的准确率、网络延迟或实机可靠性。命令行会拒绝把项目的测试目录用作正常输入。

## Docker 部署

[Dockerfile](../Dockerfile) 使用 [官方 Python 3.14 slim 镜像](https://hub.docker.com/_/python) 和非 root 运行用户。Linux x86-64 的 [FAISS](https://pypi.org/project/faiss-cpu/1.16.1/#files) 与 [NumPy](https://pypi.org/project/numpy/2.5.5/#files) 有适配的二进制包。构建需要联网获取镜像、系统库和 Python 包。构建时检查依赖、导入关键模块并验证数据源与帮助命令。

[构建上下文白名单](../.dockerignore)只收录运行代码、依赖清单、内置知识和技能。测试集、测试数据、私人文件均不打入镜像。新增生产模块时，请同步更新 [Docker 构建上下文](https://docs.docker.com/build/concepts/context/#dockerignore-files) 和 Dockerfile 的 `COPY` 清单。

在已安装 Docker 且使用 Linux 容器的环境中，从项目根目录运行以下命令。构建后可用 `--network none` 禁用外部联网。

```powershell
docker build -t robopilot:local .
docker run --rm --network none robopilot:local --stateless --ask '/sources'
docker run --rm --network none robopilot:local --stateless --ask '检查磁盘剩余空间'
docker run --rm -it --network none robopilot:local --stateless
```

若希望重启后仍能读取显式记忆，可挂载 [Docker 命名卷](https://docs.docker.com/engine/storage/volumes/)。在同一台机器上重复使用相同卷名即可共享这份独立数据库。

```powershell
docker run --rm -it --network none --mount type=volume,source=robopilot-data,target=/app/.robopilot robopilot:local
```

容器内的电脑工具看到的是 Linux 容器环境。需要读取本机 Windows 显卡、盘符或专用凭据时，请使用 Windows 入口。基础镜像没有预装 ROS 2，也没有挂载物理总线。当前开发机没有 Docker CLI，镜像构建和容器启动尚未实测。
