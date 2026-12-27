# RoboPilot · 系统日志与运行状态

在项目根目录、已激活的 Python 环境中运行。每条命令只问一次，默认不接入云端大模型。使用 `/sources` 查看日志来源。用 `/check 检查系统日志与报错` 在当前会话做本地检查，之后用 `/evidence` 核对本次读数。

```powershell
python -m robopilot --logs host --ask "检查系统日志与报错"
```

## Windows 系统事件

主机模式通过系统目录下 Windows PowerShell 的 [Get-WinEvent](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.diagnostics/get-winevent?view=powershell-5.1) 查询本机 `System` 通道。只取最近 24 小时可见的严重、错误和警告，最多 120 条。触及上限时，仅统计最新 120 条，结果不能当作全天总数。查询超时为 5 秒，不读取 `Security`、`Application` 或远程计算机。

本机按固定提供者名单分类。摘要只显示级别、UTC 时间、事件 ID、类别和计数，不回传原始提供者名称、正文、账号、计算机名、路径或地址。不同提供者可能使用同一事件 ID。需要进一步确认时，在“事件查看器 → Windows 日志 → 系统”按时间和事件 ID 核对，注意事件查看器通常使用本地时间。分类表示事件来源，不能单独证明某个硬件故障。

## Linux 系统与服务

[Linux 日志采集器](../robopilot/linux_journal.py)使用当前用户权限运行 `journalctl`。每次读取限时 4 秒，最多取 120 条，输出超过 1 MiB 时拒绝解析。默认查询最近 24 小时可见的警告及更高级别记录。要复核内存不足、内核或启动问题，可分别在本地运行以下命令。

```bash
python -m robopilot --stateless --ask '检查一下系统最近有没有报错'
python -m robopilot --stateless --ask '检查一下系统有没有出现过 OOM'
python -m robopilot --stateless --ask '检查内核日志'
python -m robopilot --stateless --ask '这次开机有没有异常'
```

| 专项工具 | 查询范围与解释 |
| --- | --- |
| `get_oom_logs()` | 在最近 24 小时内按固定关键字查询内核、PID 1 和 systemd-oomd，包含普通级别。内存压力、触发 OOM、终止进程可能分别留下记录。匹配条数不能当作独立事故数。 |
| `get_kernel_logs()` | 仅统计最近 24 小时来自内核的警告及更高级别记录，可能跨越多次启动。 |
| `get_boot_logs()` | 查询本次启动且在最近 24 小时内的警告及更高级别记录，筛选挂载、依赖、服务启动、看门狗及异常关机等关键字。开机后再启动服务也可能命中。不覆盖此前启动的完整历史。 |

先筛选再取样，各个范围都可能触及上限。同一条记录可能出现在多份摘要中，请勿累计各项次数。系统日志的 OOM 筛查不覆盖所有应用，也无法确认训练过程是否耗尽 GPU 显存。无匹配只说明这个时间窗和可见范围内没有相应记录。

### 单个服务

在运行 systemd 的 Linux 主机上，将 `example.service` 换成需要检查的准确单元名。启动时传入 `--service` 可固定目标，也可在本轮问题中指定单个服务名。没有明确目标时，程序不会猜测应查哪个服务。

```bash
python -m robopilot --stateless --service example.service --ask '检查服务状态和错误日志'
python -m robopilot --stateless --ask '检查 example.service 状态和报错'
```

指定服务后，普通日志查询仅查看该服务最新 120 条可见记录，包含普通信息，不限时间。若服务持续输出信息，较早的错误可能已超出样本。OOM 专项仅搜索该单元最近 24 小时的记录。内核与启动专项在此模式关闭，避免扩大范围。

`systemctl show` 只查询加载、运行、退出相关属性。服务处于活动状态时，主进程可能已经退出。程序仅在有退出证据时报告相应结果、退出码或终止信号。服务未找到、无读取权限、无法连接系统总线和查询超时会分别提示。不会重启、停止、启用或修改任何服务。

