from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat


_SENSITIVE = re.compile(
    r"(?<![A-Za-z0-9_])sk-[\w-]{8,}|bearer\s+\S{6,}|-----BEGIN [^\n]*PRIVATE KEY-----"
    r"|(?<![A-Za-z0-9_])(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}"
    r"|(?:api[_-]?key|token|password|secret|密码|密钥)[\"']?\s*[:=：]\s*[\"']?\S{4,}",
    re.IGNORECASE,
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


_METRIC = (r"mean_return|mean_reward|ep_rew_mean|approx_kl|clip_fraction|fall_rate|"
           r"train_loss|val_loss|val_quality|train_mean_score|val_pass|box_loss|metrics/map50")
_RECORD = re.compile(
    r"""(?:^|[,\t /"'])(?:""" + _METRIC + r")[^\r\n]{0,512}\r?\n"
    r"""[ \t"']*[-+]?\d[^\r\n,\t]{0,64}[,\t]|"""
    r"""["'](?:""" + _METRIC + r""")["']\s*:\s*\[?\s*[-+]?\d""", re.I | re.M,
)


def training_record(text):
    return bool(_RECORD.search(text))


def safe_text(text: str, key: str = "") -> bool:
    return (isinstance(text, str) and not (key and key in text)
            and not _CONTROLS.search(text) and not _SENSITIVE.search(text))


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def linked(info):
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def regular_file(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not linked(info)


def _windows_folder(path):
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        if linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError
    return path


@contextmanager
def local_folder(path):
    if not path.is_absolute() or str(path).startswith(("//", "\\\\")):
        raise ValueError
    if os.name == "nt":
        yield _windows_folder(path)
        return
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    fd = os.open(path.anchor, flags)
    try:
        for name in path.parts[1:]:
            previous = fd
            fd = os.open(name, flags, dir_fd=previous)
            os.close(previous)
        yield fd
    finally:
        os.close(fd)


_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def read_bytes_at(parent, name, limit, expected=None, *, tail=False):
    if not name or name in (".", "..") or "/" in name or (os.name == "nt" and ("\\" in name or ":" in name)):
        raise ValueError
    windows = os.name == "nt"
    if windows:
        name, parent = _windows_folder(parent) / name, None
    before = None
    if expected is None or windows:
        before = os.lstat(name, dir_fd=parent)
        if not regular_file(before) or (not tail and before.st_size > limit):
            raise ValueError
    fd = os.open(name, _READ_FLAGS, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not regular_file(info) or (not tail and info.st_size > limit):
            raise ValueError
        if expected is not None and info.st_size != expected:
            raise ValueError
        if before and (not os.path.samestat(before, info) or not tail and info.st_size != before.st_size):
            raise ValueError
        if tail:
            offset = max(0, info.st_size - limit - 1)
            os.lseek(fd, offset, os.SEEK_SET)
            data = os.read(fd, info.st_size - offset)
            return data.partition(b"\n")[2] if info.st_size > limit else data
        data = os.read(fd, info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError
        return data
    finally:
        os.close(fd)


def read_local(path, limit, *extensions):
    path = Path(path)
    if str(path).startswith(("//", "\\\\")) or path.suffix.lower() not in extensions:
        raise ValueError
    with local_folder(path.absolute().parent) as parent:
        return read_bytes_at(parent, path.name, limit)


def read_json(path, limit=65536, *, allow_lines=False):
    path = Path(path)
    extensions = (".json", ".jsonl") if allow_lines else (".json",)
    text = read_local(path, limit, *extensions).decode("utf-8-sig")
    if allow_lines:
        text = text.strip()
        if path.suffix.lower() == ".jsonl" and text:
            text = text.splitlines()[-1]
    return json.loads(text, object_pairs_hook=unique_keys)
