import json
from pathlib import Path
import re
import subprocess
import sys


PROBE = """
import importlib, json, site, sys
from importlib import metadata
sys.path.extend([site.getusersitepackages(), *site.getsitepackages()])
versions = {"python": ".".join(map(str, sys.version_info[:3]))}
for name in ("numpy", "mujoco", "scipy", "glfw", "viewer"):
    try:
        if name == "viewer":
            import mujoco.viewer
            versions[name] = True
            continue
        module = importlib.import_module(name)
        if name == "scipy":
            from scipy.linalg import expm, solve_discrete_are
        if name == "mujoco":
            from mujoco import MjModel, MjData, mj_forward
            if module.mj_versionString() != module.__version__:
                raise ValueError
        versions[name] = module.__version__
    except Exception:
        versions[name] = False if name == "viewer" else None
for distribution in sys.argv[1:]:
    try:
        versions[distribution] = metadata.version(distribution)
    except Exception:
        versions[distribution] = None
print(json.dumps(versions))
"""
PACKAGES = {"numpy": "NumPy", "mujoco": "MuJoCo", "scipy": "SciPy", "glfw": "GLFW"}
DISTRIBUTIONS = {
    "Stable-Baselines3": "stable-baselines3", "SB3 Contrib": "sb3-contrib",
    "RLlib": "ray", "RSL-RL": "rsl-rl-lib", "Tianshou": "tianshou", "skrl": "skrl",
    "CleanRL": "cleanrl", "TorchRL": "torchrl", "TF-Agents": "tf-agents", "Acme": "dm-acme",
    "Brax": "brax", "Gymnasium": "gymnasium", "Gym": "gym", "Isaac Lab": "isaaclab",
    "Isaac Gym": "isaacgym", "PyBullet": "pybullet", "DeepMind Control": "dm-control",
    "PyTorch": "torch", "TensorFlow": "tensorflow", "JAX": "jax",
}
VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}(?:(?:a|b|rc|\.post|\.dev)[0-9]{1,8})?(?:\+(?:cpu|cu[0-9]{2,4}))?")


