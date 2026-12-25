from functools import partial
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread

from . import __version__
from .privacy import safe_text
from .transport import ChatError


VERSIONS = ("2025-11-25", "2025-06-18")
LIMIT = 32768
TIMEOUT = 5.0
NAME = re.compile(r"[a-z][a-z0-9_]{0,23}")


def _require(condition):
    if not condition:
        raise ValueError


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _parse(raw):
    data = json.loads(raw, object_pairs_hook=_unique)
    _require(isinstance(data, dict))
    return data


def _local_file(path, suffix):
    path = Path(path)
    _require(path.suffix.lower() == suffix and not str(path).startswith(("\\\\", "//")))
    _require(not path.is_symlink() and path.is_file())
    resolved = path.resolve(strict=True)
    _require(not str(resolved).startswith(("\\\\", "//")))
    return resolved


def _read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    _require(0 < len(data) <= limit)
    return data


def _checked_fields(fields):
    _require(isinstance(fields, dict) and 1 <= len(fields) <= 16)
    for name, kind in fields.items():
        _require(re.fullmatch(r"[\w%.-]{1,32}", name) and name not in ("来源", "错误"))
        if isinstance(kind, list):
            _require(1 <= len(kind) <= 16 and all(isinstance(x, str) and
                     re.fullmatch(r"[\w .-]{1,32}", x) for x in kind))
        else:
            _require(kind in ("boolean", "number"))
    return fields


def load_mcp_tools(path, safe=None):
    from .tools import Tool
    if path is None:
        return {}
    try:
        config = _local_file(path, ".json")
        data = _parse(_read(config, LIMIT).decode("utf-8-sig"))
        raw = json.dumps(data, ensure_ascii=False)
        _require(safe_text(raw) and (safe is None or safe(raw)))
        servers = data["servers"]
        _require(set(data) == {"servers"} and isinstance(servers, dict) and 1 <= len(servers) <= 8)
        tools = {}
        for server, settings in servers.items():
            _require(NAME.fullmatch(server) and set(settings) == {"script", "tools"})
            script = _local_file(config.parent / settings["script"], ".py")
            digest = sha256(_read(script, 1048576)).digest()
            allowed = settings["tools"]
            _require(isinstance(allowed, dict) and allowed)
            for name, rule in allowed.items():
                alias = f"mcp_{server}_{name}"
                _require(NAME.fullmatch(name) and alias not in tools and len(tools) < 16)
                _require(set(rule) == {"description", "fields"})
                description = rule["description"]
                _require(isinstance(description, str) and description.strip() and
                         description.isprintable() and len(description) <= 120)
                fields = _checked_fields(rule["fields"])
                callback = partial(_invoke, script, digest, name, fields, alias, safe)
                tools[alias] = Tool(callback, "MCP · " + description, {})
        return tools
    except (OSError, TypeError, ValueError, AttributeError, KeyError, RecursionError, RuntimeError):
        raise ChatError("MCP 配置无效，请核对本地 JSON、可信 Python 脚本和只读工具清单。") from None


def _write(stream, **message):
    data = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False, allow_nan=False)
    stream.write(data.encode("utf-8") + b"\n")
    stream.flush()


def _request(writer, reader, number, method, params):
    _write(writer, id=number, method=method, params=params)
    for _ in range(9):
        line = reader.readline(LIMIT + 1)
        _require(line.endswith(b"\n") and len(line) <= LIMIT)
        reply = _parse(line.decode("utf-8"))
        _require(reply.get("jsonrpc") == "2.0" and "error" not in reply)
        if "method" in reply:
            if "id" in reply:
                _require(reply["method"] == "ping" and type(reply["id"]) in (int, str)
                         and len(str(reply["id"])) <= 64)
                _write(writer, id=reply["id"], result={})
            continue
        _require(type(reply["id"]) is int and reply["id"] == number)
        _require(isinstance(reply["result"], dict))
        return reply["result"]
    raise ValueError


def _filter(result, fields):
    _require(result.get("isError", False) is False)
    data = result.get("structuredContent")
    if data is None:
        content = result["content"]
        _require(isinstance(content, list) and len(content) == 1 and content[0]["type"] == "text")
        data = _parse(content[0]["text"])
    _require(isinstance(data, dict))
    filtered = {}
    for name, kind in fields.items():
        value = data[name]
        if kind == "number":
            _require(type(value) in (int, float) and math.isfinite(value))
        elif kind == "boolean":
            _require(type(value) is bool)
        else:
            _require(value in kind)
        filtered[name] = value
    return filtered


def _exchange(writer, reader, name, fields):
    info = _request(writer, reader, 1, "initialize", {
        "protocolVersion": VERSIONS[0], "capabilities": {},
        "clientInfo": {"name": "RoboPilot", "version": __version__},
    })
    _require(info["protocolVersion"] in VERSIONS and isinstance(info["capabilities"]["tools"], dict))
    _write(writer, method="notifications/initialized")
    query = {}
    for number in range(2, 6):
        listing = _request(writer, reader, number, "tools/list", query)
        _require(isinstance(listing["tools"], list))
        matches = [item for item in listing["tools"] if item["name"] == name]
        if matches:
            _require(len(matches) == 1)
            schema = matches[0]["inputSchema"]
            hints = matches[0]["annotations"]
            _require(hints["readOnlyHint"] is True and hints.get("destructiveHint", False) is False)
            _require(schema["type"] == "object" and schema.get("properties", {}) == {}
                     and schema.get("required", []) == [])
            result = _request(writer, reader, number + 1, "tools/call", {"name": name, "arguments": {}})
            return _filter(result, fields)
        cursor = listing.get("nextCursor")
        _require(isinstance(cursor, str) and 0 < len(cursor) <= 256)
        query = {"cursor": cursor}
    raise ValueError


def _invoke(script, digest, name, fields, alias, safe):
    response = {"来源": "本地 MCP · " + alias}
    try:
        _require(_local_file(script, ".py") == script)
        _require(sha256(_read(script, 1048576)).digest() == digest)
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", "-X", "utf8", str(script)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            shell=False, env=env, cwd=script.parent,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = []

        def communicate():
            try:
                with process.stdin, process.stdout:
                    result.append(_exchange(process.stdin, process.stdout, name, fields))
            except Exception:
                return

        worker = Thread(target=communicate, daemon=True)
        try:
            worker.start()
            worker.join(TIMEOUT)
            if worker.is_alive():
                return {**response, "错误": "MCP 服务超时，数据未知。"}
            _require(result)
            output = {**response, **result[0]}
            raw = json.dumps(output, ensure_ascii=False, allow_nan=False)
            _require(safe_text(raw) and (safe is None or safe(raw)))
            return output
        finally:
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
            if worker.is_alive():
                worker.join(0.2)
    except Exception:
        return {**response, "错误": "MCP 工具不可用或返回值未通过校验，数据未知。"}
