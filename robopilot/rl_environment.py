import json
import os
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree

from . import h10


PROBE = """
import importlib, json, site, sys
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
print(json.dumps(versions))
"""
PACKAGES = {"numpy": "NumPy", "mujoco": "MuJoCo", "scipy": "SciPy", "glfw": "GLFW"}
CORE = ("train10.py", "loop10.py", "control10.py", "io10.py", "model10.py")
ASSETS = Path("h9_belt/mujoco/assets")


def _probe():
    if sys.platform != "linux":
        return None
    env = {"HOME": str(Path.home()), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin",
           "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    try:
        proc = subprocess.run(["/usr/bin/python3", "-I", "-S", "-B", "-c", PROBE], cwd="/", env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=12, check=False)
        if proc.returncode or len(proc.stdout) > 1024:
            return None
        raw = json.loads(proc.stdout)
        if not isinstance(raw, dict) or set(raw) != {"python", "viewer", *PACKAGES} or type(raw["viewer"]) is not bool:
            return None
        for name in ("python", *PACKAGES):
            version = raw[name]
            if version is None and name != "python":
                continue
            if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}", version):
                return None
        return raw
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        return None


def _file(folder, name):
    path = h10._safe_path(folder, name)
    return path.is_file() and path.stat().st_size > 0


def _project(root):
    if str(root).startswith(("//", "\\")):
        raise ValueError
    root = Path(root)
    if not root.is_dir() or root.is_symlink() or root.resolve().is_relative_to(Path(__file__).resolve().parents[1] / "tests"):
        raise ValueError
    lab = root if root.name == "h10_loop" else h10._safe_path(root, h10.LAB)
    files = sum(_file(lab, file) for file in CORE)
    cad = _file(lab.parent, "h9_belt/design/components.csv")
    model = h10._safe_path(lab, "H10.xml")
    if not model.is_file() or model.stat().st_size > 1024 * 1024:
        raise ValueError
    with model.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024 or b"<!" in data or b"\x00" in data:
        raise ValueError
    tree = ElementTree.fromstring(data.decode("utf-8-sig"))
    meshes = {node.get("file", "") for node in tree.findall("asset/mesh")}
    if tree.tag != "mujoco" or not 0 < len(meshes) <= 1024:
        raise ValueError
    count = 0
    for name in meshes:
        path = Path(name)
        if path.parent != Path("..") / ASSETS or path.suffix != ".msh" or "\\" in name or ":" in name:
            raise ValueError
        count += _file(lab.parent, ASSETS / path.name)
    summary = (f"H10 训练源码 {files}/{len(CORE)}，CAD 清单{'存在' if cad else '缺失'}，"
               f"H10.xml 可解析，引用的网格文件 {count}/{len(meshes)}。")
    return summary, files == len(CORE) and cad and count == len(meshes)


def inspect(root):
    result = {"来源": "本机强化学习环境", "记录": []}
    lines = result["记录"]
    problems = []
    runtime = _probe()
    if runtime is None:
        problems.append("未能核验 Ubuntu 系统 Python 及其用户包，请检查解释器及依赖。")
    else:
        lines.append(f"本次检查系统 Python {runtime['python']}（/usr/bin/python3，含用户安装的包）。")
        lines.append("，".join(f"{label} {runtime[key] or '未通过导入检查'}" for key, label in PACKAGES.items()) + "。")
        if runtime["numpy"] and runtime["mujoco"]:
            lines.append("ARS 核心依赖可导入。H10 平衡训练使用 CPU，无需 PyTorch 或 CUDA。")
        else:
            problems.append("ARS 核心依赖不完整，请在训练解释器中核对 MuJoCo 和 NumPy。")
        if not runtime["scipy"]:
            lines.append("LQR 对照依赖 SciPy，请单独核对。")
        lines.append("MuJoCo 查看器和 GLFW 可导入，未测试窗口渲染。" if runtime["viewer"] and runtime["glfw"]
                     else "查看器依赖未通过，图形窗口可用性未知。")
    if not root:
        lines.append("未指定 H10 项目，仅核对系统环境。可用 --h10 指定工程目录。")
    else:
        try:
            detail, complete = _project(root)
            lines.append(detail)
            if not complete:
                problems.append("项目文件不完整，请核对源码、CAD 清单及网格资源。")
        except (OSError, ValueError, RuntimeError, ElementTree.ParseError):
            problems.append("无法核对 H10 模型资源，请检查工程目录、H10.xml 和引用路径。")
    if problems:
        result["错误"] = " ".join(problems)
    result["说明"] = "只检查软件依赖和项目文件，未运行训练或加载权重。"
    return result
