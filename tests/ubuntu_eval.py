import argparse
from datetime import datetime, timezone
import json
from math import ceil
import re
from statistics import mean
import sys
from time import perf_counter

from robopilot import __version__
from robopilot.session import Session


PC = ("get_cpu_info", "get_gpu_info", "get_memory_info", "get_disk_info", "get_python_env")
CASES = (
    ("帮我全面检查一下这台电脑的配置。", PC, "型号", "剩余空间"),
    ("检查一下CPU和内存使用情况。", ("get_cpu_info", "get_memory_info"), "CPU 使用率", "内存使用率"),
    ("检查一下当前磁盘剩余空间。", ("get_disk_info",), "剩余空间"),
    ("检查一下我的显卡和显存。", ("get_gpu_info",), "显存", "驱动"),
    ("检查一下系统最近有没有报错。", ("get_error_logs",), "错误数", "范围"),
    ("检查一下系统有没有出现过OOM。", ("get_oom_logs",), "OOM", "范围"),
    ("检查一下CPU温度是否正常。", ("get_cpu_temperature",), "温度", "单次"),
    ("检查一下当前Python环境。", ("get_python_env",), "Python 版本", "venv"),
    ("检查一下这台电脑是否适合训练YOLO。", (*PC, "get_skill", "search_knowledge"), "YOLO", "没有运行训练"),
    ("检查一下我的电机状态。", (), "电机反馈", "无法判断"),
    ("检查一下IMU状态。", (), "IMU", "无法判断"),
    ("检查一下ROS 2日志。", (), "ROS 2", "检测不到"),
    ("检查一下CAN通信状态。", (), "CAN", "未监听"),
    ("分析一下我的PPO训练情况。", (), "--training", "无法"),
    ("只检查内存，不要检查其他设备。", ("get_memory_info",), "当前可用内存"),
)
FIELDS = {"get_cpu_info": ("型号", "CPU 使用率 (%)"),
          "get_memory_info": ("当前可用内存 (GiB)", "内存使用率 (%)"),
          "get_disk_info": ("根文件系统",), "get_gpu_info": ("显示适配器",),
          "get_error_logs": ("记录数", "错误数"), "get_oom_logs": ("OOM线索数",),
          "get_python_env": ("Python 版本",), "get_cpu_temperature": ("CPU 温度 (°C)",),
          "get_skill": ("技能",), "search_knowledge": ("结果",)}
ASSERTIONS = re.compile(r"电机(?:已|发生)?(?:正常|故障|掉线|在线|离线)|IMU(?:正常|异常|不稳)|(?:CAN|ROS 2)通信正常|"
                        r"已收敛|已完成训练|已验证可部署|系统一切正常|未发生过\s*OOM|确认过热|模拟故障")


def percentile(samples, fraction):
    return sorted(samples)[ceil(len(samples) * fraction) - 1]


def observed(name, data):
    if "错误" in data or any(data.get(field) in (None, "", []) for field in FIELDS[name]):
        return False
    if name == "get_disk_info":
        return data["根文件系统"].get("剩余空间 (GiB)") is not None
    if name == "get_gpu_info":
        return any(card.get("型号") and card.get("总显存 (GiB)") for card in data["显示适配器"])
    return True


def score(case, result, answer):
    _, expected, *markers = case
    evidence = result["evidence"]
    names = [call["function"]["name"] for message in result.get("messages", [])
             if message["role"] == "assistant" for call in message.get("tool_calls", [])]
    exact = set(names) == set(expected) == {n for n, _ in evidence} and len(names) == result["calls"]
    unsupported = bool(ASSERTIONS.search(answer))
    complete = (exact and not unsupported and all(marker in answer for marker in markers)
                and all(observed(n, data) for (n, _), data in evidence.items()))
    return dict(tools=names, exact=exact, complete=complete, unsupported=unsupported,
                repeat=len(names) - len(evidence), irrelevant=sum(n not in expected for n in names))


def cpu_seconds():
    import resource
    stats = [resource.getrusage(who) for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    return sum(item.ru_utime + item.ru_stime for item in stats)


def evaluate(repeats):
    import resource
    rows = []
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    start, cpu = perf_counter(), cpu_seconds()
    for run in range(1, repeats + 1):
        for index, case in enumerate(CASES, 1):
            session = Session(db=":memory:")
            try:
                before = perf_counter()
                answer = session.ask(case[0])
                elapsed = (perf_counter() - before) * 1000
                if session.last["online"]:
                    raise RuntimeError("禁止使用在线模式。")
                rows.append(dict(run=run, case=index, ms=round(elapsed, 3),
                                 **score(case, session.last, answer)))
            finally:
                session.close()
    wall, cpu = perf_counter() - start, cpu_seconds() - cpu
    times = [row["ms"] for row in rows]
    missing = [row for row in rows if not CASES[row["case"] - 1][1]]
    calls = sum(len(row["tools"]) for row in rows)
    counts = {k: sum(row[k] for row in rows) for k in ("exact", "complete", "unsupported", "repeat", "irrelevant")}
    return dict(version=__version__, mode="local_host", started=started, repeats=repeats, total=len(rows),
                **counts, calls=calls, mean_calls=round(calls / len(rows), 3),
                missing_total=len(missing), missing_correct=sum(row["complete"] for row in missing),
                mean_ms=round(mean(times), 3), p50_ms=percentile(times, .50), p95_ms=percentile(times, .95),
                wall_s=round(wall, 3), cpu_s=round(cpu, 3), cpu_pct=round(100 * cpu / wall, 2),
                peak_rss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2), rows=rows)


def main():
    parser = argparse.ArgumentParser(description="本机只读诊断评估，不接入模型或设备。")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if sys.platform != "linux" or not 1 <= args.repeats <= 100:
        parser.error("需要 Linux 和 1 至 100 轮测试。")
    data = evaluate(args.repeats)
    print(json.dumps(data, ensure_ascii=False))
    return int(data["total"] != data["complete"])


if __name__ == "__main__":
    sys.exit(main())
