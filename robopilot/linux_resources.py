import os
import re
import shutil
import time


def _uint(text):
    return int(text) if re.fullmatch(r"[0-9]{1,20}", text) else None


def _gib(size):
    return round(size / 2**30, 2) if size is not None else None


def _percent(part, total):
    if total and part is not None and 0 <= part <= total:
        return round(100 * part / total, 2)
    return None


def _cores(read, cpuinfo, count):
    if not count or count > 4096:
        return None
    records = [dict(re.findall(r"^(processor|physical id|core id)\s*:\s*(\d+)$", block, re.M))
               for block in cpuinfo.split("\n\n")]
    processors = {r["processor"]: r for r in records if "processor" in r}
    if len(processors) == count and all("physical id" in r and "core id" in r for r in processors.values()):
        return len({(r["physical id"], r["core id"]) for r in processors.values()})
    pairs = set()
    for index in processors if len(processors) == count else range(count):
        base = f"/sys/devices/system/cpu/cpu{index}/topology"
        pair = (_uint(read(base + "/physical_package_id")), _uint(read(base + "/core_id")))
        if None in pair:
            return None
        pairs.add(pair)
    return len(pairs)


def _counters(read):
    fields = read("/proc/stat").partition("\n")[0].split()
    if len(fields) < 5 or fields[0] != "cpu":
        return []
    return [_uint(field) for field in fields[1:9]]


def _usage(read):
    first = _counters(read)
    if not first or None in first:
        return None
    time.sleep(0.1)
    last = _counters(read)
    if len(last) != len(first) or None in last:
        return None
    delta = [end - start for start, end in zip(first, last)]
    if min(delta) < 0:
        return None
    total = sum(delta)
    return _percent(total - sum(delta[3:5]), total)


def cpu_stats(read, cpuinfo, count):
    load = read("/proc/loadavg").split()[:3]
    if len(load) != 3 or not all(re.fullmatch(r"\d{1,8}\.\d{1,3}", item) for item in load):
        load = []
    return {
        "物理核心数": _cores(read, cpuinfo, count),
        "逻辑处理器数": count,
        "CPU 使用率 (%)": _usage(read),
        "系统负载 (1/5/15 分钟)": " / ".join(load) or None,
        "说明": "内核可见 CPU，约 100 ms 采样，I/O 等待不计为忙。进程可能另有限额。",
    }


def temperature(read):
    values = []
    for i in range(32):
        zone = f"/sys/class/thermal/thermal_zone{i}"
        kind = read(zone + "/type").lower()
        if re.fullmatch(r"cpu[-_]?\d*(?:[-_]?therm(?:al)?)?|x86_pkg_temp", kind):
            values.append((read(zone + "/temp"), kind))
        device = f"/sys/class/hwmon/hwmon{i}"
        driver = read(device + "/name")
        if driver in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
            values.extend((read(f"{device}/temp{j}_input"), driver) for j in range(1, 65))
    valid = [(int(raw) / 1000, name) for raw, name in values
             if re.fullmatch(r"-?\d{1,6}", raw) and -40000 <= int(raw) <= 150000]
    if not valid:
        return {"CPU 温度 (°C)": None, "说明": "未取得可识别的 Linux CPU 温区读数。"}
    maximum, source = max(valid)
    return {"CPU 温度 (°C)": maximum, "温度来源": source,
            "说明": "CPU 传感器单次最高读数，需结合型号阈值与持续负载判断是否过热。"}


def _cgroup(read):
    for line in read("/proc/self/cgroup").splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        version, controllers, path = parts
        if version == "0" and not controllers:
            root, limit, usage = "/sys/fs/cgroup", "memory.max", "memory.current"
        elif "memory" in controllers.split(","):
            root, limit, usage = "/sys/fs/cgroup/memory", "memory.limit_in_bytes", "memory.usage_in_bytes"
        else:
            continue
        if not path.startswith("/") or len(path) > 4096 or {".", ".."}.intersection(path.split("/")):
            continue
        directory = root + path.rstrip("/")
        current = _uint(read(directory + "/" + usage))
        limits, headroom = [], []
        status = "未知"
        for depth in range(32):
            raw = read(directory + "/" + limit)
            maximum = _uint(raw)
            if maximum is not None and maximum < 2**60:
                limits.append(maximum)
                used = current if depth == 0 else _uint(read(directory + "/" + usage))
                if used is not None:
                    headroom.append(max(0, maximum - used))
            elif raw == "max" or maximum is not None:
                status = "已读取的层级未见有限上限"
            if directory == root:
                break
            directory = directory.rpartition("/")[0]
        if current is not None or limits or status != "未知":
            return {"版本": "v2" if version == "0" else "v1",
                    "限额状态": "按可见层级取最小值" if limits else status,
                    "可见内存上限 (GiB)": _gib(min(limits, default=None)),
                    "当前组已用 (GiB)": _gib(current),
                    "距限额余量 (GiB)": _gib(min(headroom)) if limits and len(headroom) == len(limits) else None}
    return None


