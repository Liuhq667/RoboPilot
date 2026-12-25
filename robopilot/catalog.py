from contextlib import closing
import http.client
import json
import re
from urllib.parse import urlencode, urlsplit

from .transport import ChatError, ENDPOINTS
from .privacy import safe_text
from .providers import Client, uses_responses, validate_base_url, validate_model


MAX_BYTES = 2_000_000
MAX_PAGES = 5
MAX_ROWS = 10_000
TIMEOUT = 6
_SPECIALIZED = re.compile(
    r"(?:^|[-./_])(?:embeddings?|embed|rerank(?:er)?|whisper|tts|asr|transcribe|moderation"
    r"|sora|dall-e|gpt-image|(?:image|video)-(?:gen|generation|\d+)|realtime|speech|music"
    r"|transcription)(?:$|[-./_])", re.IGNORECASE,
)


def _endpoint(client):
    if client.provider == "custom":
        base = validate_base_url(client.base_url)
        if not safe_text(base, client.key):
            raise ChatError("服务地址疑似含有密钥，未查询模型。")
        url = urlsplit(base)
        return url.netloc, url.path + "/models"
    if client.provider not in ENDPOINTS:
        raise ChatError("无法识别模型服务商。")
    host, chat_path = ENDPOINTS[client.provider]
    return host, chat_path.removesuffix("/chat/completions") + "/models"


def _page(host, path, key):
    try:
        with closing(http.client.HTTPSConnection(host, timeout=TIMEOUT)) as conn:
            conn.request("GET", path, headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise ChatError(f"模型列表请求未成功，HTTP {response.status}。", response.status)
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ChatError("模型目录响应过大，已停止。")
        page = json.loads(raw)
        if not isinstance(page, dict) or page.get("error") or page.get("success") is False:
            raise ValueError
        return page
    except TimeoutError:
        raise ChatError("模型目录查询超时。") from None
    except (OSError, http.client.HTTPException):
        raise ChatError("无法连接模型目录，请核对网络及证书。") from None
    except (ValueError, RecursionError):
        raise ChatError("服务返回的模型目录格式异常。") from None


def _model_id(value, key):
    if isinstance(value, str) and len(value) <= 160 and safe_text(value, key):
        try:
            return validate_model(value)
        except ChatError:
            pass
    return None


def _candidate(row, name, native, provider=None):
    api = row.get("api_capabilities")
    protocol = "responses" if uses_responses(provider, name) else "chat_completions"
    endpoint = api.get(protocol) if isinstance(api, dict) else None
    if endpoint is False:
        return False
    for meta in (row, endpoint, row.get("capabilities"), row.get("architecture"), row.get("inference_metadata")):
        if not isinstance(meta, dict):
            continue
        if any(meta.get(flag) is False for flag in (
            "supports_tools", "supports_tool_calling", "supports_function_calling",
            "supports_tool_calls", "tools", "tool_calls", "tool_calling", "function_calling",
        )):
            return False
        for field in ("input_modalities", "output_modalities", "request_modality", "response_modality"):
            modes = meta.get(field)
            if isinstance(modes, list) and modes and not any(
                    isinstance(mode, str) and mode.lower() == "text" for mode in modes):
                return False
    params = row.get("supported_parameters")
    if isinstance(params, list) and "tools" not in params:
        return False
    features = row.get("features")
    if native and isinstance(features, list) and "function-calling" not in features:
        return False
    return not _SPECIALIZED.search(name)


def _collect(client, ids):
    host, base = _endpoint(client)
    path = base
    cursors = set()
    seen = 0
    for number in range(1, MAX_PAGES + 1):
        try:
            page = _page(host, path, client.key)
        except ChatError as error:
            if client.provider != "qwen" or number != 1 or error.status not in (404, 405):
                raise
            base = "/api/v1/models?features=function-calling"
            page = _page(host, base + "&page_no=1&page_size=100", client.key)

        native = client.provider == "qwen" and isinstance(page.get("output"), dict)
        source = page["output"] if native else page
        rows = source.get("models" if native else "data")
        if not isinstance(rows, list) or seen + len(rows) > MAX_ROWS:
            raise ChatError("模型目录缺少列表或超过条数上限。")
        seen += len(rows)
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = _model_id(row.get("model" if native else "id"), client.key)
            if name and _candidate(row, name, native, client.provider):
                ids[name] = None

        if native:
            total = source.get("total", len(rows))
            size = source.get("page_size", len(rows))
            if type(total) is not int or not 0 <= total <= MAX_ROWS:
                raise ChatError("百炼模型目录总数异常。")
            if seen >= total:
                break
            if (not rows or source.get("page_no") != number
                    or type(size) is not int or not 1 <= size <= MAX_ROWS):
                raise ChatError("百炼模型目录分页信息异常。")
            separator = "&" if "?" in base else "?"
            path = base + separator + urlencode({"page_no": number + 1, "page_size": size})
        elif client.provider == "openai" and page.get("has_more") is True:
            cursor = _model_id(page.get("last_id"), client.key)
            if not cursor or cursor in cursors or not rows:
                raise ChatError("模型目录分页标识异常。")
            cursors.add(cursor)
            path = base + "?" + urlencode({"after": cursor})
        else:
            break
    else:
        raise ChatError("模型目录超过分页上限，已停止。")


def discover(client: Client) -> list[str]:
    ids = {}
    client.catalog_partial = False
    try:
        _collect(client, ids)
    except ChatError as error:
        if not ids or error.status in (401, 403):
            raise
        client.catalog_partial = True
    if not ids:
        raise ChatError("目录中未找到可选的对话模型。")
    return list(ids)
