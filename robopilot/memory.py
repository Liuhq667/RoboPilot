from pathlib import Path
import sqlite3

from .transport import ChatError


DEFAULT_DB = Path(__file__).resolve().parents[1] / ".robopilot" / "memory.sqlite3"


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
        """)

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
