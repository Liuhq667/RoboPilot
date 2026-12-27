import csv
from importlib import metadata
import os
from pathlib import Path
import re
import subprocess
import sys

from .privacy import safe_text


PCI = Path("/sys/bus/pci/devices")
VENDORS = {"10de": "NVIDIA", "1002": "AMD", "8086": "Intel"}
LIMIT = 12
SLOT = re.compile(r"(?:0000)?([0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7])", re.I)
SMI_FIELDS = "pci.bus_id,name,driver_version,memory.total,memory.free,memory.used,utilization.gpu,temperature.gpu"
DRIVER_PROBE = """
import ctypes
try:
    cuda = ctypes.CDLL("libcuda.so.1")
except OSError:
    print("load_failed")
else:
    count = ctypes.c_int()
    if cuda.cuInit(0):
        print("init_failed")
    elif cuda.cuDeviceGetCount(ctypes.byref(count)):
        print("query_failed")
    else:
        print(count.value)
"""
TORCH_PROBE = """
import torch
if not torch.version.cuda:
    print("no_cuda_build")
elif not torch.cuda.is_available():
    print("unavailable")
else:
    print("available")
"""


def _command(args, *, cuda=False):
    env = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}
    if cuda:
        env["TORCH_DEVICE_BACKEND_AUTOLOAD"] = "0"
        env["CUDA_CACHE_DISABLE"] = "1"
        env["CUDA_FORCE_PRELOAD_LIBRARIES"] = "0"
        for key in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"):
            if key in os.environ:
                env[key] = os.environ[key]
    try:
        result = subprocess.run(args, cwd="/", env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=10 if cuda else 5, check=True)
        return result.stdout[:524288].decode("ascii", "replace").strip(), "读取成功"
    except FileNotFoundError:
        return "", "未找到工具"
    except PermissionError:
        return "", "没有执行权限"
    except subprocess.TimeoutExpired:
        return "", "查询超时"
    except (OSError, subprocess.SubprocessError):
        return "", "查询失败"


def _read(path):
    try:
        with path.open("rb") as stream:
            return stream.read(128).decode("ascii", "replace").strip()
    except OSError:
        return ""


def _model(value):
    if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ ()+\[\]/-]{0,95}", value)
            and "/" not in value.replace(" / ", "") and safe_text(value)):
        return value
    return None


def _number(value, limit, scale=1, minimum=0):
    if re.fullmatch(r"-?[0-9]{1,18}", value) and minimum <= int(value) <= limit:
        return round(int(value) / scale, 3) if scale != 1 else int(value)
    return None


def _inventory():
    output, status = _command(["/usr/bin/lspci", "-D", "-nn", "-mm"])
    cards = {}
    for line in output.splitlines():
        fields = line.split('"')
        if len(fields) < 7 or not re.search(r"\[03[0-9a-fA-F]{2}\]$", fields[1]):
            continue
        slot = SLOT.fullmatch(fields[0].strip())
        vendor = re.search(r"\[([0-9a-fA-F]{4})\]$", fields[3])
        if slot and vendor:
            model = re.sub(r" \[[0-9a-fA-F]{4}\]$", "", fields[5])
            cards[slot[1].lower()] = (vendor[1].lower(), _model(model))
    try:
        for device in PCI.iterdir():
            if (device.name not in cards and SLOT.fullmatch(device.name)
                    and _read(device / "class").startswith("0x03")):
                cards[device.name] = (_read(device / "vendor").removeprefix("0x"), None)
    except OSError:
        pass
    return cards, status


def _nvidia():
    output, status = _command(["/usr/bin/nvidia-smi", "--query-gpu=" + SMI_FIELDS,
                               "--format=csv,noheader,nounits"])
    cards = {}
    try:
        for row in csv.reader(output.splitlines(), skipinitialspace=True):
            if len(row) != 8:
                continue
            address, name, driver, total, free, used, busy, temp = (v.strip() for v in row)
            slot = SLOT.fullmatch(address)
            if not slot or not _model(name) or not re.fullmatch(r"[0-9][0-9.]{1,31}", driver):
                continue
            cards[slot[1].lower()] = {
                "型号": name, "驱动版本": driver,
                "总显存 (GiB)": _number(total, 2**24, 1024),
                "空闲显存 (GiB)": _number(free, 2**24, 1024),
                "已用显存 (GiB)": _number(used, 2**24, 1024),
                "GPU 使用率 (%)": _number(busy, 100),
                "GPU 温度 (°C)": _number(temp, 150, minimum=-40),
                "数据来源": "nvidia-smi",
            }
    except csv.Error:
        status = "输出格式异常"
    if not cards and status == "读取成功":
        status = "未取得有效的显卡读数"
    return cards, status


