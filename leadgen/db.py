from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import config

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    target = str(path or config.LEADS_DB_PATH)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    apply_migrations(conn)
    return conn


def apply_migrations(conn: sqlite3.Connection) -> None:
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    for sql_file in files:
        version = int(sql_file.name.split("_", 1)[0])
        if version > current:
            conn.executescript(sql_file.read_text(encoding="utf-8"))
            conn.execute(f"PRAGMA user_version = {version}")
            conn.commit()
            current = version


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ------------------------------------------------------------------ cache.db
def connect_cache(path: Path | str | None = None) -> sqlite3.Connection:
    target = str(path or config.CACHE_DB_PATH)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS http_cache (
            key TEXT PRIMARY KEY,
            payload BLOB NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_cache (
            key TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def http_cache_get(cache_conn: sqlite3.Connection, key: str, ttl_days: float) -> dict[str, Any] | None:
    if ttl_days <= 0:
        return None
    row = cache_conn.execute("SELECT payload, created_at FROM http_cache WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    if (time.time() - float(row["created_at"])) >= ttl_days * 86400.0:
        return None
    try:
        raw = zlib.decompress(row["payload"]).decode("utf-8")
        return json.loads(raw)
    except Exception:
        return None


def http_cache_set(cache_conn: sqlite3.Connection, key: str, data: dict[str, Any]) -> None:
    compressed = zlib.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"), level=6)
    cache_conn.execute(
        """INSERT INTO http_cache(key, payload, created_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at""",
        (key, compressed, time.time()),
    )
    cache_conn.commit()


def ai_cache_get(cache_conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = cache_conn.execute("SELECT payload FROM ai_cache WHERE key=?", (key,)).fetchone()
    return _loads(row["payload"], None) if row else None


def ai_cache_set(cache_conn: sqlite3.Connection, key: str, data: dict[str, Any]) -> None:
    cache_conn.execute(
        """INSERT INTO ai_cache(key, payload, created_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at""",
        (key, _dumps(data), time.time()),
    )
    cache_conn.commit()


def cache_stats(cache_conn: sqlite3.Connection) -> dict[str, int]:
    http_n = int(cache_conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0])
    ai_n = int(cache_conn.execute("SELECT COUNT(*) FROM ai_cache").fetchone()[0])
    return {"http": http_n, "ai": ai_n}


def cache_clear(cache_conn: sqlite3.Connection, kind: str = "all") -> int:
    total = 0
    if kind in {"all", "http"}:
        total += int(cache_conn.execute("DELETE FROM http_cache").rowcount)
    if kind in {"all", "ai"}:
        total += int(cache_conn.execute("DELETE FROM ai_cache").rowcount)
    cache_conn.commit()
    return total


