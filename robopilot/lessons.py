from functools import lru_cache
from pathlib import Path
import re

from .privacy import safe_text
from .transport import ChatError


@lru_cache(maxsize=1)
def chapters():
    docs = Path(__file__).resolve().parents[1] / "docs"
    parts = []
    try:
        for start in range(1, 21, 5):
            path = docs / f"LEARN_{start:02d}.md"
            if path.resolve() != path or not path.is_file() or path.stat().st_size > 128 * 1024:
                raise ValueError
            text = path.read_text(encoding="utf-8")
            if not safe_text(text):
                raise ValueError
            sections = re.split(r"(?m)^## 第 ([0-9]+) 章　([^\n]+)\n", text)
            if len(sections) != 16:
                raise ValueError
            for number, title, content in zip(sections[1::3], sections[2::3], sections[3::3]):
                if int(number) != len(parts) + 1 or not content.strip():
                    raise ValueError
                parts.append((title, content.strip()))
    except (OSError, ValueError, RuntimeError):
        raise ChatError("本机学习资料不完整或内容异常，请检查 docs 下的 LEARN 文件。") from None
    return tuple(parts)


def read(value, current):
    lessons = chapters()
    if not value:
        lines = ["### RoboPilot 源码课", "输入 /learn 1 从第一章开始，/learn next 和 /learn prev 翻章。\n"]
        for index, (title, _) in enumerate(lessons, 1):
            lines.append(f"- 第 {index} 章　{title}")
        return current, "\n".join(lines)
    if value.lower() in ("next", "prev"):
        number = min(len(lessons), max(1, current + (1 if value.lower() == "next" else -1)))
    elif re.fullmatch(r"[0-9]{1,2}", value) and 1 <= int(value) <= len(lessons):
        number = int(value)
    else:
        return current, "请输入 1 到 20 的章节编号，或输入 /learn 查看目录。"
    title, body = lessons[number - 1]
    body = re.sub(r"\[([^\]]+)\]\((?:\.\./)?([A-Za-z0-9_./-]+)\)", r"\1（\2）", body)
    next_link = "/learn next　下一章" if number < len(lessons) else "已到最后一章"
    return number, f"## 第 {number} 章　{title}\n\n{body}\n\n---\n\n/learn　目录　/learn prev　上一章　{next_link}"
