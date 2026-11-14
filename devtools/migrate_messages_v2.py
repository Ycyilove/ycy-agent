"""Migrate messages table to support tool messages.

Adds columns: task_id, turn_id, tool_calls, tool_call_id, tool_name.
Idempotent: uses PRAGMA table_info to skip existing columns.
Usage: python devtools/migrate_messages_v2.py [db_path]
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

_DB = sys.argv[1] if len(sys.argv) > 1 else "./data/sessions.db"

_COLUMNS = (
    ("task_id", "TEXT"),
    ("turn_id", "TEXT"),
    ("tool_calls", "TEXT"),
    ("tool_call_id", "TEXT"),
    ("tool_name", "TEXT"),
)


def _existing(conn: sqlite3.Connection, table: str) -> set:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r[1] for r in rows}


def main() -> int:
    p = Path(_DB)
    if not p.exists():
        print(f"[skip] db not found: {_DB}")
        return 0
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    existing = _existing(conn, "messages")
    added = []
    for name, typ in _COLUMNS:
        if name in existing:
            continue
        conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {typ}")
        added.append(name)
    conn.commit()
    conn.close()
    print(f"[ok] added: {added}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())