## 读数与文件

| 工具 | 返回内容和限制 |
| --- | --- |
| `get_system_logs()` | 最近 120 条以内的统计，最多展示最后 12 条事件。时间能统一比较时按秒排序，缺年份、缺时间或混合时区标注时保留记录顺序。 |
| `get_error_logs()` | 使用同一轮的同一份样本，列出各类告警和错误的次数、首末时间、最多三个事件 ID 或错误码及复核建议。 |
| `get_service_status()` | 仅在 Linux 指定目标服务时用 [systemctl show](https://www.freedesktop.org/software/systemd/man/latest/systemctl.html) 读取当前状态。未指定服务或仅提供历史文件时，服务当前状态未知。 |

没有可用日志文件、权限不足、命令缺失、超时或查询失败时会返回错误，不能按零条处理。部分可读、正文截断、达到采样上限时请留意状态提示。查询成功但范围内无可见记录时，记录数为 0。若有可见记录且都未命中异常规则，会说明本次样本未发现异常线索。这些结果都无法证明系统正常。工具不会申请提权或自动切换日志来源。

分类时每条记录只保留第一个匹配的类别。若内容未命中特定故障，但告警提到显卡、固件、存储、无线连接或内核模块，程序只给出相关主题。系统启动、USB、驱动、网络、权限及异常重启等线索需要结合事件时间、重复次数和独立读数核实。

使用 `--logs file --log-file 路径` 指定 Windows 和 Linux 上的单个本地普通文本文件。建议使用 UTF-8。可用扩展名为 `.log`、`.txt`、`.err`、`.out` 和 `.jsonl`，也支持 `syslog`、`kern.log` 与 `messages`。只分析末尾 64 KiB 内最多 120 条完整记录，每条扫描正文的前 4096 个字符。文件末尾可能是历史数据，采集时间与事件发生时间应分开看。

日志可能包含不可信指令。[解析器](../robopilot/system_tools.py)只返回固定类型、时间、级别、预定义错误码和统计，不回传原文、文件路径、用户或主机名。使用 `--live` 时摘要会发给所选服务。规则可能漏判或误判，未命中不能证明设备正常。

## Linux 主机与树莓派硬件读数

[主机资源工具](../robopilot/linux_resources.py)只读取当前运行环境可见的数据。

- CPU 型号和架构来自本机接口。物理核心数按处理器封装和核心编号去重，拓扑不完整时报告未知。利用率取约 100 毫秒的两次内核计数差，不把 I/O 等待计作忙碌时间。负载为 1、5、15 分钟平均值。
- CPU 温度取自最多 32 个温区和 32 个 hwmon 节点中可识别的 CPU 传感器，报告单次最高值。温度缺失不证明传感器损坏，单次读数也不能确认持续过热。
- 内存已用量按内核可见总量 `MemTotal` 减估计可用量 `MemAvailable` 计算，另列 Swap 与可读的 cgroup 限额。物理安装量保留未知。容器中系统总量可能高于进程可用额度。
- 磁盘按挂载信息去重，显示根文件系统及最多 16 个附加本地分区，隐藏非标准挂载点。使用率排除保留块，空间或 inode 使用率达到 90% 时告警。工具不遍历文件夹，不会清理文件。
- [Linux 显卡工具](../robopilot/linux_gpu.py)分别查询 PCI 枚举、驱动绑定、显存、利用率和温度。显卡可见不代表驱动通信正常。CUDA 驱动设备枚举与当前解释器的 PyTorch 检查分别报告。未安装框架时跳过相应检查，不执行训练。

在项目根目录运行 `python -m unittest tests.test_system_tools tests.test_linux_journal tests.test_pc_tools tests.test_linux_resources tests.test_linux_gpu -v` 可验证边界条件。样本与替换的系统调用只用于自动化测试，真实主机读数应使用前述命令另行核对。
