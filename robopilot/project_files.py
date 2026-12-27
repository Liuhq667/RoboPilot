from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat

from .privacy import safe_text


MAX_DEPTH = 14
MAX_DIRS = 4096
MAX_ENTRIES = 50000
MAX_FILES = 2048
MAX_FILE = 512 * 1024
MAX_BYTES = 32 * 1024 * 1024
EXCLUDED = frozenset("""
    __pycache__ venv virtualenv miniconda3 anaconda3 site_packages dist_packages
    node_modules third_party vendor deps build dist install target cache caches test tests
    fixture fixtures data dataset datasets training_data train_data replay replays buffers
    output outputs log logs runs checkpoints checkpoint ckpt weights snapshots artifacts
    results handoff_results tb tensorboard wandb mlruns secrets credentials keyrings
""".split())
PRIVATE = re.compile(
    r"(?i)(?:^|[ ._-])(?:secret[s]?|credentials?|passwd|passwords?|tokens?|api[._-]?keys?|"
    r"private[._-]?keys?|id_(?:rsa|ed25519)|auth|keyring|sk|gh[pousr]|github_pat)(?:[ ._-]|$)"
    r"|[a-z0-9]{32,}|密钥|密码|凭据")
MANIFEST = re.compile(r"(?:requirements[\w.-]*\.txt|pyproject\.toml|setup\.cfg|environment\.ya?ml)")
PRIORITY = re.compile(r"(?:^|/)(?:train|learn|agent|policy|main|run|algorithm|runner|ppo|sac|dqn)[^/]*\.py$")


@dataclass
class Inventory:
    root: Path
    files: list[str]
    limited: bool


def _directory(name):
    return (not name.startswith(".") and name.casefold().replace("-", "_") not in EXCLUDED
            and not PRIVATE.search(name))


def _source(name):
    return (name.endswith(".py") and not name.startswith("test_") and not name.endswith("_test.py")
            and name != "conftest.py") or bool(MANIFEST.fullmatch(name))


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not _linked(info)


def _root(value):
    text = str(value)
    if not text.strip() or not safe_text(text) or text.startswith(("//", "\\")):
        raise ValueError
    if text.startswith("~") and not text.startswith(("~/", "~\\")):
        raise ValueError
    path = Path(value).expanduser().absolute()
    if ".." in path.parts or path == Path.home() or path in Path.home().parents:
        raise ValueError
    if path == Path(path.anchor) or path.as_posix() in ("/tmp", "/home", "/mnt", "/media", "/opt"):
        raise ValueError
    system = ("bin", "boot", "dev", "etc", "lib", "lib64", "proc", "root", "run", "sbin", "sys", "usr", "var")
    if os.name == "nt":
        system = ("windows", "program files", "program files (x86)", "programdata", "system volume information")
    if path.parts[1].casefold() in system:
        raise ValueError
    for item in (*reversed(path.parents), path):
        if item.name and not _directory(item.name):
            raise ValueError
        info = item.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError
    return path


@contextmanager
def _open(path, directory=False):
    if os.name == "nt":
        if directory:
            yield _root(path)
            return
        _root(path.parent)
        expected = path.lstat()
        if not _regular(expected):
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    else:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.anchor, flags | os.O_DIRECTORY)
    try:
        if os.name != "nt":
            for index, name in enumerate(path.parts[1:], 1):
                mode = flags | os.O_DIRECTORY if directory or index < len(path.parts) - 1 else flags
                previous = fd
                fd = os.open(name, mode, dir_fd=previous)
                os.close(previous)
        elif not os.path.samestat(expected, os.fstat(fd)):
            raise ValueError
        yield fd
    finally:
        os.close(fd)


def _priority(name):
    value = name.casefold()
    return (0 if MANIFEST.fullmatch(value.rsplit("/", 1)[-1]) else 1 if PRIORITY.search(value) else 2,
            value.count("/"), value, name)


def inventory(root):
    try:
        base = _root(root)
    except (OSError, TypeError, ValueError, RuntimeError):
        raise ValueError("请选择本机独立项目目录。") from None
    result = Inventory(base, [], False)
    folders = deque([(base, 0)])
    files = []
    remaining = MAX_ENTRIES
    count = 1
    while folders and remaining:
        folder, depth = folders.popleft()
        children = []
        try:
            with _open(folder, True) as handle, os.scandir(handle) as entries:
                for entry in entries:
                    if not remaining:
                        result.limited = True
                        break
                    remaining -= 1
                    name = entry.name
                    if name.casefold() == "pyvenv.cfg":
                        children.clear()
                        files = [pair for pair in files if (base / pair[0]).parent != folder]
                        break
                    if not _directory(name) or not re.fullmatch(r"[\w +.-]{1,120}", name):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if _linked(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= MAX_DEPTH or count >= MAX_DIRS:
                            result.limited = True
                        else:
                            children.append((folder / name, depth + 1))
                            count += 1
                    elif _regular(info) and _source(name.casefold()):
                        if info.st_size > MAX_FILE:
                            result.limited = True
                        else:
                            relative = (folder / name).relative_to(base).as_posix()
                            files.append((relative, info.st_size))
        except (ValueError, OSError):
            result.limited = True
        folders.extend(sorted(children))
    result.limited |= bool(folders)
    size = 0
    for name, length in sorted(files, key=lambda pair: _priority(pair[0])):
        if len(result.files) >= MAX_FILES or size + length > MAX_BYTES:
            result.limited = True
            continue
        result.files.append(name)
        size += length
    return result


def read_text(index, path):
    if path not in index.files:
        raise ValueError("未列入项目源码清单。")
    return _read(index, path, _source)


def _resource(index, path, allowed):
    parts = path.split("/")
    if not 1 <= len(parts) <= MAX_DEPTH + 1 or not allowed(parts[-1].casefold()):
        raise ValueError
    for part in parts:
        if not _directory(part) or not re.fullmatch(r"[\w +.-]{1,120}", part):
            raise ValueError
    return index.root.joinpath(*parts)


def has_mesh(index, path):
    try:
        file = _resource(index, path, lambda name: name.endswith((".msh", ".stl", ".obj")))
        with _open(file.parent, True) as parent:
            info = file.lstat() if os.name == "nt" else os.stat(file.name, dir_fd=parent, follow_symlinks=False)
            return _regular(info) and info.st_size > 0
    except (OSError, ValueError):
        return False


def read_model(index, path):
    return _read(index, path, lambda name: name.endswith(".xml"))


def _read(index, path, allowed):
    try:
        file = _resource(index, path, allowed)
        with _open(file) as fd:
            info = os.fstat(fd)
            if not _regular(info) or info.st_size > MAX_FILE:
                raise ValueError
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(MAX_FILE + 1)
            if len(data) > MAX_FILE or b"\0" in data:
                raise ValueError
            return data.decode("utf-8-sig")
    except (ValueError, OSError):
        raise ValueError("源码文件不可用。") from None
