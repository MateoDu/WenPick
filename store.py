"""本地 SQLite 存储：公众号与文章，支持断点/增量。"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    biz TEXT PRIMARY KEY,
    nickname TEXT,
    updated_at TEXT,
    complete INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS articles (
    biz TEXT NOT NULL,
    mid TEXT NOT NULL,
    idx TEXT NOT NULL,
    title TEXT,
    url TEXT,
    author TEXT,
    digest TEXT,
    publish_ts INTEGER,
    publish_time TEXT,
    first_seen TEXT,
    PRIMARY KEY (biz, mid, idx)
);
CREATE INDEX IF NOT EXISTS idx_articles_time ON articles(biz, publish_ts DESC);
"""


class Store:
    def __init__(self, db_path: str):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.path = db_path
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.executescript(SCHEMA)
        # 兼容旧库：补充 complete 列
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(accounts)")]
        if "complete" not in cols:
            self.conn.execute("ALTER TABLE accounts ADD COLUMN complete INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    # ---------- 公众号 ----------
    def set_account(self, biz: str, nickname: str) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO accounts(biz, nickname, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(biz) DO UPDATE SET nickname=excluded.nickname, updated_at=excluded.updated_at",
                (biz, nickname, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            self.conn.commit()

    def get_account(self, biz: str) -> str | None:
        with self.lock:
            row = self.conn.execute("SELECT nickname FROM accounts WHERE biz=?", (biz,)).fetchone()
        return row[0] if row else None

    def set_complete(self, biz: str, complete: bool) -> None:
        """标记该公众号是否已完整抓取到历史末尾。"""
        with self.lock:
            self.conn.execute(
                "INSERT INTO accounts(biz, complete, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(biz) DO UPDATE SET complete=excluded.complete, updated_at=excluded.updated_at",
                (biz, 1 if complete else 0, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            self.conn.commit()

    def is_complete(self, biz: str) -> bool:
        with self.lock:
            row = self.conn.execute("SELECT complete FROM accounts WHERE biz=?", (biz,)).fetchone()
        return bool(row[0]) if row else False

    # ---------- 文章 ----------
    def upsert_articles(self, biz: str, rows: list[dict]) -> int:
        """写入文章，返回新增条数。"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        inserted = 0
        with self.lock:
            for r in rows:
                mid = r.get("mid") or r.get("url", "")
                idx = r.get("idx") or "1"
                exists = self.conn.execute(
                    "SELECT 1 FROM articles WHERE biz=? AND mid=? AND idx=?", (biz, mid, idx)
                ).fetchone()
                ptime = datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d %H:%M:%S") if r.get("ts") else ""
                self.conn.execute(
                    "INSERT INTO articles(biz, mid, idx, title, url, author, digest, publish_ts, publish_time, first_seen) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(biz, mid, idx) DO UPDATE SET "
                    "title=excluded.title, url=excluded.url, author=excluded.author, "
                    "digest=excluded.digest, publish_ts=excluded.publish_ts, publish_time=excluded.publish_time",
                    (biz, mid, idx, r.get("title", ""), r.get("url", ""), r.get("author", ""),
                     r.get("digest", ""), r.get("ts", 0), ptime, now),
                )
                if not exists:
                    inserted += 1
            self.conn.commit()
        return inserted

    def count(self, biz: str) -> int:
        with self.lock:
            row = self.conn.execute("SELECT COUNT(*) FROM articles WHERE biz=?", (biz,)).fetchone()
        return row[0] if row else 0

    def known_mids(self, biz: str) -> set[tuple[str, str]]:
        with self.lock:
            rows = self.conn.execute("SELECT mid, idx FROM articles WHERE biz=?", (biz,)).fetchall()
        return {(r[0], r[1]) for r in rows}

    def get_url(self, biz: str, mid: str, idx: str) -> str | None:
        """查询已入库文章的完整链接（通常带 chksm，可用于单篇下载）。"""
        with self.lock:
            row = self.conn.execute(
                "SELECT url FROM articles WHERE biz=? AND mid=? AND idx=?", (biz, mid, idx)
            ).fetchone()
        return row[0] if row else None

    def recent_duplicate_streak(self, biz: str, rows: list[dict], known: set[tuple[str, str]]) -> int:
        """从 offset 页开始，连续已存在的条数（用于增量提前停止）。"""
        streak = 0
        for r in rows:
            if (r.get("mid"), r.get("idx")) in known:
                streak += 1
            else:
                break
        return streak

    def list_rows(self, biz: str) -> list[dict]:
        """返回用于界面展示的完整行（含 mid/idx/时间戳）。"""
        with self.lock:
            cur = self.conn.execute(
                "SELECT mid, idx, publish_ts, publish_time, title, url, author, digest "
                "FROM articles WHERE biz=? ORDER BY publish_ts DESC, CAST(idx AS INTEGER) ASC",
                (biz,),
            )
            rows = cur.fetchall()
        return [{
            "mid": r[0], "idx": r[1], "ts": r[2] or 0, "time": r[3] or "",
            "title": r[4] or "", "url": r[5] or "", "author": r[6] or "",
            "digest": r[7] or "",
        } for r in rows]

    def export_rows(self, biz: str, order: str = "desc") -> list[dict]:
        direction = "DESC" if order == "desc" else "ASC"
        with self.lock:
            cur = self.conn.execute(
                f"SELECT publish_time, title, url, author, digest, publish_ts, idx "
                f"FROM articles WHERE biz=? ORDER BY publish_ts {direction}, CAST(idx AS INTEGER) ASC",
                (biz,),
            )
            rows = cur.fetchall()
        out = []
        for i, (ptime, title, url, author, digest, ts, idx) in enumerate(rows, 1):
            out.append({
                "序号": i, "发布时间": ptime, "标题": title, "链接": url,
                "作者": author, "摘要": digest,
            })
        return out

    def close(self) -> None:
        with self.lock:
            self.conn.close()
