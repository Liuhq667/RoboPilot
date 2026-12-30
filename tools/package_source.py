import ast
import hashlib
import io
from pathlib import Path
import re
import tokenize
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
FILES = """
.gitattributes
.dockerignore
.gitignore
Dockerfile
README.md
requirements-pi.txt
requirements-windows.lock
requirements.txt
RoboPilot-Online.cmd
RoboPilot.cmd
robopilot-pi.sh
robopilot-ubuntu.sh
robopilot/__init__.py
robopilot/__main__.py
robopilot/adapters.py
robopilot/agent_runtime.py
robopilot/autonomy.py
robopilot/commands.py
robopilot/credentials.py
robopilot/integrations.py
robopilot/project_flow.py
robopilot/project_review.py
robopilot/request_policy.py
robopilot/catalog.py
robopilot/chooser.py
robopilot/graph.py
robopilot/knowledge.py
robopilot/memory.py
robopilot/mcp_bridge.py
robopilot/metrics.py
robopilot/h10.py
robopilot/experiment_layout.toml
robopilot/rl_environment.py
robopilot/rl_signals.py
robopilot/project_commands.py
robopilot/project_files.py
robopilot/project_scan.py
robopilot/project_report.py
robopilot/h10_evaluation.py
robopilot/h10_search.py
robopilot/planning.py
robopilot/sim2real.py
robopilot/meter.py
robopilot/model_picker.py
robopilot/offline.py
robopilot/openai_responses.py
robopilot/operations.py
robopilot/pc_tools.py
robopilot/linux_gpu.py
robopilot/linux_journal.py
robopilot/linux_keyring.py
robopilot/linux_resources.py
robopilot/pricing.py
robopilot/privacy.py
robopilot/profiles.py
robopilot/providers.py
robopilot/robot.py
robopilot/ros_read.py
robopilot/serial_capture.py
robopilot/session.py
robopilot/settings_panel.py
robopilot/system_tools.py
robopilot/telemetry.py
robopilot/tools.py
robopilot/training.py
robopilot/transport.py
robopilot/ui.py
robopilot/ui.tcss
tests/__init__.py
tests/evaluation.py
tests/benchmark.py
tests/ubuntu_eval.py
tests/test_ubuntu_eval.py
tests/test_linux_resources.py
tests/test_linux_gpu.py
tests/test_linux_journal.py
tests/test_linux_keyring.py
tests/test_ubuntu_launcher.py
tests/test_ubuntu_routes.py
tests/support.py
tests/test_real_environment.py
tests/test_package_source.py
tests/test_catalog.py
tests/test_chat_connections.py
tests/test_chooser.py
tests/test_graph.py
tests/test_facts.py
tests/test_mcp_bridge.py
tests/test_metrics.py
tests/test_h10.py
tests/test_boundaries.py
tests/test_project_flow.py
tests/test_verified_review.py
tests/test_rl_environment.py
tests/test_rl_signals.py
tests/test_project_files.py
tests/test_project_scan.py
tests/test_project_review.py
tests/test_h10_evaluation.py
tests/test_h10_search.py
tests/test_planning.py
tests/test_sim2real.py
tests/test_knowledge.py
tests/test_meter.py
tests/test_model_picker.py
tests/test_model_switch.py
tests/test_autonomy.py
tests/test_operations.py
tests/test_pc_tools.py
tests/test_profiles.py
tests/test_providers.py
tests/test_robot.py
tests/test_serial_capture.py
tests/test_session.py
tests/test_private_runs.py
tests/test_settings_panel.py
tests/test_system_tools.py
tests/test_telemetry.py
tests/test_training.py
tests/test_transport.py
tests/test_ui.py
knowledge/locomotion.md
knowledge/operations.md
knowledge/robot.md
knowledge/yolo.md
skills/locomotion.md
skills/operations.md
skills/robot.md
skills/yolo.md
tests/fixtures/healthy.log
tests/fixtures/invalid.json
tests/fixtures/mcp.json
tests/fixtures/mcp_demo.py
tests/fixtures/partial.json
tests/fixtures/ppo.csv
tests/fixtures/robot-demo.log
tests/fixtures/robot-healthy.json
tests/fixtures/robot.json
tests/fixtures/sim2real.json
tests/fixtures/telemetry-healthy.json
tests/fixtures/telemetry.json
tests/fixtures/training.json
tests/fixtures/training_comparison.json
tests/fixtures/yolo.csv
docs/DEPLOY.md
docs/KNOWLEDGE.md
docs/MCP.md
docs/METRICS.md
docs/H10.md
docs/PROJECTS.md
docs/SIM2REAL.md
docs/LOCOMOTION.md
docs/MODELS.md
docs/PI.md
docs/ROBOT.md
docs/SYSTEM.md
docs/TELEMETRY.md
docs/TESTING.md
docs/PERFORMANCE.md
docs/USAGE.md
docs/UBUNTU_VALIDATION.md
docs/chooser.svg
docs/home.svg
docs/diagnosis.svg
docs/picker.svg
docs/settings.svg
tools/package_source.py
tools/verify_release.py
""".split()
SCOPES = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def clean_python(source, filename):
    tree = ast.parse(source, filename)
    lines = source.split("\n")
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            index = token.start[0] - 1
            lines[index] = lines[index][:token.start[1]].rstrip() or None
    for node in list(ast.walk(tree)):
        if not isinstance(node, SCOPES) or ast.get_docstring(node, clean=False) is None:
            continue
        doc = node.body.pop(0)
        for index in range(doc.lineno - 1, doc.end_lineno):
            lines[index] = None
        if not node.body and not isinstance(node, ast.Module):
            lines[doc.lineno - 1] = " " * doc.col_offset + "pass"
            node.body.append(ast.Pass())
    code = "\n".join(line for line in lines if line is not None).strip("\n")
    code = code + "\n" if code else ""
    if ast.dump(tree) != ast.dump(ast.parse(code, filename)):
        raise ValueError(f"代码结构发生变化，已停止打包。请检查 {filename}")
    compile(code, filename, "exec")
    return code


