from .transport import ChatError


def key_provider(key):
    if isinstance(key, str) and key.strip().startswith(("sk-proj-", "sk-svcacct-")):
        return "openai"
    if isinstance(key, str) and key.strip().startswith("sk-tp-"):
        return "tencent_plan"
    return None


def validate_key(key, provider=None):
    if not (isinstance(key, str) and 8 <= len(key) <= 512
            and key.isascii() and key.isprintable() and " " not in key):
        raise ChatError("密钥格式异常，未发起请求。")
    detected = key_provider(key)
    if provider not in (None, "custom") and detected and detected != provider:
        raise ChatError("密钥类型和所选服务不符，请核对服务商。")
    return key
