from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re
import subprocess

from robopilot.privacy import training_record
from . import package_source as package


FIXTURES = "96f185274e7f818b7dfecacbafb51b4fc3eb442d0e14dc5503b62d7b49ff1497"
SYNTHETIC_TESTS = {
    "tests/test_metrics.py": "c4ab134f14863b6401f9db4336e5cb715766e54bd447df157e9ef9fe6dced185",
    "tests/test_private_runs.py": "40d4ec55754ea31ea6f888c9f929b643c7e5529b18600b481f25de8987117068",
    "tests/test_transport.py": "46a4b8015d2225f46eadbf33d4db4accf8450344321fc87f6454ca0aa28447a3",
}
CREDENTIAL = re.compile(
    rb"""(?i)(?:sk-|gh[pousr]_|github_pat_)[\w-]{16,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"""
    rb"""|(?:api[_-]?key|access_token|client_secret|password)["']?\s*[:=]\s*(?:["'][\w./+=-]{20,}|[\w/+=-]{20,})"""
    rb"""|bearer\s+[\w./+=-]{20,}|https?://[^\s/@]+:[^\s/@]+@"""
)


def check_files(files):
    fixtures = sha256()
    for name, data in sorted(files.items()):
        package.check_public(name, data)
        if CREDENTIAL.search(data) or b"\0" in data:
            raise ValueError("发现疑似凭据或二进制内容，停止发布。")
        if name.startswith("tests/fixtures/"):
            fixtures.update(name.encode() + b"\0" + sha256(data).digest())
        elif (PurePosixPath(name).suffix.lower() in {".json", ".jsonl", ".csv", ".log", ".local", ".db", ".env"}
              or training_record(data.decode("utf8")) and sha256(data).hexdigest() != SYNTHETIC_TESTS.get(name)):
            raise ValueError("发现清单外的数据或疑似训练记录，停止发布。")
    if fixtures.hexdigest() != FIXTURES:
        raise ValueError("合成测试样例已变化，请先单独审查来源。")


def check_index(files, index):
    if files.keys() != index.keys():
        raise ValueError("暂存区与源码清单不一致。")
    for name, data in files.items():
        mode = "100755" if name.endswith(".sh") else "100644"
        if index[name] != (mode, data.replace(b"\r\n", b"\n")):
            raise ValueError("暂存文件的权限或内容与审核过的源码不一致。")


def git(*args, data=None):
    return subprocess.check_output(["git", *args], input=data, cwd=package.ROOT)


def read_index(files):
    records = {}
    for line in git("ls-files", "--stage", "-z").split(b"\0")[:-1]:
        meta, path = line.split(b"\t", 1)
        mode, oid, stage = meta.split()
        name = path.decode("utf8")
        if stage != b"0" or name not in files or mode not in (b"100644", b"100755"):
            raise ValueError("暂存区有未合并、未批准或非常规文件。")
        records[name] = mode.decode(), oid
    stream = BytesIO(git("cat-file", "--batch", data=b"".join(oid + b"\n" for _, oid in records.values())))
    index = {}
    for name, (mode, oid) in records.items():
        ident, kind, size = stream.readline().split()
        if ident != oid or kind != b"blob" or int(size) > len(files[name]):
            raise ValueError("Git 对象不匹配。")
        index[name] = mode, stream.read(int(size))
        if stream.read(1) != b"\n":
            raise ValueError("Git 文件读取不完整。")
    return index


def verify():
    files = {name: package.prepare(name) for name in package.FILES}
    if len(files) != len(package.FILES):
        raise ValueError("清单重复。")
    check_files(files)
    check_index(files, read_index(files))
    git("diff", "--cached", "--check")
    print(f"通过 · 核对 {len(files)} 个暂存文件、内容与权限，合成测试样例摘要一致。")


if __name__ == "__main__":
    try:
        verify()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error) if isinstance(error, ValueError) else "无法完成 Git 核验。") from None
