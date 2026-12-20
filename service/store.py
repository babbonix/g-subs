"""Jobs and CLI tokens in SQLite. One file, safe for the API and the two worker threads."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
create table if not exists jobs (
  id text primary key,
  owner text not null,
  name text not null,
  status text not null,          -- uploading, uploaded, extracting, queued, transcribing, done, failed, canceled
  size integer not null,         -- declared upload size in bytes
  received integer not null default 0,
  duration real,                 -- seconds of audio
  language text not null default 'el',
  preset text not null,
  glossary text not null default '',
  progress real not null default 0,
  note text not null default '',
  error text not null default '',
  stats text not null default '{}',
  created real not null,
  updated real not null,
  started real,
  finished real,
  audio_deleted integer not null default 0
);
create index if not exists jobs_status on jobs(status);
create table if not exists tokens (
  id text primary key,
  owner text not null,
  hash text not null unique,
  label text not null default '',
  created real not null,
  last_used real
);
"""

ACTIVE = ("uploading", "uploaded", "extracting", "queued", "transcribing")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()

    def _q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            return self.db.execute(sql, args).rowcount

    # jobs
    def create_job(self, owner: str, name: str, size: int, language: str, preset: str, glossary: str) -> dict:
        now = time.time()
        job_id = uuid.uuid4().hex[:12]
        self._x(
            "insert into jobs (id, owner, name, status, size, language, preset, glossary, created, updated)"
            " values (?,?,?,?,?,?,?,?,?,?)",
            (job_id, owner, name, "uploading", size, language, preset, glossary, now, now),
        )
        return self.job(job_id)

    def job(self, job_id: str) -> dict | None:
        rows = self._q("select * from jobs where id=?", (job_id,))
        return _decode(rows[0]) if rows else None

    def jobs(self, owner: str | None = None, limit: int = 200) -> list[dict]:
        if owner:
            rows = self._q("select * from jobs where owner=? order by created desc limit ?", (owner, limit))
        else:
            rows = self._q("select * from jobs order by created desc limit ?", (limit,))
        return [_decode(r) for r in rows]

    def by_status(self, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return [_decode(r) for r in self._q(f"select * from jobs where status in ({marks}) order by created", statuses)]

    def update(self, job_id: str, **fields) -> None:
        if "stats" in fields and not isinstance(fields["stats"], str):
            fields["stats"] = json.dumps(fields["stats"])
        fields["updated"] = time.time()
        sets = ",".join(f"{k}=?" for k in fields)
        self._x(f"update jobs set {sets} where id=?", (*fields.values(), job_id))

    def claim(self, job_id: str, old: str, new: str) -> bool:
        """Move a job from one status to another only if nobody else did first."""
        return self._x("update jobs set status=?, updated=? where id=? and status=?", (new, time.time(), job_id, old)) == 1

    def delete_job(self, job_id: str) -> None:
        self._x("delete from jobs where id=?", (job_id,))

    def count_active(self, owner: str) -> int:
        marks = ",".join("?" * len(ACTIVE))
        return self._q(f"select count(*) n from jobs where owner=? and status in ({marks})", (owner, *ACTIVE))[0]["n"]

    def status_counts(self) -> dict[str, int]:
        return {r["status"]: r["n"] for r in self._q("select status, count(*) n from jobs group by status")}

    # tokens
    def create_token(self, owner: str, label: str) -> tuple[str, dict]:
        raw = "gst_" + secrets.token_urlsafe(32)
        token_id = uuid.uuid4().hex[:10]
        self._x(
            "insert into tokens (id, owner, hash, label, created) values (?,?,?,?,?)",
            (token_id, owner, _hash(raw), label[:60], time.time()),
        )
        return raw, self.tokens(owner)[0]

    def tokens(self, owner: str) -> list[dict]:
        return self._q("select id, label, created, last_used from tokens where owner=? order by created desc", (owner,))

    def token_owner(self, raw: str) -> str | None:
        rows = self._q("select id, owner from tokens where hash=?", (_hash(raw),))
        if not rows:
            return None
        self._x("update tokens set last_used=? where id=?", (time.time(), rows[0]["id"]))
        return rows[0]["owner"]

    def delete_token(self, owner: str, token_id: str) -> bool:
        return self._x("delete from tokens where id=? and owner=?", (token_id, owner)) == 1


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _decode(row: dict) -> dict:
    row["stats"] = json.loads(row.get("stats") or "{}")
    return row