def memory(read):
    fields = re.findall(r"^(MemTotal|MemAvailable|SwapTotal|SwapFree):\s+(\d{1,16}) kB$",
                        read("/proc/meminfo"), re.MULTILINE)
    sizes = {key: int(value) * 1024 for key, value in fields}
    total, available = sizes.get("MemTotal"), sizes.get("MemAvailable")
    swap, free = sizes.get("SwapTotal"), sizes.get("SwapFree")
    used = total - available if total and available is not None and available <= total else None
    swap_used = swap - free if swap is not None and free is not None and free <= swap else None
    return {"已安装内存 (GiB)": None, "系统可见总内存 (GiB)": _gib(total),
            "当前可用内存 (GiB)": _gib(available), "已使用内存 (GiB)": _gib(used),
            "内存使用率 (%)": _percent(used, total), "Swap 总量 (GiB)": _gib(swap),
            "Swap 已用 (GiB)": _gib(swap_used), "cgroup": _cgroup(read),
            "说明": "已用量按内核总量减 MemAvailable 估算。cgroup 另计，未读到有限上限不能排除其他限制。"}


def _mounts(read):
    root_id, root_type = None, None
    mounts = []
    for line in read("/proc/self/mountinfo").splitlines():
        before, _, after = line.partition(" - ")
        fields, info = before.split(), after.split()
        if len(fields) < 6 or len(info) < 3 or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,24}", info[0]):
            continue
        kind, device = info[:2]
        path = re.sub(r"\\(040|011|012|134)", lambda match: chr(int(match[1], 8)), fields[4])
        if not path.startswith("/") or ".." in path.split("/"):
            continue
        if path == "/":
            root_id, root_type = (fields[2], device), kind
        elif kind in ("ext2", "ext3", "ext4", "btrfs", "xfs", "vfat", "exfat", "ntfs", "ntfs3",
                       "fuseblk", "f2fs", "zfs", "jfs", "bcachefs") and (device.startswith("/dev/") or kind == "zfs"):
            mounts.append((fields[2], device, path, kind))
    ids, devices = set(), set()
    if root_id:
        ids.add(root_id[0])
        devices.add(root_id[1])
    yield "/", root_type
    for identifier, device, path, kind in mounts:
        if identifier not in ids and device not in devices:
            ids.add(identifier)
            devices.add(device)
            yield path, kind


def _volume(path, kind, index):
    label = path if path in ("/", "/boot", "/boot/efi", "/var", "/home", "/data") else f"分区 {index}"
    volume = {"挂载点": label, "文件系统": kind}
    try:
        if kind is None:
            usage = shutil.disk_usage(path)
            return {**volume, "总容量 (GiB)": _gib(usage.total), "剩余空间 (GiB)": _gib(usage.free)}
        stats = os.statvfs(path)
    except PermissionError:
        return {**volume, "错误": "无权限读取分区容量。"}
    except OSError:
        return {**volume, "错误": "无法读取分区容量。"}
    used = stats.f_blocks - stats.f_bfree
    percent = _percent(used, used + stats.f_bavail)
    inode = _percent(stats.f_files - stats.f_ffree, stats.f_files)
    warnings = [name + "不足" for name, rate in (("空间", percent), ("inode", inode))
                if rate is not None and rate >= 90]
    return {**volume, "总容量 (GiB)": _gib(stats.f_blocks * stats.f_frsize),
            "剩余空间 (GiB)": _gib(stats.f_bavail * stats.f_frsize), "使用率 (%)": percent,
            "inode 使用率 (%)": inode, "告警": warnings}


def disks(read):
    mounts = list(_mounts(read))
    volumes = [_volume(path, kind, i) for i, (path, kind) in enumerate(mounts[:17])]
    note = "本地文件系统去重，非标准挂载点已隐去。使用率排除保留块，空间或 inode 使用率达到 90% 时告警。"
    if len(mounts) > len(volumes):
        note += "已达到 16 个附加分区的采样上限。"
    if mounts[0][1] is None:
        note += "未取得完整挂载信息，根分区仅尝试读取容量。"
    return {"根文件系统": volumes[0], "挂载分区": volumes[1:], "说明": note}
