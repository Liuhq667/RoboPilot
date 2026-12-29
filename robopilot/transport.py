from contextlib import ExitStack, contextmanager
import getpass
import http.client
import json
import ssl
import sys
from urllib.parse import urlsplit
from urllib.request import getproxies_environment, proxy_bypass_environment
import warnings

from .privacy import safe_text, training_record


class ChatError(Exception):

    def __init__(self, message, status=None):
        self.status = status
        self.usage = None
        super().__init__(message)


class RequestNotSent(ChatError):
    pass


def _proxy_for(host, port):
    proxies = getproxies_environment()
    value = proxies.get("https") or proxies.get("all")
    if not value or proxy_bypass_environment(f"{host}:{port}", proxies):
        return None
    try:
        proxy = urlsplit(value)
        if (not value.isprintable() or " " in value or proxy.scheme != "http" or not proxy.hostname
                or proxy.username is not None or proxy.port == 0 or proxy.netloc.endswith(":")
                or proxy.path not in ("", "/") or proxy.query or proxy.fragment):
            raise ValueError
        return proxy.hostname, proxy.port or 80
    except ValueError:
        raise RequestNotSent("代理配置无效。HTTPS_PROXY 或 ALL_PROXY 需为不含账号密码的 http://主机:端口。") from None


@contextmanager
def https_connection(host, timeout):
    target = urlsplit("//" + host)
    port = target.port or 443
    proxy = _proxy_for(target.hostname, port)
    address = proxy or (host,)
    with ExitStack() as stack:
        try:
            conn = http.client.HTTPSConnection(*address, timeout=timeout)
            stack.callback(conn.close)
            if proxy:
                conn.set_tunnel(target.hostname, port)
            conn.connect()
        except ssl.SSLCertVerificationError:
            raise RequestNotSent("HTTPS 证书验证失败，请核对系统时间和证书。未发送 API 请求。") from None
        except ssl.SSLError:
            raise RequestNotSent("无法建立 HTTPS 加密连接，请核对网络和 TLS 设置。未发送 API 请求。") from None
        except (OSError, http.client.HTTPException, UnicodeError):
            hint = "无法通过代理连接，请检查代理服务和端口" if proxy else "直连失败，请检查网络和 HTTPS_PROXY 设置"
            raise RequestNotSent(f"{hint}。未发送 API 请求。") from None
        yield conn


def read_api_key(label="DeepSeek"):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ChatError("需要支持隐藏输入的本地交互终端。")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            key = getpass.getpass(f"{label} API Key（输入不可见，粘贴后按回车）> ").strip()
        except (getpass.GetPassWarning, OSError):
            raise ChatError("无法隐藏输入，已停止。请使用本地交互终端。") from None
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ChatError("密钥为空或包含异常字符，未发起请求。")
    return key


ERRORS = {
    400: "服务未接受请求，请核对模型是否支持当前工具、思考参数及消息格式。",
    401: "密钥验证失败，请检查所选服务和密钥。已保存的连接可在管理 API 中删除后重新添加。",
    402: "可用余额不足，请检查对应开放平台的账户余额。",
    403: "访问被拒绝，请核对当前账号、地域和模型授权。",
    404: "未找到接口或模型，请刷新模型目录，核对模型 ID 和服务地址。",
    422: "参数错误，请检查模型名和请求参数。",
    429: "请求过于频繁，请稍后再试。",
    500: "服务端出错，请稍后再试。",
    503: "服务繁忙，请稍后再试。",
}


def contains_secret(text, key):
    return not safe_text(text, json.dumps(key)[1:-1])


def _has_training_rows(request):
    pending = [request]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, (list, tuple)):
            pending.extend(value)
        elif isinstance(value, str) and training_record(value):
            return True
    return False


