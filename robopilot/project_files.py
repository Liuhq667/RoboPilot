from collections import defaultdict, deque
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat

from .privacy import linked, local_folder, read_bytes_at, regular_file, safe_text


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
COMPONENT = re.compile(r"[\w +.-]{1,120}")
PRIORITY = re.compile(r"(?:^|/)(?:train|learn|agent|policy|main|run|algorithm|runner|ppo|sac|dqn)[^/]*\.py$")


@dataclass
class Inventory:
    root: Path
    sizes: dict[str, int]
    limited: bool = False

    @property
    def files(self):
        return list(self.sizes)


def _directory(name):
    return (not name.startswith(".") and name.casefold().replace("-", "_") not in EXCLUDED
            and not PRIVATE.search(name))


def _source(name):
    return (name.endswith(".py") and not name.startswith("test_") and not name.endswith("_test.py")
            and name != "conftest.py") or bool(MANIFEST.fullmatch(name))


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
        if linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError
    return path


def _priority(name):
    value = name.casefold()
    return (0 if MANIFEST.fullmatch(value.rsplit("/", 1)[-1]) else 1 if PRIORITY.search(value) else 2,
            value.count("/"), value, name)


def inventory(root, check=lambda: None):
    try:
        base = _root(root)
    except (OSError, TypeError, ValueError, RuntimeError):
        raise ValueError("请选择本机独立项目目录。") from None
    result = Inventory(base, {})
    folders = deque([("", 0)])
    files = []
    remaining = MAX_ENTRIES
    count = 1
    while folders and remaining:
        check()
        prefix, depth = folders.popleft()
        children, candidates = [], []
        try:
            with local_folder(base / prefix) as handle, os.scandir(handle) as entries:
                for entry in entries:
                    if not remaining:
                        result.limited = True
                        break
                    remaining -= 1
                    name = entry.name
                    folded = name.casefold()
                    if folded == "pyvenv.cfg":
                        break
                    directory = entry.is_dir(follow_symlinks=False)
                    if not directory and not _source(folded):
                        continue
                    if not COMPONENT.fullmatch(name) or not _directory(name):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if linked(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= MAX_DEPTH or count + len(children) >= MAX_DIRS:
                            result.limited = True
                        else:
                            children.append((prefix + name + "/", depth + 1))
                    elif regular_file(info) and not directory:
                        if info.st_size > MAX_FILE:
                            result.limited = True
                        else:
                            candidates.append((prefix + name, info.st_size))
                else:
                    count += len(children)
                    folders.extend(sorted(children))
                    files.extend(candidates)
        except (ValueError, OSError):
            result.limited = True
    result.limited |= bool(folders)
    size = 0
    for name, length in sorted(files, key=lambda pair: _priority(pair[0])):
        if len(result.sizes) >= MAX_FILES or size + length > MAX_BYTES:
            result.limited = True
            continue
        result.sizes[name] = length
        size += length
    return result


def read_text(index, path):
    if path not in index.sizes:
        raise ValueError("未列入项目源码清单。")
    return _read(index, path, _source, index.sizes[path])


def _resource(index, path, allowed):
    parts = path.split("/")
    if not 1 <= len(parts) <= MAX_DEPTH + 1 or not allowed(parts[-1].casefold()):
        raise ValueError
    for part in parts:
        if not _directory(part) or not COMPONENT.fullmatch(part):
            raise ValueError
    return index.root.joinpath(*parts)


def has_mesh(index, path):
    try:
        file = _resource(index, path, lambda name: name.endswith((".msh", ".stl", ".obj")))
        with local_folder(file.parent) as parent:
            info = file.lstat() if os.name == "nt" else os.stat(file.name, dir_fd=parent, follow_symlinks=False)
            return regular_file(info) and info.st_size > 0
    except (OSError, ValueError):
        return False


def read_model(index, path):
    return _read(index, path, lambda name: name.endswith(".xml"))


def _read_bytes(parent, name, expected):
    data = read_bytes_at(parent, name, MAX_FILE, expected)
    if b"\0" in data:
        raise ValueError
    return data


def _read(index, path, allowed, expected=None):
    try:
        file = _resource(index, path, allowed)
        with local_folder(file.parent) as parent:
            return _read_bytes(parent, file.name, expected).decode("utf-8-sig")
    except (ValueError, OSError):
        raise ValueError("源码文件不可用。") from None


def sources(index):
    by_folder = defaultdict(list)
    for path in index.sizes:
        by_folder[path.rpartition("/")[0]].append(path)
    for paths in by_folder.values():
        items = iter(paths)
        try:
            directory = _resource(index, paths[0], _source).parent
            with local_folder(directory) as parent:
                for path in items:
                    name = path.rpartition("/")[2]
                    try:
                        raw = _read_bytes(parent, name, index.sizes[path])
                    except (ValueError, OSError):
                        raw = None
                    yield path, raw
        except (ValueError, OSError):
            for path in items:
                yield path, None
