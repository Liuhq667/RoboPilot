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
