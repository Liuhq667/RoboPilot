import csv
import ctypes as ct
from importlib import metadata
import os
from pathlib import Path
import platform
import re
import shutil
import string
import struct
import subprocess
import sys

if sys.platform == "win32":
    import winreg
    _kernel = ct.windll.kernel32
else:
    _kernel = None


def _gib(byte_count):
    return round(byte_count / (1024 ** 3), 2)


def _linux_text(path):
    try:
        with Path(path).open("rb") as stream:
            return stream.read(128 * 1024).decode("ascii", errors="replace").strip()
    except OSError:
        return ""


def _linux_cpu():
    fields = {}
    for line in _linux_text("/proc/cpuinfo").splitlines():
        name, _, value = line.partition(":")
        value = value.strip()
        if name.strip() in ("model name", "Model", "Processor") and re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9 ._()@+/-]{0,95}", value):
            fields.setdefault(name.strip(), value)
    return {
        "型号": fields.get("model name") or fields.get("Processor"),
        "板卡型号": fields.get("Model"),
        "架构": platform.machine() or None,
        "物理核心数": None,
        "逻辑处理器数": os.cpu_count(),
        "说明": "逻辑处理器数来自运行环境，不据此推测物理核心数。",
    }


def get_cpu_temperature():
    values = []
    if sys.platform == "linux":
        for i in range(32):
            zone = f"/sys/class/thermal/thermal_zone{i}"
            kind = _linux_text(zone + "/type").lower()
            if not re.fullmatch(r"cpu[-_]?\d*(?:[-_]?therm(?:al)?)?|x86_pkg_temp", kind):
                continue
            raw = _linux_text(zone + "/temp")
            if re.fullmatch(r"-?\d{1,6}", raw) and -40000 <= int(raw) <= 150000:
                values.append(int(raw) / 1000)
    if values:
        return {"CPU 温度 (°C)": max(values), "说明": "Linux CPU 温区最高读数，单次采样。"}
    return {"CPU 温度 (°C)": None, "说明": "未取得可识别的 Linux CPU 温区读数。"}


def _core_count():
    query = _kernel.GetLogicalProcessorInformationEx
    size = ct.c_uint32()
    query(0, None, ct.byref(size))
    if not size.value:
        return None
    data = ct.create_string_buffer(size.value)
    if not query(0, data, ct.byref(size)):
        return None
    offset = count = 0
    while offset + 8 <= size.value:
        kind, length = struct.unpack_from("<II", data, offset)
        if length < 8 or offset + length > size.value:
            return None
        count += kind == 0
        offset += length
    return count or None


def get_cpu_info():
    if not _kernel and sys.platform == "linux":
        return _linux_cpu()
    model = cores = None
    if _kernel:
        try:
            path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                model = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass
        cores = _core_count()
    return {"型号": model, "物理核心数": cores, "逻辑处理器数": os.cpu_count()}


class _Display(ct.Structure):
    _fields_ = [
        ("size", ct.c_uint32), ("_device", ct.c_wchar * 32),
        ("name", ct.c_wchar * 128), ("_flags", ct.c_uint32),
        ("_unused", ct.c_wchar * 256),
    ]


def _display_names():
    device = _Display()
    device.size = ct.sizeof(device)
    names = []
    for i in range(128):
        if not ct.windll.user32.EnumDisplayDevicesW(None, i, ct.byref(device), 0):
            break
        name = device.name.strip()
        if name and name not in names:
            names.append(name)
    return names


def _parse_nvidia(output):
    cards = []
    for row in csv.reader(output.splitlines(), skipinitialspace=True):
        if len(row) != 4:
            continue
        name, driver, total, free = (v.strip() for v in row)
        if not name or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", driver):
            continue
        cards.append({
            "型号": name, "驱动版本": driver,
            "总显存 (GiB)": round(int(total) / 1024, 2) if total.isdecimal() else None,
            "空闲显存 (GiB)": round(int(free) / 1024, 2) if free.isdecimal() else None,
        })
    return cards


