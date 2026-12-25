import re


_SENSITIVE = re.compile(
    r"(?<![A-Za-z0-9_])sk-[\w-]{8,}|bearer\s+\S{6,}|-----BEGIN [^\n]*PRIVATE KEY-----"
    r"|(?:api[_-]?key|token|password|secret|密码|密钥)[\"']?\s*[:=：]\s*[\"']?\S{4,}",
    re.IGNORECASE,
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def safe_text(text: str, key: str = "") -> bool:
    return (isinstance(text, str) and not (key and key in text)
            and not _CONTROLS.search(text) and not _SENSITIVE.search(text))
