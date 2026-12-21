"""One writer per course. Never store frames, QR contents or auth tokens."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from .attendance import Code, Result, parse
from .reminders import reminder

MAX_ATTEMPTS = 3
WAIT_SECONDS = 8


def database(path):
    db = sqlite3.connect(path, timeout=5)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY, state TEXT NOT NULL, seen REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY, message TEXT NOT NULL,
            tries INTEGER DEFAULT 0, due REAL DEFAULT 0
        );
    """)
    return db


@dataclass
class Waiting:
    count: int
    ready: float
    deadline: float
    expired: set[str]
    reason: str


class Monitor:
    def __init__(
        self,
        db: sqlite3.Connection,
        course: str,
        sign: Callable[[Code], Result] | None,
        push: bool,
    ):
        self.db, self.course, self.sign, self.push = db, course, sign, push
        self.waiting: dict[str, Waiting] = {}
        self.prefix = f"{'execute' if sign else 'preview'}:{course}:"

    def emit(self, message):
        text = f"课程 {self.course} · {message}"
        print(text, flush=True)
        if self.push:
            self.db.execute("INSERT INTO outbox(message) VALUES (?)", (text,))

    def finish(self, key, message):
        self.waiting.pop(key, None)
        with self.db:
            self.db.execute("UPDATE events SET state='done' WHERE id=?", (key,))
            self.emit(message)

    def recover(self):
        # The process may have exited between a successful submission and its receipt.
        rows = self.db.execute(
            "SELECT id FROM events WHERE state='active' AND id LIKE ?",
            (self.prefix + "%",),
        ).fetchall()
        for (key,) in rows:
            self.finish(key, "上次签到流程中断，请核对记录")

    def tick(self, now, stopping=False):
        for key, wait in list(self.waiting.items()):
            if stopping or now >= wait.deadline:
                self.finish(
                    key,
                    f"{wait.reason}，未能继续尝试（已尝试 {wait.count} 次），请手动处理",
                )

    def scan(self, texts, now):
        self.tick(now)
        for text in dict.fromkeys(texts):
            code = parse(text, self.course)
            if not code or not self.sign:
                with self.db:
                    summary = reminder(self.db, self.prefix, text, now)
                    if summary:
                        label = (
                            "识别到本课签到码，预览模式未提交"
                            if code
                            else "发现其他二维码，请查看直播"
                        )
                        self.emit(f"{label} · {summary}")
                continue
            key = self.prefix + "call:" + code.history
            wait = self.waiting.get(key)
            if wait:
                if now < wait.ready or code.token in wait.expired:
                    continue
            else:
                with self.db:
                    created = self.db.execute(
                        "INSERT OR IGNORE INTO events VALUES (?, 'active', ?)",
                        (key, now),
                    )
                    if not created.rowcount:
                        continue
            count = (wait.count if wait else 0) + 1
            result = self.sign(code)
            if result in (Result.RETRY, Result.EXPIRED):
                if count == MAX_ATTEMPTS:
                    self.finish(
                        key, f"签到失败（{count} 次）· {result.value}，请手动处理"
                    )
                else:
                    expired = result is Result.EXPIRED
                    used = wait.expired if wait else set()
                    if expired:
                        used.add(code.token)
                    self.waiting[key] = Waiting(
                        count,
                        now + (0 if expired else 0.5 * count),
                        now + WAIT_SECONDS,
                        used,
                        result.value,
                    )
            else:
                self.finish(key, f"{result.value}（第 {count} 次）")
