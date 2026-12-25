from pathlib import Path
import re
import sqlite3
import unicodedata

from .knowledge import _terms
from .privacy import safe_text
from .transport import ChatError


DEFAULT_DB = Path(__file__).resolve().parents[1] / ".robopilot" / "memory.sqlite3"
FACT_KINDS = ("设备", "故障", "方案", "项目")
TOPICS = {
    "gpu": r"显卡|独显|显存|\bgpu\b|\bvram\b|rtx\s*\d+|cuda|显存不足|\boom\b",
    "imu": r"惯导|加速度计|陀螺仪|惯性测量|imu",
    "link": r"串口|uart|usb|端口掉线",
    "locomotion": r"失衡|摔倒|跌倒|站不稳|失去平衡",
    "rl": r"强化学习|ppo|奖励|reward",
    "sim2real": r"sim\s*(?:2|to)\s*real|仿真到实|仿真转实|虚实迁移",
    "yolo": r"yolo|目标检测",
}


def _keywords(text):
    value = unicodedata.normalize("NFKC", text).casefold()
    terms = set(_terms(value)) - {"我的", "之前", "一下", "什么", "怎么", "处理", "是否", "检查", "如何"}
    terms.update(re.findall(r"\d{2,}", value))
    terms.update("@" + tag for tag, pattern in TOPICS.items() if re.search(pattern, value))
    return terms


class Memory:

    def __init__(self, scope, path=DEFAULT_DB):
        self.scope = scope
        if path != ":memory:":
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=3, check_same_thread=False)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS notes(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(scope, body)
            );
            CREATE TABLE IF NOT EXISTS chats(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL, title TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS turns(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat INTEGER NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS by_chat ON turns(chat,id);
            CREATE TABLE IF NOT EXISTS facts(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                changed TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(scope,kind,subject)
            );
        """)

    def set_fact(self, kind, subject, body):
        subject = " ".join(unicodedata.normalize("NFKC", subject).casefold().split())
        body = body.strip()
        if (kind not in FACT_KINDS or not 1 <= len(subject) <= 40 or not 1 <= len(body) <= 240
                or not subject.isprintable() or not body.isprintable() or not safe_text(subject + " " + body)):
            raise ChatError("用 /remember 设备 训练机 = 配置。名称限 40 字，内容限 240 字，请勿保存密钥。")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute("SELECT id,body,revision FROM facts WHERE scope=? AND kind=? AND subject=?",
                                       (self.scope, kind, subject)).fetchone()
            if existing:
                ident, old, revision = existing
                if old == body:
                    return ident, revision, "已存在"
                self.db.execute("UPDATE facts SET body=?,revision=revision+1,changed=CURRENT_TIMESTAMP "
                                "WHERE id=? AND scope=?", (body, ident, self.scope))
                return ident, revision + 1, "已更新"
            if self.db.execute("SELECT COUNT(*) FROM facts WHERE scope=?", (self.scope,)).fetchone()[0] >= 200:
                raise ChatError("已保存 200 条分类记忆，请先用 /forget 删除旧记录。")
            cursor = self.db.execute("INSERT INTO facts(scope,kind,subject,body) VALUES(?,?,?,?)",
                                     (self.scope, kind, subject, body))
            return cursor.lastrowid, 1, "已保存"

    def facts(self, query="", limit=200):
        terms = _keywords(query)
        matches = []
        for ident, kind, topic, body, version, changed in self.db.execute(
                "SELECT id,kind,subject,body,revision,changed FROM facts WHERE scope=? ORDER BY changed DESC,id DESC",
                (self.scope,)):
            if query:
                score = 3 * len(terms & _keywords(topic)) + len(terms & _keywords(body))
                if kind in query:
                    score += 1
                if not score:
                    continue
            else:
                score = 0
            matches.append((score, f"F{ident}", f"{kind} · {topic} · {body}（第 {version} 版，{changed} UTC）"))
        matches.sort(key=lambda entry: entry[0], reverse=True)
        return [(ident, text) for _, ident, text in matches[:limit]]

    def forget_fact(self, ident):
        with self.db:
            return self.db.execute("DELETE FROM facts WHERE id=? AND scope=?", (ident, self.scope)).rowcount

    def notes(self):
        return self.db.execute("SELECT id, body FROM notes WHERE scope=? ORDER BY id LIMIT 20",
                               (self.scope,)).fetchall()

    def remember(self, body):
        if not 1 <= len(body) <= 200:
            raise ChatError("每条偏好需 1 至 200 字。")
        with self.db:
            if len(self.notes()) >= 20:
                raise ChatError("已达到 20 条上限，请先用 /forget 删除旧偏好。")
            self.db.execute("INSERT OR IGNORE INTO notes(scope,body) VALUES (?,?)", (self.scope, body))

    def forget(self, number):
        with self.db:
            return self.db.execute("DELETE FROM notes WHERE scope=? AND id=?",
                                   (self.scope, number)).rowcount

    def _check_chat(self, number):
        if not self.db.execute("SELECT 1 FROM chats WHERE scope=? AND id=?",
                               (self.scope, number)).fetchone():
            raise ChatError("当前模式未找到这段会话。")

    def save(self, number, question, answer):
        with self.db:
            if number is None:
                number = self.db.execute("INSERT INTO chats(scope,title) VALUES (?,?)",
                                         (self.scope, question[:48])).lastrowid
            else:
                self._check_chat(number)
            self.db.execute("INSERT INTO turns(chat,question,answer) VALUES (?,?,?)",
                            (number, question, answer))
        return number

    def sessions(self):
        return self.db.execute("SELECT id,title FROM chats WHERE scope=? ORDER BY id DESC LIMIT 30",
                               (self.scope,)).fetchall()

    def resume(self, number):
        self._check_chat(number)
        turns = self.db.execute("SELECT question,answer FROM turns WHERE chat=? ORDER BY id DESC LIMIT 6",
                                (number,)).fetchall()
        return [(q, a) for q, a in reversed(turns)]

    def delete(self, number):
        with self.db:
            self._check_chat(number)
            self.db.execute("DELETE FROM turns WHERE chat=?", (number,))
            self.db.execute("DELETE FROM chats WHERE scope=? AND id=?", (self.scope, number))
