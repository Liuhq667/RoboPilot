# RoboPilot · 系统日志与运行状态

在项目根目录、已激活的 Python 环境中运行。每条命令只问一次，默认不接入云端大模型。

```powershell
python -m robopilot --logs demo --ask "检查系统日志与报错"
python -m robopilot --logs healthy --ask "检查系统日志与报错"
python -m robopilot --logs file --log-file examples/robot-demo.log --ask "检查系统日志与报错"
```

[模拟故障记录](../examples/robot-demo.log)共 8 条，包含 2 条警告、4 条错误。USB 串口先断连、重连、再断连，随后出现 2 次左轮反馈超时、1 次 IMU 数据异常和 1 次服务启动失败。可先核对同一时段的供电告警、设备枚举和反馈间隔。这组时间顺序不足以证明故障根因。切换到 `healthy` 后，示例中没有错误或警告。

在安装 systemd 且已有日志访问权限的 Linux 主机或树莓派上，可用以下命令。把示例名 `robot.service` 换成实际的单个系统服务名。

```bash
python -m robopilot --logs host --service robot.service --ask "检查系统日志与报错"
```

| 工具 | 返回内容和限制 |
| --- | --- |
| `get_system_logs()` | 最近 120 条以内的统计，最多展示最后 12 条事件。时间能统一比较时按秒排序，缺年份、缺时间或混合时区标注时保留记录顺序。 |
| `get_error_logs()` | 同一份样本按主要类型归类，列出警告、错误与异常线索的次数、首末时间、有限的错误码及复核建议。未分类数也包含没有命中规则的普通记录。 |
| `get_service_status()` | `host` 用 [systemctl show](https://www.freedesktop.org/software/systemd/man/latest/systemctl.html) 读取当前状态。历史文件模式下当前状态未知。模拟模式展示预设状态。 |

主机模式只用 [journalctl](https://www.freedesktop.org/software/systemd/man/latest/journalctl.html) 查询所选服务可见的日志。两条命令各限 4 秒，不提权、不重启服务。权限不足或没有记录时保留未知。文件模式支持 Windows 和 Linux 上的单个本地普通文本文件，建议 UTF-8 编码。可用扩展名为 `.log`、`.txt`、`.err`、`.out` 和 `.jsonl`，也支持 `syslog` 与 `messages`。只分析末尾 64 KiB 内的完整行，各行扫描前 4096 个字符。

日志可能包含不可信指令。[解析器](../robopilot/system_tools.py)只返回固定类型、时间、级别、预定义错误码和统计，不回传原文、文件路径、用户或主机名。使用 `--live` 时摘要会发给所选服务。规则可能漏判或误判，未命中不能证明设备正常。

## Linux 主机与树莓派硬件读数

[硬件工具](../robopilot/pc_tools.py)读取当前运行环境的处理器、板卡型号、逻辑处理器数和根文件系统容量。Linux 的物理核心数与实际安装内存保留未知。[内核内存统计](https://docs.kernel.org/filesystems/proc.html)中 `MemTotal` 为系统可见总量，`MemAvailable` 为估计可用量。容器内还可能有独立限额。

`get_cpu_temperature()` 检查前 32 个 [Linux 温区](https://github.com/torvalds/linux/blob/master/Documentation/ABI/testing/sysfs-class-thermal)，将明确标注为 CPU 的有效读数从毫摄氏度换算为摄氏度，报告单次最高值。没有可识别的温区时返回未知。Windows 保留原有电脑检测功能，不能用 Linux 的温区或 systemd 查询本机。

运行 `python -m unittest tests.test_system_tools tests.test_pc_tools -v` 可检查样例、日志过滤和系统接口。测试通过临时文件和模拟接口验证 Linux 行为，未读取真实用户日志或接入实机。
