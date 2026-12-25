from collections import Counter
from heapq import nsmallest
from itertools import islice
from math import log, sqrt
from pathlib import Path
import re
import stat
import unicodedata

from .privacy import safe_text


ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 16 * 1024
SLUG = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def _linked(info):
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _markdown(folder):
    directory = ROOT / folder
    try:
        if _linked(directory.lstat()):
            return
        files = nsmallest(32, (p for p in directory.iterdir() if p.suffix == ".md" and SLUG.fullmatch(p.stem)))
    except (OSError, RuntimeError):
        return
    for path in files:
        try:
            info = path.lstat()
            if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                continue
            with path.open("rb") as stream:
                raw = stream.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                continue
            text = raw.decode("utf-8-sig").replace("\r\n", "\n")
        except (OSError, RuntimeError, UnicodeError):
            continue
        if safe_text(path.stem) and safe_text(text):
            yield path.stem, text


def _skills():
    for name, text in _markdown("skills"):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not 2 <= len(lines) <= 9 or not re.fullmatch(r"# \S.{0,59}", lines[0]):
            continue
        steps = []
        for i, line in enumerate(lines[1:], 1):
            match = re.fullmatch(rf"{i}\. (\S.{{0,159}})", line)
            if not match:
                break
            steps.append(match[1])
        else:
            yield {"技能": name, "说明": lines[0][2:], "步骤": steps, "来源": f"skills/{name}.md"}


def load_skills() -> dict[str, str]:
    return {skill["技能"]: skill["说明"] for skill in _skills()}


def get_skill(name: str) -> dict:
    if isinstance(name, str) and SLUG.fullmatch(name):
        for skill in _skills():
            if skill["技能"] == name:
                return skill
    return {"错误": "未找到可用技能，请核对技能目录。"}


def _sections():
    for name, text in _markdown("knowledge"):
        parts = re.split(r"^## (.+)$", text, flags=re.MULTILINE)
        heading = parts[0].partition("\n")[0][:64] if text.startswith("# ") else name
        for title, block in zip(parts[1::2], parts[2::2]):
            title = title.strip()
            body = " ".join(block.split())
            if 1 <= len(title) <= 64 and 1 <= len(body) <= 480:
                yield f"knowledge/{name}.md#{title}", body, f"{heading} {title} {title} {body}"


def _terms(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    for word in re.findall(r"[a-z][a-z0-9]*|[\u3400-\u9fff]+", text):
        if word.isascii():
            yield "yolo" if re.fullmatch(r"yolov?\d+[nslmx]?", word) else word
        else:
            for i in range(len(word) - 1):
                yield word[i:i + 2]


def _vector(text, idf):
    weights = {t: (1 + log(n)) * idf[t] for t, n in Counter(_terms(text)).items() if t in idf}
    length = sqrt(sum(w * w for w in weights.values()))
    return {term: weight / length for term, weight in weights.items()}


def _rank(query, vectors):
    try:
        import faiss
        import numpy as np
    except (ImportError, OSError):
        scores = [(sum(v.get(t, 0) * w for t, w in query.items()), i)
                  for i, v in enumerate(vectors)]
        return "TF-IDF · Python", scores

    index = faiss.IndexFlatIP(len(query))
    index.add(np.array([[v.get(t, 0) for t in query] for v in vectors], dtype="float32"))
    scores, ids = index.search(np.array([list(query.values())], dtype="float32"), len(vectors))
    return "TF-IDF · FAISS", list(zip(scores[0].tolist(), ids[0].tolist()))


def search(query: str) -> dict:
    if not isinstance(query, str) or not query.strip() or len(query) > 512 or not safe_text(query):
        return {"错误": "请输入 1 至 512 字的非敏感检索词。", "结果": []}
    sections = list(islice(_sections(), 128))
    frequency = Counter(t for _, _, text in sections for t in set(_terms(text)))
    idf = {t: 1 + log((1 + len(sections)) / (1 + count)) for t, count in frequency.items()}
    question = _vector(query, idf)
    if not question:
        return {"结果": [], "检索方式": "TF-IDF · 无匹配词"}

    method, scores = _rank(question, [_vector(text, idf) for _, _, text in sections])
    ranking = sorted(((round(s, 5), i) for s, i in scores), key=lambda item: (-item[0], item[1]))
    minimum = max(0.03, ranking[0][0] / 4)
    hits = [{"来源": sections[i][0], "内容": sections[i][1], "分数": score}
            for score, i in ranking[:3] if score >= minimum]
    return {"结果": hits, "检索方式": method}
