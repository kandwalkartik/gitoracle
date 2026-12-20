"""Single-process SQLite job history and bounded JSON cache."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from ingestion.github import AnalysisError


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def cache_key(value: object) -> str:
    return hashlib.sha256(json_text(value).encode()).hexdigest()


class Store:
    def __init__(self, path: str | Path, *, cache_bytes: int = 64_000_000,
                 cache_entries: int = 100, cache_ttl: int = 86400, job_limit: int = 200,
                 max_entry_bytes: int = 12_000_000):
        if min(cache_bytes, cache_entries, cache_ttl, job_limit, max_entry_bytes) < 1:
            raise ValueError("Storage limits must be positive")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_bytes, self.cache_entries, self.cache_ttl = cache_bytes, cache_entries, cache_ttl
        self.job_limit, self.max_entry_bytes = job_limit, min(max_entry_bytes, cache_bytes)
        with self.connection() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
              CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, state TEXT NOT NULL, request_json TEXT NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL, report_key TEXT,
                error_json TEXT, metrics_json TEXT
              );
              CREATE TABLE IF NOT EXISTS cache (
                kind TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL,
                size INTEGER NOT NULL, created REAL NOT NULL, accessed REAL NOT NULL,
                PRIMARY KEY(kind,key)
              );
              CREATE INDEX IF NOT EXISTS cache_accessed ON cache(accessed);
            """)
            # Single worker process only; after restart unfinished jobs cannot resume safely.
            con.execute("UPDATE jobs SET state='failed', updated=?, error_json=? WHERE state IN ('queued','running','cancelling')",
                        (time.time(), json_text({"code": "INTERRUPTED", "message": "Service restarted before the job completed"})))

    @contextmanager
    def connection(self):
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def add_job(self, job_id: str, request: dict) -> None:
        now = time.time()
        with self.connection() as con:
            # Remove oldest terminal rows first; active rows are never evicted.
            count = con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            if count >= self.job_limit:
                con.execute("""DELETE FROM jobs WHERE id IN (
                    SELECT id FROM jobs WHERE state IN ('succeeded','failed','cancelled')
                    ORDER BY updated,id LIMIT ?)""", (count - self.job_limit + 1,))
            if con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] >= self.job_limit:
                raise AnalysisError("QUEUE_FULL", "Job history is full of active requests")
            con.execute("INSERT INTO jobs(id,state,request_json,created,updated) VALUES(?,?,?,?,?)",
                        (job_id, "queued", json_text(request), now, now))

    def update_job(self, job_id: str, state: str, *, report_key: str | None = None,
                   error: dict | None = None, metrics: dict | None = None) -> None:
        with self.connection() as con:
            con.execute("UPDATE jobs SET state=?, updated=?,report_key=?,error_json=?,metrics_json=? WHERE id=?",
                        (state, time.time(), report_key, json_text(error) if error is not None else None,
                         json_text(metrics) if metrics is not None else None, job_id))

    def job(self, job_id: str) -> dict | None:
        with self.connection() as con:
            row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "status": row["state"], "request": json.loads(row["request_json"]),
                "created_at": row["created"], "updated_at": row["updated"],
                "report_key": row["report_key"], "error": json.loads(row["error_json"]) if row["error_json"] else None,
                "metrics": json.loads(row["metrics_json"]) if row["metrics_json"] else None}

    def get(self, kind: str, key: str) -> dict | None:
        now = time.time()
        with self.connection() as con:
            row = con.execute("SELECT payload,created FROM cache WHERE kind=? AND key=?", (kind,key)).fetchone()
            if row is None:
                return None
            if now - row["created"] >= self.cache_ttl:
                con.execute("DELETE FROM cache WHERE kind=? AND key=?", (kind,key))
                return None
            con.execute("UPDATE cache SET accessed=? WHERE kind=? AND key=?", (now,kind,key))
            return json.loads(row["payload"])

    def put(self, kind: str, key: str, value: dict) -> None:
        payload = json_text(value)
        size = len(payload.encode("utf-8"))
        if size > self.max_entry_bytes:
            raise AnalysisError("CACHE_ENTRY_LIMIT", "Snapshot or report exceeds the configured storage limit")
        now = time.time()
        with self.connection() as con:
            con.execute("DELETE FROM cache WHERE created<=?", (now - self.cache_ttl,))
            con.execute("INSERT OR REPLACE INTO cache(kind,key,payload,size,created,accessed) VALUES(?,?,?,?,?,?)",
                        (kind,key,payload,size,now,now))
            count, total = con.execute("SELECT COUNT(*),COALESCE(SUM(size),0) FROM cache").fetchone()
            if count > self.cache_entries or total > self.cache_bytes:
                rows = con.execute("SELECT kind,key,size FROM cache WHERE NOT(kind=? AND key=?) ORDER BY accessed,kind,key",
                                   (kind,key)).fetchall()
                for old in rows:
                    if count <= self.cache_entries and total <= self.cache_bytes:
                        break
                    con.execute("DELETE FROM cache WHERE kind=? AND key=?", (old["kind"],old["key"]))
                    count -= 1
                    total -= old["size"]
