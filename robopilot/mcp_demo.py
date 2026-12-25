import json
import sys


VERSIONS = ("2025-11-25", "2025-06-18")
HEALTH = {
    "name": "health",
    "description": "只读演示站点，所有数值均为合成样例",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
}


def serve():
    initialized = ready = False
    while True:
        frame = sys.stdin.buffer.readline(32769)
        if not frame or not frame.endswith(b"\n") or len(frame) > 32768:
            return
        try:
            msg = json.loads(frame.decode("utf-8"))
        except (ValueError, RecursionError):
            return
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return
        method = msg.get("method")
        params = msg.get("params", {})
        if "id" not in msg:
            if initialized and method == "notifications/initialized":
                ready = True
            continue
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        if not isinstance(params, dict):
            reply["error"] = {"code": -32602, "message": "Invalid params"}
        elif method == "ping":
            reply["result"] = {}
        elif method == "initialize" and not initialized:
            version = params.get("protocolVersion")
            reply["result"] = {
                "protocolVersion": version if version in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "robopilot-demo", "version": "1.0.0"},
            }
            initialized = True
        elif not ready:
            reply["error"] = {"code": -32002, "message": "Server not initialized"}
        elif method == "tools/list":
            reply["result"] = {"tools": [HEALTH]}
        elif method == "tools/call":
            if params.get("name") != "health" or params.get("arguments", {}) != {}:
                reply["error"] = {"code": -32602, "message": "Invalid tool or arguments"}
            else:
                data = {"状态": "在线", "电量百分比": 76, "模拟": True}
                reply["result"] = {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                    "structuredContent": data,
                    "isError": False,
                }
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve()
