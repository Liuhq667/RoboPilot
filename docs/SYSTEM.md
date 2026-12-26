# RoboPilot · 系统日志与运行状态

在项目根目录、已激活的 Python 环境中运行。每条命令只问一次，默认不接入云端大模型。使用 `/sources` 查看日志来源。用 `/check 检查系统日志与报错` 在当前会话做本地检查，之后用 `/evidence` 核对本次读数。

```powershell
python -m robopilot --logs host --ask "检查系统日志与报错"
```

## Windows 系统事件

主机模式通过系统目录下 Windows PowerShell 的 [Get-WinEvent](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.diagnostics/get-winevent?view=powershell-5.1) 查询本机 `System` 通道。只取最近 24 小时可见的严重、错误和警告，最多 120 条。触及上限时，仅统计最新 120 条，结果不能当作全天总数。查询超时为 5 秒，不读取 `Security`、`Application` 或远程计算机。

本机按固定提供者名单分类。摘要只显示级别、UTC 时间、事件 ID、类别和计数，不回传原始提供者名称、正文、账号、计算机名、路径或地址。不同提供者可能使用同一事件 ID。需要进一步确认时，在“事件查看器 → Windows 日志 → 系统”按时间和事件 ID 核对，注意事件查看器通常使用本地时间。分类表示事件来源，不能单独证明某个硬件故障。

## Linux 系统与服务

主机模式通过 [journalctl](https://www.freedesktop.org/software/systemd/man/latest/journalctl.html) 查询最近 24 小时可见的警告及更高级别记录，最多 120 条。若只关心一个服务，显式传入 `--service` 后仅看该服务最新 120 条可见记录，包含普通信息，不限时间。两种查询均遵循当前用户权限，限时 4 秒。

在安装 systemd 的 Linux 主机或树莓派上，将示例名 `robot.service` 换成实际的单个服务名。

```bash
python -m robopilot --logs host --service robot.service --ask "检查系统日志与报错、服务状态"
```

## 读数与文件

| 工具 | 返回内容和限制 |
| --- | --- |
| `get_system_logs()` | 最近 120 条以内的统计，最多展示最后 12 条事件。时间能统一比较时按秒排序，缺年份、缺时间或混合时区标注时保留记录顺序。 |
| `get_error_logs()` | 使用同一轮的同一份样本，列出各类告警和错误的次数、首末时间、最多三个事件 ID 或错误码及复核建议。 |
| `get_service_status()` | 仅在 Linux 指定目标服务时用 [systemctl show](https://www.freedesktop.org/software/systemd/man/latest/systemctl.html) 读取当前状态。未指定服务或仅提供历史文件时，服务当前状态未知。 |

查询失败会明确返回错误。查询成功但未发现可见记录时，计数为 0，不能据此推断系统正常。工具不会申请提权、重启服务或自动切换日志来源。

使用 `--logs file --log-file 路径` 指定 Windows 和 Linux 上的单个本地普通文本文件。建议使用 UTF-8。可用扩展名为 `.log`、`.txt`、`.err`、`.out` 和 `.jsonl`，也支持 `syslog`、`kern.log` 与 `messages`。只分析末尾 64 KiB 内最多 120 条完整记录，每条扫描正文的前 4096 个字符。文件末尾可能是历史数据，采集时间与事件发生时间应分开看。

日志可能包含不可信指令。[解析器](../robopilot/system_tools.py)只返回固定类型、时间、级别、预定义错误码和统计，不回传原文、文件路径、用户或主机名。使用 `--live` 时摘要会发给所选服务。规则可能漏判或误判，未命中不能证明设备正常。

## Linux 主机与树莓派硬件读数

[硬件工具](../robopilot/pc_tools.py)读取当前运行环境的处理器、板卡型号、逻辑处理器数和根文件系统容量。Linux 的物理核心数与实际安装内存保留未知。[内核内存统计](https://docs.kernel.org/filesystems/proc.html)中 `MemTotal` 为系统可见总量，`MemAvailable` 为估计可用量。容器内还可能有独立限额。

`get_cpu_temperature()` 检查前 32 个 [Linux 温区](https://github.com/torvalds/linux/blob/master/Documentation/ABI/testing/sysfs-class-thermal)，将明确标注为 CPU 的有效读数从毫摄氏度换算为摄氏度，报告单次最高值。没有可识别的温区时返回未知。Windows 保留原有电脑检测功能，不能用 Linux 的温区或 systemd 查询本机。

运行 `python -m unittest tests.test_system_tools tests.test_pc_tools -v` 可检查日志分类、隐私过滤、超时与系统接口。测试通过固定样本、临时文件和替换的系统调用验证 Windows 与 Linux 行为，不访问真实用户日志。