def serialize_request(request):
    try:
        return json.dumps(request, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise RequestNotSent("请求内容的格式异常，未发送。") from None


ENDPOINTS = {
    "deepseek": ("api.deepseek.com", "/chat/completions"),
    "qwen": ("dashscope.aliyuncs.com", "/compatible-mode/v1/chat/completions"),
    "openai": ("api.openai.com", "/v1/chat/completions"),
    "tencent_plan": ("tokenhub.tencentmaas.com", "/plan/v3/chat/completions"),
    "tencent_cn": ("tokenhub.tencentmaas.com", "/v1/chat/completions"),
    "tencent_sg": ("tokenhub-intl.tencentmaas.com", "/v1/chat/completions"),
    "zhipu": ("open.bigmodel.cn", "/api/paas/v4/chat/completions"),
    "kimi": ("api.moonshot.cn", "/v1/chat/completions"),
    "minimax": ("api.minimax.cn", "/v1/chat/completions"),
}


def post_chat(request, key, *, provider="deepseek"):
    host, path = ENDPOINTS[provider]
    return post_https(request, key, host, path)


def post_json(request, key, host, path):
    payload = serialize_request(request)
    if contains_secret(payload, key) or training_record(payload) or _has_training_rows(request):
        raise RequestNotSent("消息疑似含有密钥或训练记录，已拦截，本轮未发送。")

    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    body = payload.encode("utf-8")
    try:
        deep = (request.get("thinking") == {"type": "enabled"} or request.get("enable_thinking") is True
                or request.get("reasoning", {}).get("effort") == "high")
        with https_connection(host, timeout=180 if deep else 45) as conn:
            conn.request("POST", path, body=body, headers=headers)
            reply = conn.getresponse()
            if reply.status != 200:
                hint = ERRORS.get(reply.status, "请求未成功，请核对网络和官方服务状态。")
                raise ChatError(f"HTTP {reply.status}  {hint}", reply.status)
            raw = reply.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ChatError("服务返回内容过大，已停止处理。")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
            return data
    except TimeoutError:
        raise ChatError("连接或读取超时，未自动重试。可在开放平台核对用量。") from None
    except (OSError, http.client.HTTPException):
        raise ChatError("连接失败，请检查网络及 HTTPS 证书。未自动重试。") from None
    except (ValueError, RecursionError):
        raise ChatError("请求或返回内容的格式异常。") from None


def usage_fields(data):
    raw = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return None

    def counts(obj, fields):
        return {key: obj[key] for key in fields if type(obj.get(key)) is int and 0 <= obj[key] < 10**12}

    usage = counts(raw, ("prompt_tokens", "completion_tokens", "input_tokens", "output_tokens",
                         "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
                         "reasoning_tokens", "cached_tokens"))
    for name in ("prompt_tokens_details", "completion_tokens_details", "input_tokens_details", "output_tokens_details"):
        detail = raw.get(name)
        if not isinstance(detail, dict):
            continue
        fields = counts(detail, ("cached_tokens", "reasoning_tokens", "cache_write_tokens", "safety_tokens"))
        writes = detail.get("cache_write_tokens_details")
        if isinstance(writes, dict):
            fields["cache_write_tokens_details"] = counts(writes, ("ttl_30m_tokens", "ttl_12h_tokens"))
        if fields:
            usage[name] = fields
    return usage or None


def post_https(request, key, host, path):
    data = post_json(request, key, host, path)
    try:
        return _validate_chat(data, request, key)
    except ChatError as error:
        error.usage = usage_fields(data)
        raise


def _validate_chat(data, request, key):
    try:
        if "error" in data:
            raise ChatError("服务端返回错误，本轮未加入对话。")
        choice = data["choices"][0]
        reason = choice.get("finish_reason")
        if reason == "length":
            raise ChatError("回复达到输出或上下文上限。请缩短上下文或调整输出 Token 上限。")
        if reason not in (None, "stop", "tool_calls"):
            raise ChatError("服务未正常完成回复，本轮未加入对话。")
        message = choice["message"]
        if contains_secret(json.dumps(message, ensure_ascii=False), key):
            raise ChatError("回复疑似含有密钥，已停止显示。")
        if message.get("role") != "assistant":
            raise ChatError("服务返回了无效的消息角色，已停止。")
        calls = message.get("tool_calls")
        if calls or reason == "tool_calls":
            if (not request.get("tools") or request.get("tool_choice") == "none"
                    or reason not in (None, "tool_calls")
                    or not isinstance(calls, list) or not calls
                    or not isinstance(message.get("content"), (str, type(None)))):
                raise ChatError("收到意外的工具请求，本轮已停止。")
            return data
        answer = message["content"]
        if not isinstance(answer, str) or not answer.strip():
            raise ChatError("回复为空或含有敏感信息，已停止显示。")
    except (TypeError, KeyError, IndexError, AttributeError):
        raise ChatError("未收到预期格式的对话回复。") from None
    return data