def _probe(distributions=()):
    if sys.platform != "linux" or not set(distributions).issubset(DISTRIBUTIONS.values()):
        return None
    env = {"HOME": str(Path.home()), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin",
           "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    try:
        proc = subprocess.run(["/usr/bin/python3", "-I", "-S", "-B", "-c", PROBE, *distributions],
                              cwd="/", env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=12, check=False)
        if proc.returncode or len(proc.stdout) > 2048:
            return None
        raw = json.loads(proc.stdout)
        required = {"python", "viewer", *PACKAGES, *distributions}
        if not isinstance(raw, dict) or set(raw) != required or type(raw["viewer"]) is not bool:
            return None
        for name in required - {"viewer"}:
            version = raw[name]
            if version is None and name != "python":
                continue
            if not isinstance(version, str) or not VERSION.fullmatch(version):
                return None
        return raw
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        return None


def inspect(labels=()):
    lines = []
    result = {"来源": "本机强化学习环境", "记录": lines,
              "说明": "仅检查系统解释器，项目虚拟环境可能不同。未启动训练或加载权重。"}
    labels = set(labels)
    selected = {name: key for name, key in DISTRIBUTIONS.items() if name in labels}
    runtime = _probe(tuple(selected.values()))
    if runtime is None:
        result["错误"] = "未能核验 Ubuntu 系统 Python 及其用户包，请检查解释器及依赖。"
        return result
    lines.append(f"本次检查系统 Python {runtime['python']}（/usr/bin/python3，含用户安装的包）。")
    imports = [f"{label} {runtime[key] or '未通过导入检查'}" for key, label in PACKAGES.items()]
    lines.append("导入检查　" + "，".join(imports) + "。")
    lines.append("MuJoCo 查看器和 GLFW 可导入，未测试窗口渲染。" if runtime["viewer"] and runtime["glfw"]
                 else "查看器依赖未通过，图形窗口可用性未知。")
    if selected:
        packages = []
        for label, key in selected.items():
            name = "Ray（RLlib 所属发行包）" if key == "ray" else label
            packages.append(f"{name} {runtime[key] or '未发现安装记录'}")
        lines.append("项目相关发行包（仅查安装记录，未验证导入）　" + "，".join(packages) + "。")
    if any(label in labels and not runtime[key] for key, label in PACKAGES.items()):
        result["错误"] = "部分项目相关依赖未通过导入检查，请在实际训练解释器中核对。"
    return result


def assess_capacity(results):
    def reading(name):
        data = results.get(name, {})
        return {} if "错误" in data else data

    cpu = reading("get_cpu_info")
    memory = reading("get_memory_info")
    disk = reading("get_disk_info")
    gpu = reading("get_gpu_info")
    python = reading("get_python_env")
    threads = cpu.get("逻辑处理器数") or cpu.get("物理核心数")
    free = memory.get("当前可用内存 (GiB)")
    group = (memory.get("cgroup") or {}).get("距限额余量 (GiB)")
    if group is not None and free is not None:
        free = min(group, free)
    volume = disk.get("根文件系统", {})
    space = volume.get("剩余空间 (GiB)")
    if not threads or free is None:
        decision = "缺少 CPU 或可用内存读数，无法判断本机可运行的规模。"
    elif free <= 0 or space == 0:
        decision = "当前内存或根分区余量不足，建议先释放资源再试。"
    else:
        decision = "从 CPU 和可用内存看，可以先做单环境、小状态空间的强化学习实验，例如表格型 Q 学习。"
    lines = ["### 强化学习可行性 · 仅本地评估", decision]
    if cpu:
        kind = "逻辑处理器" if cpu.get("逻辑处理器数") else "物理核心"
        lines.append(f"CPU　{cpu.get('型号') or '型号未知'}，{kind}数 {threads or '未知'}。")
    if free is not None:
        limit = "（已考虑可见的进程组限额）" if group is not None else ""
        lines.append(f"可用内存约 {free} GiB{limit}。")
    if space is not None:
        lines.append(f"根分区剩余 {space} GiB。保存检查点前还需确认目标分区。")
    for drive in disk.get("固定盘", []):
        if drive.get("剩余空间 (GiB)") is not None:
            lines.append(f"{drive['盘符']} 剩余 {drive['剩余空间 (GiB)']} GiB。")
    for card in gpu.get("NVIDIA 显卡") or gpu.get("显示适配器") or []:
        if isinstance(card, str):
            lines.append("GPU　" + card)
            continue
        name = card.get("型号") or card.get("厂商") or "型号未知"
        vram, total = card.get("空闲显存 (GiB)"), card.get("总显存 (GiB)")
        capacity = f"，总显存 {total} GiB" if total is not None else ""
        free_vram = f"，空闲显存 {vram} GiB。" if vram is not None else "，空闲显存未知。"
        lines.append("GPU　" + name + capacity + free_vram)
    if python:
        lines.append(f"RoboPilot 所用 Python {python.get('Python 版本') or '版本未知'}，训练环境可能不同。")
    if gpu:
        if gpu.get("CUDA 驱动可枚举设备数"):
            lines.append("CUDA 驱动能枚举设备，框架能否调用还需单独验证。")
        cuda = gpu.get("PyTorch CUDA 可用")
        if cuda is True:
            lines.append("当前 PyTorch 报告 CUDA 可用，尚未验证实际运算或峰值显存。")
        elif cuda is False:
            lines.append("当前 PyTorch 报告 CUDA 不可用。轻量实验可以用 CPU。")
        elif gpu.get("当前环境 PyTorch") == "未在当前环境找到":
            lines.append("当前解释器未发现 PyTorch。若要用它训练，请在实际训练环境核对安装和 CUDA。")
        else:
            lines.append("未确认 PyTorch 的 CUDA 可用性，不能仅凭显卡型号判断。")
    if failures := [name for name, data in results.items() if "错误" in data]:
        lines.append("未取得读数　" + "、".join(failures) + "。")
    lines.append("未启动训练或加载权重。图像输入、多环境并行或大型仿真的需求取决于任务，建议先用单环境测内存和显存峰值。")
    return "\n\n".join(lines)
