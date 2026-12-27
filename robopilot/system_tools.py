from copy import deepcopy
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from threading import Lock

from . import linux_journal
from .privacy import safe_text


HOSTS = {"win32": "Windows 系统事件", "linux": "Linux systemd 日志"}
SOURCES = {"file": "本地日志文件", "host": HOSTS.get(sys.platform, "本机日志不受支持")}
MAX_BYTES = 64 * 1024
MAX_LINES = 120
WINDOWS_QUERY = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try {
    $now = [DateTime]::Now
    $filter = @{LogName='System'; Level=1,2,3; StartTime=$now.AddHours(-24); EndTime=$now}
    $rows = @(Get-WinEvent -FilterHashtable $filter -MaxEvents 120 | ForEach-Object {
        [PSCustomObject]@{
            id = $_.Id
            level = $_.Level
            provider = $_.ProviderName
            time = $_.TimeCreated.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [cultureinfo]::InvariantCulture)
        }
    })
    ConvertTo-Json -InputObject $rows -Compress
} catch {
    if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound,*') { '[]' }
    elseif ($_.Exception -is [System.UnauthorizedAccessException]) { exit 5 }
    else { exit 1 }
}
"""
WINDOWS_LEVELS = {1: "严重", 2: "错误", 3: "警告"}
WINDOWS_CATEGORIES = {
    "microsoft-windows-kernel-power": "内核电源事件",
    "microsoft-windows-kernel-processor-power": "内核电源事件",
    "microsoft-windows-kernel-boot": "系统启动事件",
    "microsoft-windows-wer-systemerrorreporting": "系统错误报告",
    "microsoft-windows-distributedcom": "DCOM 组件事件",
    "microsoft-windows-windowsupdateclient": "系统更新事件",
    "microsoft-windows-tpm-wmi": "平台模块事件",
    "microsoft-windows-whea-logger": "硬件错误报告",
    "microsoft-windows-kernel-pnp": "设备即插即用事件",
    "microsoft-windows-userpnp": "设备即插即用事件",
    "microsoft-windows-driverframeworks-usermode": "驱动框架事件",
    "microsoft-windows-resource-exhaustion-detector": "资源不足事件",
    "service control manager": "服务控制事件",
    "disk": "存储事件", "stornvme": "存储事件", "storahci": "存储事件",
    "ntfs": "文件系统事件", "microsoft-windows-ntfs": "文件系统事件",
    "display": "显示驱动事件", "nvlddmkm": "显示驱动事件",
    "microsoft-windows-dns-client": "DNS 客户端事件",
    "microsoft-windows-dhcp-client": "网络配置事件",
    "microsoft-windows-wlan-autoconfig": "网络配置事件",
    "tcpip": "网络配置事件",
    "schannel": "安全通道事件",
}

RULES = [
    ("USB 串口断连", r"(?:usb[ _-]?(?:serial|串口)|ttyusb|ttyacm).{0,72}(?:disconnect|detach|断开|掉线|断连)",
     "比对断连和重连时间，核对 USB 枚举、供电告警与串口映射。"),
    ("USB 设备断连", r"usb.{0,72}(?:disconnect|detach|断开|掉线|断连)",
     "请核对具体 USB 设备，单条断连记录无法确定设备类型。"),
    ("USB 串口重连", r"(?:usb[ _-]?(?:serial|串口)|ttyusb|ttyacm).{0,72}(?:reconnect|重连)",
     "核对重连前后设备映射是否改变。"),
    ("左轮反馈超时", r"(?:left[ _-]?wheel|左轮).{0,64}(?:timeout|timed out|超时)",
     "对照同一时段右轮反馈、串口重连和左轮通信记录。"),
    ("右轮反馈超时", r"(?:right[ _-]?wheel|右轮).{0,64}(?:timeout|timed out|超时)",
     "对照同一时段左轮反馈与总线通信记录。"),
    ("IMU 数据异常", r"(?<![a-z])imu(?![a-z]).{0,64}(?:invalid|nan\b|stale|timeout|error|fail|异常|超时|丢失)",
     "核对 IMU 采样间隔、时间戳和异常值出现时间。"),
    ("服务启动失败", r"failed to start|start request repeated too quickly|服务启动失败",
     "核对服务状态、退出原因和更早的依赖错误。"),
    *linux_journal.RULES,
    ("服务异常退出", r"main process exited|failed with result|服务异常退出",
     "核对退出状态及上一次启动记录。"),
    ("磁盘空间不足", r"no space left|enospc|磁盘空间不足",
     "核对故障时目标文件系统的剩余空间与 inode。"),
    ("权限不足", r"permission denied|permissionerror|access denied|eacces|拒绝访问|权限不足",
     "核对服务运行身份和所需资源的访问权限。"),
    ("文件或依赖缺失", r"no such file|enoent|filenotfounderror|modulenotfounderror|找不到文件",
     "核对服务的工作目录、解释器和依赖清单。"),
    ("设备不可用", r"no such device|enodev|设备不存在|设备不可用",
     "核对设备枚举记录与预期设备清单。"),
    ("通信超时", r"\b(?:etimedout|timeout|timeouterror|timed out)\b|通信超时|串口超时",
     "核对同一时段的连接状态和请求响应间隔。"),
]
PATTERNS = [(name, re.compile(pattern, re.I)) for name, pattern, _ in RULES]
SUBJECTS = [(name, re.compile(pattern, re.I)) for name, pattern, _ in linux_journal.SUBJECTS]
ADVICE = {name: advice for name, _, advice in RULES + linux_journal.SUBJECTS}
ADVICE["未分类"] = "请在本地按时间核对原始记录，当前摘要无法识别原因。"
ADVICE.update({
    "内核电源事件": "核对重启、休眠与供电记录，单凭事件不能确定掉电原因。",
    "系统启动事件": "对照启动时间和启动过程的其他告警。",
    "系统错误报告": "核对同一时段系统错误报告和重启记录。",
    "DCOM 组件事件": "核对事件时间与程序故障是否一致，单条警告不能说明服务异常。",
    "系统更新事件": "核对本机更新历史及安装结果。",
    "平台模块事件": "查阅本机对应事件的详细说明及固件记录。",
    "硬件错误报告": "在本机查看对应的硬件错误详情及是否反复发生。",
    "设备即插即用事件": "核对同一时段的设备枚举与驱动记录。",
    "驱动框架事件": "核对对应设备和驱动的加载状态。",
    "资源不足事件": "核对当时的系统资源占用和应用状态。",
    "服务控制事件": "按事件时间与 ID 在本机确认具体服务及其依赖。",
    "存储事件": "核对磁盘和控制器的健康记录，不能仅凭事件判断磁盘损坏。",
    "文件系统事件": "核对对应卷的文件系统与存储设备状态。",
    "显示驱动事件": "核对同一时段的图形负载及驱动记录。",
    "DNS 客户端事件": "对照同一时段的网络连接和名称解析状态。",
    "网络配置事件": "核对事件发生时的网络可用性与连接状态。",
    "安全通道事件": "对照故障时间查看本机应用的连接日志。",
})
CODES = re.compile(r"\b(?:EIO|EACCES|ENODEV|ENOENT|ETIMEDOUT|ENOSPC|ECONNRESET|ENOMEM|EPIPE)\b")
TIME = re.compile(r"^\[?(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d{1,6})?(?:Z|[+-]\d\d:?\d\d)?)")
CLOCK = re.compile(r"^\[?(?:([A-Z][a-z]{2})\s+(\d\d?)\s+)?(\d\d):(\d\d):(\d\d)\b")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
ERROR = re.compile(r"\b(?:err|[a-z]{0,32}error|fatal|critical|failed|panic|exception|traceback)\b|报错|错误|失败|严重", re.I)
WARN = re.compile(r"\bwarn(?:ing)?\b|警告|告警", re.I)


def validate_service(name: str | None) -> str | None:
    if name is None:
        return None
    if (not safe_text(name) or ".." in name or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}(?:@[A-Za-z0-9_.-]{1,40})?\.service", name)):
        raise ValueError("请指定单个服务名，如 robot.service。")
    return name


def _tail(path):
    file = Path(path)
    if (str(file).startswith(("\\\\", "//")) or ":" in str(file)[len(file.drive):]
            or (file.suffix.lower() not in (".log", ".txt", ".out", ".err", ".jsonl")
                and file.name not in ("syslog", "messages", "kern.log"))):
        raise ValueError
    file = Path(os.path.abspath(file))
    for part in (*reversed(file.parents), file):
        info = part.lstat()
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise ValueError
    with file.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        if size > MAX_BYTES:
            stream.seek(-MAX_BYTES - 1, os.SEEK_END)
            raw = stream.read(MAX_BYTES + 1).partition(b"\n")[2]
        else:
            stream.seek(0)
            raw = stream.read(MAX_BYTES)
    if not raw or b"\0" in raw:
        raise ValueError
    return raw.decode("utf-8-sig", errors="replace")


def _windows_system_dir():
    buf = ctypes.create_unicode_buffer(1024)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf):
        raise OSError
    return Path(buf.value)


def _windows_events():
    system = _windows_system_dir()
    powershell = system / "WindowsPowerShell" / "v1.0"
    result = subprocess.run(
        [str(powershell / "powershell.exe"), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_QUERY],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=5,
        cwd=system, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={"SystemRoot": str(system.parent), "WINDIR": str(system.parent),
             "PATH": str(system), "PSModulePath": str(powershell / "Modules")},
    )
    if len(result.stdout) > 256 * 1024:
        raise ValueError
    rows = json.loads(result.stdout.decode("utf-8-sig"))
    if not isinstance(rows, list) or len(rows) > MAX_LINES:
        raise ValueError
    events = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError
        identifier, level = row.get("id"), row.get("level")
        provider, when = row.get("provider"), row.get("time")
        if (type(identifier) is not int or not 0 <= identifier <= 65535
                or type(level) is not int or level not in WINDOWS_LEVELS
                or not isinstance(provider, str) or not isinstance(when, str)
                or not when.endswith("Z") or _timestamp(when) != when):
            raise ValueError
        kind = WINDOWS_CATEGORIES.get(provider.casefold(), "未分类")
        events.append({"时间": when, "级别": WINDOWS_LEVELS[level], "类型": kind, "事件 ID": identifier})
    return sorted(events, key=lambda event: event["时间"])


def _timestamp(value):
    if isinstance(value, str) and (found := TIME.match(value)):
        try:
            stamp = datetime.fromisoformat(found[1])
            if stamp.tzinfo:
                stamp = stamp.astimezone(timezone.utc)
            return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")
        except (ValueError, OverflowError):
            pass
    if isinstance(value, str) and (found := CLOCK.match(value)):
        try:
            month = MONTHS.index(found[1]) + 1 if found[1] else 1
            stamp = datetime(2000, month, int(found[2] or 1), *map(int, found.groups()[2:]))
            return stamp.strftime("%m-%d %H:%M:%S" if found[1] else "%H:%M:%S")
        except ValueError:
            pass
    return None


def _event(line):
    row = line if isinstance(line, dict) else None
    text, stamp, priority = line, _timestamp(line), ""
    if isinstance(line, str) and line.startswith("{"):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            pass
    if isinstance(row, dict):
        text = row.get("MESSAGE", row.get("message", ""))
        text = text if isinstance(text, str) else ""
        value = row.get("PRIORITY", row.get("level", ""))
        priority = str(value).lower() if type(value) in (str, int) else ""
        stamp = _timestamp(row.get("timestamp"))
        usec = row.get("__REALTIME_TIMESTAMP")
        if isinstance(usec, str) and re.fullmatch(r"[0-9]{1,16}", usec):
            stamp = datetime.fromtimestamp(int(usec) // 1_000_000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    text = text[:4096]
    kind = next((label for label, pattern in PATTERNS if pattern.search(text)), "未分类")
    code = CODES.search(text)
    if priority in ("0", "1", "2", "3", "error", "fatal", "critical"):
        level = "错误"
    elif priority in ("4", "warning", "warn"):
        level = "警告"
    elif ERROR.search(text):
        level = "错误"
    elif WARN.search(text):
        level = "警告"
    elif kind not in ("未分类", "USB 串口重连") or code:
        level = "异常线索"
    else:
        level = "其他"
    if kind == "未分类" and level in ("警告", "错误"):
        kind = next((label for label, pattern in SUBJECTS if pattern.search(text)), kind)
    return {"时间": stamp, "级别": level, "类型": kind, "代码": code[0] if code else None}


def _service(fields):
    if not fields.keys() & {"LoadState", "ActiveState"}:
        raise ValueError
    status = {"active": "活动", "failed": "失败", "inactive": "未运行",
              "activating": "启动中", "deactivating": "停止中", "reloading": "重新加载中"}
    state = status.get(fields.get("ActiveState"), "未知")
    load = fields.get("LoadState")
    if load == "not-found":
        return {"状态": "未找到服务", "是否存在": "否"}
    if state == "活动":
        state = {"running": "运行中", "exited": "活动（主进程已退出）"}.get(fields.get("SubState"), state)
    data = {"状态": state, "是否存在": "是" if load in ("loaded", "masked") else "未知"}
    if load == "masked":
        data["加载状态"] = "已屏蔽"
    result = fields.get("Result")
    reason = fields.get("ExecMainCode")
    if result in ("exit-code", "timeout", "signal", "watchdog", "oom-kill", "start-limit-hit", "core-dump",
                  "resources", "protocol") or (result == "success" and reason == "1"):
        data["最近结果"] = result
    code = fields.get("ExecMainStatus", "")
    if re.fullmatch(r"[0-9]{1,3}", code) and int(code) <= 255:
        if reason == "1" or (reason is None and result == "exit-code"):
            data["退出码"] = int(code)
        elif reason in ("2", "3") and 0 < int(code) <= 64:
            data["终止信号"] = int(code)
    return data


class SystemTools:

    def __init__(self, source="host", *, path=None, service=None):
        if source not in SOURCES:
            raise ValueError("未知日志来源。")
        self.source = source
        self.path = path
        self.service = validate_service(service)
        self._lock = Lock()
        self._events = None
        self._order = "原始记录顺序"
        self._scope = "文件尾部"
        self._failure = None
        self._sampled = None
        self._status = None
        self._focus = None
        self._readers = {}
        self._note = ""

    def _load(self):
        if self.source == "host":
            if sys.platform == "win32":
                self._scope = f"Windows System · 最近 24 小时可见的严重、错误和警告，最多 {MAX_LINES} 条"
                self._order = "时间升序"
                return _windows_events()
            lines, self._scope, self._note = linux_journal.read_journal(self.service, self._focus, MAX_LINES)
        else:
            lines = [line for line in _tail(self.path).splitlines() if line.strip()][-MAX_LINES:]
        events = [_event(line) for line in lines]
        stamps = [e["时间"] for e in events]
        if (events and all(stamp and TIME.match(stamp) for stamp in stamps)
                and len({stamp.endswith("Z") for stamp in stamps}) == 1):
            events.sort(key=lambda event: event["时间"])
            self._order = "时间升序"
        return events

    def _read_once(self):
        self._sampled = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if self.source == "host":
            if self.service and sys.platform != "linux":
                self._failure = "指定服务的日志仅支持 Linux systemd，未查询其他记录。"
                return []
            if sys.platform not in HOSTS:
                self._failure = "当前系统暂不支持主机日志读取。"
                return []
        try:
            return self._load()
        except subprocess.TimeoutExpired:
            self._failure = "读取系统日志超时，未获得结果。"
        except PermissionError:
            self._failure = "没有足够的权限读取目标日志。"
        except FileNotFoundError:
            self._failure = ("当前环境缺少 journalctl，无法读取 Linux 系统日志。"
                             if self.source == "host" and sys.platform == "linux" else "未找到日志文件或查询工具。")
        except linux_journal.QueryError as error:
            self._failure = str(error)
        except subprocess.CalledProcessError as error:
            if sys.platform == "win32" and error.returncode == 5:
                self._failure = "没有读取 Windows System 通道的权限。"
            else:
                self._failure = "系统日志查询失败，请核对日志服务和读取权限。"
        except (ValueError, OSError, TypeError, subprocess.SubprocessError, RecursionError):
            self._failure = ("未获得日志。请核对本地文本日志及读取权限。" if self.source == "file"
                             else "系统日志不可用或返回格式有误，未获得可靠读数。")
        return []

    def _summary(self, errors_only):
        with self._lock:
            if self._events is None:
                self._events = self._read_once()
            events = self._events
        data = {"来源": SOURCES[self.source], "采集时间": self._sampled}
        if self._failure:
            data["错误"] = self._failure
            return data
        status = self._note
        if self._focus == "oom":
            data["OOM线索数"] = len(events)
            status += ("有 OOM 相关记录，条数不代表独立事故数。" if events
                       else "当前可见范围未发现匹配的 OOM 记录，无法排除其他时段或不可见记录。")
        elif not events:
            status += "当前范围内未检出可见记录，不能据此判断系统正常。"
        elif not self._note and all(event["级别"] == "其他" for event in events):
            status += "本次可见样本未发现异常线索，不能据此判断系统正常。"
        if len(events) == MAX_LINES:
            status += "已达采样上限，计数仅代表最近的样本。"
        if status:
            data["状态"] = status
        data.update({"范围": self._scope,
                     "顺序": self._order, "记录数": len(events), "警告数": sum(e["级别"] == "警告" for e in events),
                     "错误数": sum(e["级别"] == "错误" for e in events),
                     "异常线索数": sum(e["级别"] == "异常线索" for e in events),
                     "未分类数": sum(e["类型"] == "未分类" for e in events)})
        windows = self.source == "host" and sys.platform == "win32"
        if windows:
            data["严重数"] = sum(e["级别"] == "严重" for e in events)
        if not errors_only:
            data["事件"] = deepcopy(events[-12:])
            data["说明"] = ("按提供者类别汇总，列出最近 12 条以内的事件元数据，时间为 UTC。"
                          if windows else "列出最后 12 条以内。时间缺失保留未知，未分类数含普通记录。")
            return data
        groups = {}
        field = "事件 ID" if windows else "代码"
        for event in events:
            if event["级别"] == "其他":
                continue
            kind = event["类型"]
            entry = groups.setdefault(kind, {"类型": kind, "次数": 0, "首次": event["时间"],
                                             field: [], "建议": ADVICE[kind]})
            entry["次数"] += 1
            entry["末次"] = event["时间"]
            if event[field] is not None and len(entry[field]) < 3 and event[field] not in entry[field]:
                entry[field].append(event[field])
        data["分类"] = list(groups.values())
        data["说明"] = ("按提供者类别归类，每类最多列出三个事件 ID，同一 ID 可能来自不同提供者。"
                      if windows else "按首次出现归类警告、错误和异常线索。顺序不证明因果，未分类数含普通记录。")
        return data

    def get_system_logs(self):
        return self._summary(False)

    def get_error_logs(self):
        return self._summary(True)

    def _focused_logs(self, focus):
        if self.source != "host" or sys.platform != "linux":
            return {"来源": SOURCES[self.source], "错误": "专项日志查询仅支持 Linux 主机 journal。"}
        if self.service and focus != "oom":
            return {"来源": SOURCES[self.source], "错误": "已指定服务，未扩大查询范围。"}
        with self._lock:
            if focus not in self._readers:
                reader = SystemTools(service=self.service)
                reader._focus = focus
                self._readers[focus] = reader
            reader = self._readers[focus]
        return reader.get_error_logs()

    def get_oom_logs(self):
        return self._focused_logs("oom")

    def get_kernel_logs(self):
        return self._focused_logs("kernel")

    def get_boot_logs(self):
        return self._focused_logs("boot")

    def get_service_status(self):
        with self._lock:
            if self._status is None:
                if self.source == "file":
                    status = {"状态": "未知", "说明": "历史文件不能证明服务当前状态。"}
                elif sys.platform != "linux":
                    status = {"状态": "未知", "错误": "指定服务的状态检查仅支持 Linux systemd。"}
                elif self.service is None:
                    status = {"状态": "未知", "错误": "未指定目标服务。请使用 --service 指定服务名。"}
                else:
                    try:
                        status = _service(linux_journal.service_properties(self.service))
                    except PermissionError:
                        status = {"状态": "未知", "错误": "没有查询目标服务的权限。"}
                    except FileNotFoundError:
                        status = {"状态": "未知", "错误": "当前环境缺少 systemctl。"}
                    except subprocess.TimeoutExpired:
                        status = {"状态": "未知", "错误": "服务状态查询超时。"}
                    except linux_journal.QueryError as error:
                        status = {"状态": "未知", "错误": str(error)}
                    except (ValueError, OSError, subprocess.SubprocessError):
                        status = {"状态": "未知", "错误": "未获得 Linux systemd 服务状态。"}
                self._status = {"来源": SOURCES[self.source], **status}
            return self._status.copy()