def _nvidia_cards():
    buf = ct.create_unicode_buffer(1024)
    if not 0 < _kernel.GetSystemDirectoryW(buf, len(buf)) < len(buf):
        return []
    system = Path(buf.value)
    try:
        result = subprocess.run(
            [str(system / "nvidia-smi.exe"),
             "--query-gpu=name,driver_version,memory.total,memory.free",
             "--format=csv,noheader,nounits"],
            cwd=system, env={"SystemRoot": str(system.parent),
                             "ProgramFiles": os.environ.get("ProgramFiles", "")},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return _parse_nvidia(result.stdout.decode("utf-8", errors="replace"))
    except (OSError, subprocess.SubprocessError, csv.Error, ValueError):
        return []


def get_gpu_info():
    if not _kernel:
        return {"说明": "当前仅支持 Windows 显卡检测。"}
    names = _display_names()
    cards = _nvidia_cards()
    info = {"显示适配器": names or None, "NVIDIA 显卡": cards or None}
    if not cards:
        info["说明"] = "未取得 NVIDIA 详细数据，无法据此判断是否有独显。"
    return info


class _Memory(ct.Structure):
    _fields_ = [
        ("size", ct.c_uint32), ("_load", ct.c_uint32),
        ("total", ct.c_uint64), ("available", ct.c_uint64),
        ("_unused", ct.c_uint64 * 5),
    ]


def get_memory_info():
    if not _kernel and sys.platform == "linux":
        entries = re.findall(r"^(MemTotal|MemAvailable):\s+(\d{1,16}) kB$",
                             _linux_text("/proc/meminfo"), re.MULTILINE)
        sizes = {k: _gib(int(v) * 1024) for k, v in entries}
        return {"已安装内存 (GiB)": None,
                "系统可见总内存 (GiB)": sizes.get("MemTotal"),
                "当前可用内存 (GiB)": sizes.get("MemAvailable"),
                "说明": "Linux 内核可见值，可用量为估算值。容器内可能另有限额。"}
    status = _Memory()
    status.size = ct.sizeof(status)
    if not _kernel or not _kernel.GlobalMemoryStatusEx(ct.byref(status)):
        return {"说明": "无法读取 Windows 物理内存。"}
    installed_kib = ct.c_uint64()
    known = _kernel.GetPhysicallyInstalledSystemMemory(ct.byref(installed_kib))
    return {
        "已安装内存 (GiB)": _gib(installed_kib.value * 1024) if known else None,
        "系统可见总内存 (GiB)": _gib(status.total),
        "当前可用内存 (GiB)": _gib(status.available),
    }


def get_disk_info():
    if not _kernel and sys.platform == "linux":
        try:
            usage = shutil.disk_usage("/")
        except OSError:
            return {"说明": "无法读取 Linux 根文件系统容量。"}
        return {"根文件系统": {"总容量 (GiB)": _gib(usage.total), "剩余空间 (GiB)": _gib(usage.free)},
                "说明": "仅统计当前 Linux 根文件系统。"}
    if not _kernel:
        return {"说明": "当前仅支持 Windows 固定盘检测。"}
    drives = []
    mask = _kernel.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        root = letter + ":\\"
        if not mask & (1 << i) or _kernel.GetDriveTypeW(root) != 3:
            continue
        try:
            usage = shutil.disk_usage(root)
            total, free = _gib(usage.total), _gib(usage.free)
        except OSError:
            total = free = None
        drives.append({"盘符": letter + ":", "总容量 (GiB)": total, "剩余空间 (GiB)": free})
    return {"固定盘": drives} if drives else {"说明": "未能读取本地固定盘。"}


def get_python_env():
    packages = {}
    for name in ("torch", "torchvision", "transformers", "tensorflow", "numpy"):
        try:
            version = metadata.version(name)
            packages[name] = version if re.fullmatch(r"[0-9][0-9a-zA-Z.+!_-]{0,63}", version or "") else None
        except metadata.PackageNotFoundError:
            packages[name] = "未在当前环境找到"
        except (OSError, ValueError):
            packages[name] = None
    return {"Python 版本": platform.python_version(), "使用 venv": sys.prefix != sys.base_prefix,
            "当前环境包版本": packages}


TOOLS = {
    "get_cpu_info": (get_cpu_info, "查询 CPU 型号、物理核心和逻辑处理器数量"),
    "get_gpu_info": (get_gpu_info, "查询显示适配器、NVIDIA 驱动及总显存和空闲显存"),
    "get_memory_info": (get_memory_info, "查询内存安装量、系统可见总量和当前可用量，区别于显存"),
    "get_disk_info": (get_disk_info, "查询本地固定盘的总容量和剩余空间"),
    "get_python_env": (get_python_env, "查询运行本程序的 Python、虚拟环境和常用深度学习包版本"),
}
