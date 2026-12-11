"""SQLite 任务队列 + 后台 worker 线程。任务跨客户端/进程持久化。"""

import json
import queue
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  kind TEXT,
  input TEXT,
  language TEXT,
  options TEXT,
  state TEXT,
  progress REAL,
  created REAL,
  started REAL,
  finished REAL,
  out_dir TEXT,
  text_path TEXT,
  source TEXT,
  error TEXT,
  meta TEXT
)
"""

TERMINAL = ("done", "error", "cancelled")


class JobStore:
    def __init__(self, db_path=None):
        config.ensure_dirs()
        self.path = Path(db_path or config.DB_PATH)
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute(SCHEMA)
            self.conn.commit()

    def create(self, kind, input_, language, options=None) -> str:
        jid = uuid.uuid4().hex[:12]
        now = time.time()
        with self.lock:
            self.conn.execute(
                "INSERT INTO jobs(id,kind,input,language,options,state,progress,created) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (jid, kind, input_, language, json.dumps(options or {}, ensure_ascii=False),
                 "queued", 0.0, now),
            )
            self.conn.commit()
        return jid

    def get(self, jid):
        with self.lock:
            row = self.conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return dict(row) if row else None

    def list(self, limit=50):
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM jobs ORDER BY created DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def update(self, jid, **fields):
        if not fields:
            return
        cols = ",".join(f"{k}=?" for k in fields)
        with self.lock:
            self.conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid))
            self.conn.commit()

    def set_progress(self, jid, p):
        self.update(jid, progress=float(p))

    def claim(self, jid) -> bool:
        """原子地把 queued 置为 running，避免同一任务被两个 worker 重复执行。"""
        with self.lock:
            cur = self.conn.execute(
                "UPDATE jobs SET state='running', started=? WHERE id=? AND state='queued'",
                (time.time(), jid),
            )
            self.conn.commit()
            return cur.rowcount == 1

    def pending_ids(self):
        with self.lock:
            rows = self.conn.execute(
                "SELECT id FROM jobs WHERE state IN ('queued','running') ORDER BY created"
            ).fetchall()
        return [r["id"] for r in rows]


class WorkerPool:
    """后台线程池：从队列取任务执行。应用启动时恢复上次未完成的任务。"""

    def __init__(self, store: JobStore, executor, n: int):
        self.store = store
        self.executor = executor
        self.n = max(1, n)
        self.q: queue.Queue = queue.Queue()
        self.threads = []
        self.started = False
        self.lock = threading.Lock()

    def start(self):
        """只启动 worker 线程（幂等），不入队任何任务。"""
        with self.lock:
            if self.started:
                return
            self.started = True
            for i in range(self.n):
                t = threading.Thread(target=self._loop, name=f"infomcp-worker-{i}", daemon=True)
                t.start()
                self.threads.append(t)

    def enqueue(self, jid):
        self.start()
        self.q.put(jid)

    def recover(self):
        """启动时把上次未完成的任务重新入队（只调用一次）。"""
        self.start()
        for jid in self.store.pending_ids():
            self.store.update(jid, state="queued")
            self.q.put(jid)

    def _loop(self):
        while True:
            jid = self.q.get()
            try:
                job = self.store.get(jid)
                if not job or job["state"] in TERMINAL:
                    continue
                if not self.store.claim(jid):  # 已被别的 worker 抢走或已取消
                    continue
                self.executor(self.store, self.store.get(jid))
            except Exception as exc:  # 兜底：任何未捕获异常都落库
                self.store.update(jid, state="error", error=str(exc), finished=time.time())
            finally:
                self.q.task_done()
