"""SQLite-backed memory with bounded growth and thread safety.

* One database file under ``$ZENO_HOME/memory/zeno.db`` (never in the repo).
* All access is serialised by a lock; the connection is opened with
  ``check_same_thread=False`` so daemons, the GUI worker and the CLI can share it.
* Conversation history is pruned to ``history_limit`` rows on every insert.
* Individual entries are truncated to ``max_entry_chars`` so a runaway tool
  output cannot bloat the database.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated REAL NOT NULL
);
"""


class MemoryStore:
    def __init__(self, path: Optional[Path] = None, history_limit: int = 500, max_entry_chars: int = 8000):
        if path is None:
            from zeno.config import get_settings

            s = get_settings()
            s.ensure_dirs()
            path = s.home / "memory" / "zeno.db"
            history_limit = s.history_limit
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.history_limit = max(1, int(history_limit))
        self.max_entry_chars = max_entry_chars
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # -- history ---------------------------------------------------------------
    def add_message(self, role: str, content: str) -> None:
        content = content if len(content) <= self.max_entry_chars else content[: self.max_entry_chars] + "…[truncated]"
        with self._lock:
            conn = self._require()
            conn.execute("INSERT INTO history (ts, role, content) VALUES (?, ?, ?)", (time.time(), role, content))
            conn.execute(
                "DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT ?)",
                (self.history_limit,),
            )
            conn.commit()

    def recent(self, n: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT ts, role, content FROM history ORDER BY id DESC LIMIT ?", (max(0, n),)
            ).fetchall()
        return [{"ts": ts, "role": role, "content": c} for ts, role, c in reversed(rows)]

    def history_count(self) -> int:
        with self._lock:
            return self._require().execute("SELECT COUNT(*) FROM history").fetchone()[0]

    # -- facts -----------------------------------------------------------------
    def set_fact(self, key: str, value: Any) -> None:
        with self._lock:
            conn = self._require()
            conn.execute(
                "INSERT INTO facts (key, value, updated) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                (key, json.dumps(value), time.time()),
            )
            conn.commit()

    def get_fact(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._require().execute("SELECT value FROM facts WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def delete_fact(self, key: str) -> None:
        with self._lock:
            conn = self._require()
            conn.execute("DELETE FROM facts WHERE key=?", (key,))
            conn.commit()

    # -- lifecycle -------------------------------------------------------------
    def _require(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("MemoryStore is closed")
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
