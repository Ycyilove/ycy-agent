"""SQLite-backed approval coordinator. Single source of truth.

Triple binding: task_id + session_id + params_hash.
Params hash excludes __approval_id__ so that create/verify are consistent.
allow-always: a persistent grant keyed by (session_id, tool_name).
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from typing import Optional

from core.contracts import ApprovalGrant, ApprovalRecord, ToolIntent, RunContext

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS approvals (
    approval_id  TEXT PRIMARY KEY,
    task_id      TEXT NOT NULL,
    session_id   TEXT NOT NULL,
    tool_name    TEXT NOT NULL,
    params_hash  TEXT NOT NULL,
    created_at   REAL NOT NULL,
    expires_at   REAL NOT NULL,
    decision     TEXT NOT NULL DEFAULT 'pending',
    consumed     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_approvals_task ON approvals(task_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_approvals_session ON approvals(session_id, created_at DESC);
CREATE TABLE IF NOT EXISTS session_tool_grants (
    session_id  TEXT NOT NULL,
    tool_name   TEXT NOT NULL,
    granted_at  REAL NOT NULL,
    PRIMARY KEY (session_id, tool_name)
);
"""


def _hash_params(tool_name: str, params: dict) -> str:
    clean = {k: v for k, v in (params or {}).items() if k != "__approval_id__"}
    payload = json.dumps(
        {"tool": tool_name, "params": clean},
        sort_keys=True, ensure_ascii=False, default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class SqliteApprovalCoordinator:
    def __init__(self, db_path: str = "./data/sessions.db", ttl_seconds: int = 3600):
        self._db_path = db_path
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with self._conn() as conn:
                conn.executescript(_DDL)
                conn.commit()

    async def request(self, intent: ToolIntent, ctx: RunContext) -> ApprovalRecord:
        approval_id = uuid.uuid4().hex
        now = time.time()
        expires_at = now + self._ttl
        params_hash = _hash_params(intent.name, dict(intent.params or {}))
        rec = ApprovalRecord(
            approval_id=approval_id,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            tool_name=intent.name,
            params_hash=params_hash,
            created_at=now,
            expires_at=expires_at,
        )
        with self._lock:
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO approvals (approval_id, task_id, session_id, tool_name, params_hash, created_at, expires_at, decision, consumed) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0)",
                    (approval_id, ctx.task_id, ctx.session_id, intent.name, params_hash, now, expires_at),
                )
                conn.commit()
        logger.info(
            "[approval] requested id=%s task=%s session=%s tool=%s",
            approval_id, ctx.task_id, ctx.session_id, intent.name,
        )
        return rec

    async def decide(self, approval_id: str, session_id: str, action: str) -> bool:
        if action not in ("allow", "deny", "allow-always"):
            return False
        decision = "deny" if action == "deny" else "allow"
        now = time.time()
        tool_name = None
        with self._lock:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT session_id, expires_at, consumed, decision, tool_name FROM approvals WHERE approval_id=?",
                    (approval_id,),
                ).fetchone()
                if row is None:
                    return False
                if row["session_id"] != session_id:
                    return False
                if row["consumed"]:
                    return False
                if now > row["expires_at"]:
                    return False
                if row["decision"] != "pending":
                    return False
                tool_name = row["tool_name"]
                conn.execute(
                    "UPDATE approvals SET decision=?, consumed=1 WHERE approval_id=?",
                    (decision, approval_id),
                )
                if action == "allow-always" and decision == "allow":
                    conn.execute(
                        "INSERT OR IGNORE INTO session_tool_grants (session_id, tool_name, granted_at) VALUES (?, ?, ?)",
                        (session_id, tool_name, now),
                    )
                conn.commit()
        if action == "allow-always" and decision == "allow":
            logger.info("[approval] always-allow stored: session=%s tool=%s", session_id, tool_name)
        return True

    async def consume(self, approval_id: str, ctx: RunContext) -> Optional[ApprovalGrant]:
        now = time.time()
        with self._lock:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
                ).fetchone()
                if row is None:
                    return None
                if row["decision"] != "allow":
                    return None
                if row["task_id"] != ctx.task_id or row["session_id"] != ctx.session_id:
                    return None
                if now > row["expires_at"]:
                    return None
                return ApprovalGrant(
                    approval_id=row["approval_id"],
                    task_id=row["task_id"],
                    session_id=row["session_id"],
                    tool_name=row["tool_name"],
                    params_hash=row["params_hash"],
                )

    async def validate_grant(self, grant: ApprovalGrant, intent: ToolIntent, ctx: RunContext) -> bool:
        if grant.task_id != ctx.task_id or grant.session_id != ctx.session_id:
            return False
        if grant.tool_name != intent.name:
            return False
        expected = _hash_params(intent.name, dict(intent.params or {}))
        return expected == grant.params_hash

    def is_always_allowed(self, session_id: str, tool_name: str) -> bool:
        if not session_id or not tool_name:
            return False
        with self._lock:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT 1 FROM session_tool_grants WHERE session_id=? AND tool_name=?",
                    (session_id, tool_name),
                ).fetchone()
        return row is not None

    def purge_expired(self) -> int:
        now = time.time()
        with self._lock:
            with self._conn() as conn:
                cur = conn.execute("DELETE FROM approvals WHERE expires_at < ?", (now,))
                conn.commit()
                return cur.rowcount