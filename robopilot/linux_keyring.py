import os
from pathlib import Path
import re
import stat
import subprocess
import sys


def credential(target, action="read", key=None):
    from .transport import ChatError

    if not re.fullmatch(r"connections/[a-z0-9_-]{1,80}/[a-f0-9]{32}", target):
        raise ChatError("本机连接标识无效，未访问密钥环。")
    if action not in ("read", "set", "delete") or (action == "set") != bool(key):
        raise ChatError("无效的密钥环操作。")
    allowed = ("HOME", "USER", "LANG", "XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
               "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    try:
        result = subprocess.run(
            ["/usr/bin/python3", "-I", "-B", str(Path(__file__).resolve())],
            input=f"{action}\n{target}\n{key or ''}".encode("ascii"),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=False)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise ChatError("无法连接系统密钥环，请检查 Ubuntu 桌面会话及 Python GI 支持。") from None
    if result.returncode == 2:
        raise ChatError("缺少系统密钥环支持，请检查 python3-gi 和 gir1.2-secret-1。")
    if result.returncode != 0:
        raise ChatError("系统密钥环不可用，请解锁默认密钥环并重试。")
    if action == "read" and result.stdout:
        from .credentials import validate_key
        try:
            return validate_key(result.stdout.decode("ascii"))
        except (UnicodeError, ChatError):
            raise ChatError("系统密钥环中的凭据格式无效，请在管理 API 中重新添加。") from None
    return None


def _serve():
    if not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        return 1
    try:
        import gi
        gi.require_version("Secret", "1")
        from gi.repository import Secret
    except (ImportError, ValueError):
        return 2
    action, target, password = sys.stdin.buffer.read(1024).decode("ascii").split("\n", 2)
    if not re.fullmatch(r"connections/[a-z0-9_-]{1,80}/[a-f0-9]{32}", target):
        return 1
    service = Secret.Service.get_sync(Secret.ServiceFlags.NONE, None)
    collection = Secret.Collection.for_alias_sync(service, Secret.COLLECTION_DEFAULT, Secret.CollectionFlags.NONE, None)
    if not collection or collection.get_locked() or collection.get_object_path().endswith("/session"):
        return 3
    schema = Secret.Schema.new("org.robopilot.Connection", Secret.SchemaFlags.NONE,
                               {"target": Secret.SchemaAttributeType.STRING})
    attrs = {"target": target}
    if action == "set" and re.fullmatch(r"[!-~]{8,512}", password):
        label = "RoboPilot · " + target.split("/")[1].split("-")[0] + " · " + target[-8:]
        if Secret.password_store_sync(schema, attrs, Secret.COLLECTION_DEFAULT, label, password, None):
            return 0
    elif action == "read":
        value = Secret.password_lookup_sync(schema, attrs, None)
        if value is not None:
            sys.stdout.buffer.write(value.encode("ascii"))
        return 0
    elif action == "delete":
        Secret.password_clear_sync(schema, attrs, None)
        if Secret.password_lookup_sync(schema, attrs, None) is None:
            return 0
    return 1


if __name__ == "__main__":
    try:
        sys.exit(_serve())
    except Exception:
        sys.exit(1)
