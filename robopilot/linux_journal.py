import json
import subprocess
import sys


OOM = r"oom[- ]kill|oom_reaper|out of memory|due to memory pressure"
BOOT = (r"failed to (start|mount|activate)|dependency failed for|start request repeated too quickly"
        r"|emergency mode|boot fail|fsck|kernel panic|watchdog|unclean|unexpected (shutdown|reboot)"
        r"|recovering journal|previous shutdown")
RULES = [
    ("OOM 终止进程", r"out of memory: killed process|killed by the oom killer|oom_reaper: reaped|killed .{1,200} due to memory pressure",
     "核对同一时刻内存、Swap 和控制组限额。多条记录可能来自同一次 OOM。"),
    ("OOM 触发", r"oom-kill:|invoked oom-killer|failed with result ['\"]oom-kill",
     "检查相邻进程终止记录和控制组内存上限。"),
    ("内存压力", OOM + r"|内存不足|内存溢出",
     "比较当时的内存记录和 OOM 日志，当前余量不能还原故障现场。"),
    ("USB 设备异常", r"\busb\b.{0,96}(?:error|fail|unable|over.current|not accepting|异常|失败)|unable to enumerate usb",
     "核对设备枚举、接口供电与连接记录。"),
    ("异常关机或重启线索", r"kernel panic|watchdog.{0,48}(?:lockup|reset|reboot)|unclean(?:ly)? (?:shut|unmount)|unexpected (?:shutdown|reboot)|recovering journal|异常重启",
     "对照前一次关机与本次启动记录。恢复日志也可能源于其他原因，无法单独证明掉电。"),
    ("存储异常", r"(?:i/o error|blk_update_request|ext4-fs error|buffer i/o|btrfs error|read-only file system|磁盘错误)"
              r"|(?:nvme|ata\d+|xfs|scsi|fsck).{0,72}(?:fail|error|timed out|timeout|corrupt)",
     "核对文件系统与存储控制器记录，避免直接认定介质损坏。"),
    ("启动或挂载异常", r"failed to (?:mount|activate)|dependency failed for|emergency mode|boot fail|启动异常",
     "核对启动依赖关系、挂载状态和更早的错误。"),
    ("网络异常", r"network is unreachable|network is down|no route to host|link (?:is )?down"
               r"|temporary failure in name resolution|(?:dns|dhcp|networkmanager|wlan|wireless).{0,80}(?:timed out|fail|error|timeout)|网络异常",
     "核对接口、链路与地址分配记录，短暂断开也可能由休眠引起。"),
    ("驱动异常", r"nvrm: xid|gpu has fallen off|(?:driver|firmware|amdgpu|nvidia|i915|drm|nouveau|驱动).{0,80}(?:fail|error|timeout|fault|异常|失败)"
               r"|(?:failed|unable) to (?:load|initialize).{0,80}(?:module|driver|firmware)",
     "核对本次内核版本、模块与固件加载记录，单条告警不能证明设备损坏。"),
]


SUBJECTS = [
    ("ACPI 或固件告警", r"\bacpi\b|\bfirmware bug\b|\bbios error\b",
     "对照固件和内核版本、休眠唤醒与电源管理记录。"),
    ("显卡相关告警", r"\b(?:nvidia|nouveau|nvrm|amdgpu|i915|drm)\b",
     "核对事件来源和当前驱动读数。提到显卡名称的记录也可能来自应用。"),
    ("存储相关告警", r"\b(?:nvme\d*|ext4-fs|btrfs|scsi|xfs|blk_update_request)\b",
     "对照存储设备、挂载点和控制器记录，确认是否有实际读写错误。"),
    ("无线连接相关告警", r"\b(?:bluetooth|wifi|wi-fi|wlan|wireless)\b",
     "核对接口状态、休眠和恢复时间。"),
    ("内核模块告警", r"\bmodule verification failed\b|taint(?:s|ing|ed)? (?:the )?kernel",
     "核对内核模块的加载与签名记录。"),
]


class QueryError(Exception):
    pass


def _run(args):
    if sys.platform != "linux":
        raise QueryError("当前平台不支持 Linux systemd 查询。")
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            check=False, timeout=4, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    if len(result.stdout) > 1024 * 1024:
        raise QueryError("系统查询结果超过读取上限。")
    error = (getattr(result, "stderr", b"") or b"").lower()
    code = getattr(result, "returncode", 0)
    limited = any(hint in error for hint in (b"insufficient permissions", b"permission denied",
                                             b"access denied", b"operation not permitted",
                                             b"not seeing messages from other users"))
    if limited and (code or not result.stdout.strip()):
        raise PermissionError
    if b"no journal files were found" in error:
        raise QueryError("当前环境没有可用的 journal 日志文件。")
    if b"not been booted with systemd" in error or b"failed to connect to bus" in error:
        raise QueryError("当前环境无法连接 systemd 系统总线。")
    if code:
        if any(hint in error for hint in (b"unrecognized option", b"unknown option", b"not supported")):
            raise QueryError("当前系统工具不支持这项查询。")
        if code == 1 and not result.stdout and not error and any(a.startswith("--grep=") for a in args):
            return "", ""
        raise QueryError("系统查询失败，未获得可靠读数。")
    note = "日志权限受限，仅统计当前用户可见记录。" if limited else ""
    if error and not limited:
        if not result.stdout.strip():
            raise QueryError("系统查询返回警告，无法确认读取范围。")
        note = "查询工具有警告，记录可能不完整。"
    return result.stdout.decode("utf-8"), note


def read_journal(service, focus, limit):
    options = ["--since=-24h", "--until=now"]
    scope = "最近 24 小时"
    if focus == "oom":
        options.append(f"--grep={OOM}")
        if service:
            options.append(f"--unit={service}")
            scope += "所选服务"
        else:
            options.extend(("_TRANSPORT=kernel", "+", "_PID=1", "+", "_SYSTEMD_UNIT=systemd-oomd.service"))
            scope += "内核、系统管理器与 systemd-oomd "
        scope += "可见 OOM 关键字记录"
    elif service:
        options = [f"--unit={service}"]
        scope = "所选服务最近可见记录，包含普通信息，不限时间"
    else:
        options.append("--priority=warning")
        if focus == "kernel":
            options.append("_TRANSPORT=kernel")
            scope += "内核"
        elif focus == "boot":
            options.extend(("--boot=0", f"--grep={BOOT}"))
            scope += "本次启动中匹配启动异常关键字的"
        scope += "可见警告及更高级别事件"
    raw, note = _run(["/usr/bin/journalctl", "--no-pager", f"--lines={limit}", "--output=json",
                      "--output-fields=PRIORITY,MESSAGE", *options])
    records = []
    if raw.strip() != "-- No entries --":
        for line in raw.split("\n"):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or not row.keys() & {"MESSAGE", "PRIORITY"}:
                raise ValueError
            if "PRIORITY" in row and str(row["PRIORITY"]) not in ("0", "1", "2", "3", "4", "5", "6", "7"):
                raise ValueError
            records.append(row)
    if any(not isinstance(row.get("MESSAGE"), str) or len(row["MESSAGE"]) > 4096 for row in records):
        note += "部分正文过长或不可读，分类可能不完整。"
    return records[-limit:], f"{scope}，最多 {limit} 条", note


def service_properties(name):
    props = "--property=LoadState,ActiveState,SubState,Result,ExecMainCode,ExecMainStatus"
    raw, _ = _run(["/usr/bin/systemctl", "--no-pager", "--no-ask-password", "show", props, "--", name])
    return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
