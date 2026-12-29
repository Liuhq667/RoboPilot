from collections import Counter
from hashlib import sha256
from heapq import nlargest, nsmallest
from itertools import islice
from math import log, sqrt
import os
from pathlib import Path
import re
import unicodedata

from .privacy import local_folder, read_bytes_at, safe_text, training_record


ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 16 * 1024
SLUG = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_INDEX = {}


def _markdown(folder, only=None):
    docs = []
    try:
        with local_folder(ROOT / folder) as handle:
            with os.scandir(handle) as entries:
                files = (f.name for f in entries if f.name.endswith(".md") and SLUG.fullmatch(f.name[:-3]))
                names = nsmallest(32, files)
            for filename in names:
                name = filename[:-3]
                if only is not None and name != only:
                    continue
                try:
                    raw = read_bytes_at(handle, filename, MAX_BYTES)
                    docs.append((name, raw.removeprefix(b"\xef\xbb\xbf")))
                except (OSError, ValueError):
                    continue
    except (OSError, ValueError, RuntimeError):
        return []
    return docs


def _safe_decode(name, raw):
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeError:
        return ""
    return text if safe_text(name) and safe_text(text) and not training_record(text) else ""


def _cached(docs, build):
    signature = tuple(sha256(name.encode() + b"\0" + raw).digest() for name, raw in docs)
    saved = _INDEX.get(build)
    if not saved or saved[0] != signature:
        saved = signature, build(docs)
        _INDEX[build] = saved
    return saved[1]


def _skill(name, raw):
    lines = [line.strip() for line in _safe_decode(name, raw).splitlines() if line.strip()]
    if not 2 <= len(lines) <= 9 or not re.fullmatch(r"# \S.{0,59}", lines[0]):
        return
    steps = []
    for i, line in enumerate(lines[1:], 1):
        if not re.fullmatch(rf"{i}\. \S.{{0,159}}", line):
            return
        steps.append(line[3:])
    return {"技能": name, "说明": lines[0][2:], "步骤": steps, "来源": f"skills/{name}.md"}


def _catalog(docs):
    titles = []
    for i, (name, raw) in enumerate(docs):
        if skill := _skill(name, raw):
            title = skill["说明"].encode()
            start = raw.index(title)
            titles.append((i, start, start + len(title)))
    return titles


def load_skills() -> dict[str, str]:
    docs = _markdown("skills")
    return {docs[i][0]: docs[i][1][start:stop].decode() for i, start, stop in _cached(docs, _catalog)}


def get_skill(name: str) -> dict:
    if isinstance(name, str) and SLUG.fullmatch(name):
        for doc in _markdown("skills", name):
            if skill := _skill(*doc):
                return skill
    return {"错误": "未找到可用技能，请核对技能目录。"}


def _passage(docs, span):
    index, start, stop = span
    name, raw = docs[index]
    title, _, body = raw[start:stop].decode("utf8").partition("\n")
    return name, title.strip(), " ".join(body.split())


def _sections(docs):
    for index, (name, raw) in enumerate(docs):
        text = _safe_decode(name, raw)
        if not text:
            continue
        heading = text.partition("\n")[0][:64] if text.startswith("# ") else name
        markers = [m.start() for m in re.finditer(rb"^## [^\r\n]", raw, re.M)]
        for start, stop in zip(markers, markers[1:] + [len(raw)]):
            span = index, start + 3, stop
            _, title, body = _passage(docs, span)
            if 1 <= len(title) <= 64 and 1 <= len(body) <= 480:
                yield span, f"{heading} {title} {title} {body}"


def _terms(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    for word in re.findall(r"[a-z][a-z0-9]*|[\u3400-\u9fff]+", text):
        if word.isascii():
            yield "yolo" if re.fullmatch(r"yolov?\d+[nslmx]?", word) else word
        else:
            for i in range(len(word) - 1):
                yield word[i:i + 2]


def _vector(counts, idf):
    weights = {t: (1 + log(n)) * idf[t] for t, n in counts.items() if t in idf}
    length = sqrt(sum(w * w for w in weights.values()))
    return {term: weight / length for term, weight in weights.items()}


def _token(term):
    return sha256(term.encode()).digest()


def _index(docs):
    spans, counts = [], []
    for span, text in islice(_sections(docs), 128):
        spans.append(span)
        counts.append(Counter(_terms(text)))
    frequency = Counter(term for words in counts for term in words)
    idf = {t: 1 + log((1 + len(spans)) / (1 + n)) for t, n in frequency.items()}
    postings = {t: [] for t in idf}
    for i, words in enumerate(counts):
        for term, weight in _vector(words, idf).items():
            postings[term].append((i, weight))
    keys = {t: _token(t) for t in idf}
    return spans, {keys[t]: idf[t] for t in idf}, {keys[t]: postings[t] for t in idf}


def _rank(query, postings, size):
    try:
        import faiss
        import numpy as np
    except (ImportError, OSError):
        scores = [0.0] * size
        for term, weight in query.items():
            for i, value in postings[term]:
                scores[i] += value * weight
        rounded = ((round(score, 5), i) for i, score in enumerate(scores))
        return "TF-IDF · Python", nlargest(3, rounded, key=lambda pair: pair[0])

    matrix = np.zeros((size, len(query)), dtype="float32")
    for j, term in enumerate(query):
        for i, value in postings[term]:
            matrix[i, j] = value
    index = faiss.IndexFlatIP(len(query))
    index.add(matrix)
    scores, ids = index.search(np.array([list(query.values())], dtype="float32"), size)
    rounded = np.round(scores[0].astype("float64"), 5)
    top = np.lexsort((ids[0], -rounded))[:3]
    return "TF-IDF · FAISS", [(float(rounded[i]), int(ids[0, i])) for i in top]


def search(query: str) -> dict:
    if (not isinstance(query, str) or len(query) > 512 or not query.strip()
            or not safe_text(query) or training_record(query)):
        return {"错误": "请输入 1 至 512 字的非敏感检索词。", "结果": []}
    docs = _markdown("knowledge")
    spans, idf, postings = _cached(docs, _index)
    question = _vector(Counter(_token(t) for t in _terms(query)), idf)
    if not question:
        return {"结果": [], "检索方式": "TF-IDF · 无匹配词"}

    method, scores = _rank(question, postings, len(spans))
    hits = []
    minimum = max(0.03, scores[0][0] / 4)
    for score, i in scores:
        if score < minimum:
            break
        name, title, body = _passage(docs, spans[i])
        hits.append({"来源": f"knowledge/{name}.md#{title}", "内容": body, "分数": score})
    return {"结果": hits, "检索方式": method}