def _sysfs(device):
    total = _number(_read(device / "mem_info_vram_total"), 2**44)
    used = _number(_read(device / "mem_info_vram_used"), 2**44)
    free = total - used if None not in (total, used) and total >= used else None
    version = _read(device / "driver/module/version")
    temp = None
    for sensor in (device / "hwmon").glob("hwmon*/temp1_input"):
        temp = _number(_read(sensor), 150000, 1000, -40000)
        if temp is not None:
            break
    sizes = {"总显存": total, "已用显存": used, "空闲显存": free}
    return {
        "驱动版本": version if re.fullmatch(r"[0-9][0-9a-zA-Z._+-]{0,31}", version) else None,
        **{key + " (GiB)": round(size / 2**30, 3) if size is not None else None for key, size in sizes.items()},
        "GPU 使用率 (%)": _number(_read(device / "gpu_busy_percent"), 100),
        "GPU 温度 (°C)": temp,
        "数据来源": "PCI / sysfs",
    }


def _driver_probe():
    result, status = _command([sys.executable, "-I", "-B", "-c", DRIVER_PROBE], cuda=True)
    count = _number(result, 65535)
    if count is not None:
        return count, "CUDA 驱动设备枚举成功，未验证计算。"
    reasons = {"load_failed": "无法加载 CUDA 驱动库。", "init_failed": "CUDA 驱动初始化失败。",
               "query_failed": "CUDA 设备枚举失败。"}
    return None, reasons.get(result, "查询超时。" if status == "查询超时" else "未取得 CUDA 驱动读数。")


def _torch():
    try:
        version = metadata.version("torch")
    except metadata.PackageNotFoundError:
        return "未在当前环境找到", None, "未检测到 PyTorch，无法通过该环境验证 CUDA。"
    except (OSError, ValueError):
        version = None
    if not re.fullmatch(r"[0-9][0-9a-zA-Z.+!_-]{0,63}", version or ""):
        return None, None, "无法读取 PyTorch 版本，未执行 CUDA 检查。"
    result, status = _command([sys.executable, "-I", "-B", "-c", TORCH_PROBE], cuda=True)
    if result == "available":
        return version, True, "torch.cuda.is_available() 返回真，未运行计算或训练。"
    if result == "no_cuda_build":
        return version, False, "当前 PyTorch 构建不含 CUDA。"
    if result == "unavailable":
        return version, False, "当前 PyTorch 报告 CUDA 不可用。"
    return version, None, "PyTorch CUDA 检查未完成。" + ("查询超时。" if status == "查询超时" else "")


def get_gpu_info():
    pci, pci_status = _inventory()
    nvidia, smi_status = _nvidia()
    slots = sorted(pci.keys() | nvidia.keys())
    adapters = []
    for slot in slots[:LIMIT]:
        vendor, name = pci.get(slot, ("10de", None))
        device = PCI / slot
        try:
            driver = (device / "driver").readlink().name
        except OSError:
            driver = ""
        details = nvidia.get(slot) or _sysfs(device)
        adapters.append({"厂商": VENDORS.get(vendor), "型号": name,
                         "绑定驱动": driver if re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", driver) else None,
                         **details})
    count, driver_check = None, "未检测到可见 NVIDIA 设备，未执行驱动枚举。"
    if nvidia or any(vendor == "10de" for vendor, _ in pci.values()):
        count, driver_check = _driver_probe()
    torch, available, check = _torch()
    note = "仅报告可见设备。驱动绑定不保证接口可用。sysfs 空闲显存按总量减已用估算，共享内存另计。"
    if not adapters:
        note = "未取得可见显卡信息，无法确认是否装有显卡。"
    if len(slots) > LIMIT:
        note += f"达到 {LIMIT} 张显卡的展示上限。"
    return {"显示适配器": adapters, "lspci": pci_status, "nvidia-smi": smi_status,
            "CUDA 驱动可枚举设备数": count, "CUDA 驱动检查": driver_check,
            "当前环境 PyTorch": torch, "PyTorch CUDA 可用": available,
            "CUDA 检查": check, "说明": note}