LOCAL_FILE = re.compile(
    r"(?i)(?:^|/)(?:learn_.*\.md|walkthrough\.md|agent\.md|(?:test_)?lessons\.py|build_course\.py|"
    r"course\.html|robopilot-guide.*\.html)$"
)
LOCAL_CONTENT = re.compile(r"(?m)^#{1,3} (?:第[一二三四五六七八九十]+课|第 [0-9]+ 章)".encode())


def check_public(name, data):
    if (LOCAL_FILE.search(name) or name.startswith("dist/") or LOCAL_CONTENT.search(data)
            or name.lower().endswith(".html") and b"data-robopilot-course" in data):
        raise ValueError("本地学习资料与生成物不能发布。")


def prepare(name):
    path = ROOT / name
    if not path.is_file() or path.resolve() != path or not path.is_relative_to(ROOT) or ".." in path.parts:
        raise ValueError(f"文件不在源码目录内或不存在。请检查 {name}")
    source = path.read_text(encoding="utf-8-sig")
    if name.endswith(".py"):
        source = clean_python(source, name)
    elif name.endswith(".sh") or name.startswith("requirements") or name == ".dockerignore":
        source = re.sub(r"(?m)^#(?!\!).*(?:\n|$)", "", source)
    elif name.endswith(".cmd"):
        source = source.replace("\n", "\r\n")
    elif name.endswith(".svg"):
        source = re.sub(r"(?m)^[ \t]+$", "", source)
    if re.search(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?<![A-Za-z0-9_])(?:sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{16,}", source):
        raise ValueError(f"文件可能包含凭据，已停止打包。请检查 {name}")
    data = source.encode("utf-8")
    check_public(name, data)
    return data


def retire_older(folder, version):
    current = tuple(map(int, version.split(".")))
    for old in folder.glob("RoboPilot-*-source.zip"):
        match = re.fullmatch(r"RoboPilot-(\d+\.\d+\.\d+)-source\.zip", old.name)
        if not match or tuple(map(int, match[1].split("."))) >= current:
            continue
        sidecar = old.with_suffix(".zip.sha256")
        try:
            if any(p.resolve() != p or not p.is_file() for p in (old, sidecar)):
                continue
            if sidecar.stat().st_size > 256:
                continue
            with old.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if sidecar.read_bytes().splitlines() != [f"{digest}  {old.name}".encode()]:
                continue
            with ZipFile(old) as archive:
                entry = archive.getinfo("RoboPilot/robopilot/__init__.py")
                if entry.file_size > 4096 or f'__version__ = "{match[1]}"'.encode() not in archive.read(entry).splitlines():
                    continue
            old.unlink()
            sidecar.unlink()
        except (BadZipFile, KeyError, OSError, RuntimeError):
            print(f"旧版文件未完全清理，请检查 {old.name}")


def build(*, retire=True):
    files = {name: prepare(name) for name in FILES}
    if len(files) != len(FILES):
        raise ValueError("打包清单有重复路径。")
    version = re.search(rb'__version__ = "(\d+\.\d+\.\d+)"', files["robopilot/__init__.py"])[1].decode()
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo("RoboPilot/" + name)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    folder = ROOT / "dist"
    if folder.resolve() != folder:
        raise ValueError("请使用项目内的 dist 目录。")
    folder.mkdir(exist_ok=True)
    output = folder / f"RoboPilot-{version}-source.zip"
    checksum = output.with_suffix(".zip.sha256")
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    for dest, content in ((output, data), (checksum, f"{digest}  {output.name}\n".encode())):
        if dest.resolve() != dest:
            raise ValueError("请检查产物路径。")
        if dest.exists():
            if dest.read_bytes() != content:
                raise FileExistsError(f"{dest.name} 已存在且内容不同，请更新版本号后重试。")
        else:
            with dest.open("xb") as stream:
                stream.write(content)
    if output.read_bytes() != data or checksum.read_bytes() != f"{digest}  {output.name}\n".encode():
        raise OSError("发布文件回读不一致，保留已有版本。")
    if retire:
        retire_older(folder, version)
    print(f"{output.name}  {len(files)} 个文件  SHA-256 {digest}")


if __name__ == "__main__":
    build()
