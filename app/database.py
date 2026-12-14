"""SQLite persistence layer for NoPeek."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "nopeek.db"


def get_db_path() -> Path:
    """Resolve database file path from environment or default workspace path."""
    env_path = os.getenv("NOPEEK_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


@contextmanager
def get_connection(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection with WAL mode, busy timeout, and foreign keys enabled."""
    target = db_path or get_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    """Initialize all SQLite tables if they do not already exist."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS rooms (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                currency TEXT NOT NULL DEFAULT 'INR',
                unlock_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                owner_token TEXT NOT NULL,
                awarded_slot_id TEXT,
                award_reason TEXT NOT NULL DEFAULT '',
                created_via TEXT NOT NULL DEFAULT 'web',
                created_at TEXT NOT NULL,
                locked_at TEXT
            );

            CREATE TABLE IF NOT EXISTS line_items (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                sort_order INTEGER NOT NULL,
                name TEXT NOT NULL,
                unit TEXT NOT NULL,
                quantity REAL NOT NULL,
                is_mandatory INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS vendor_slots (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                vendor_name TEXT NOT NULL,
                invite_token TEXT NOT NULL UNIQUE,
                submitted_at TEXT,
                receipt_hash TEXT,
                commit_nonce TEXT,
                notes TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS bid_prices (
                id TEXT PRIMARY KEY,
                slot_id TEXT NOT NULL,
                line_item_id TEXT NOT NULL,
                unit_price REAL NOT NULL,
                is_excluded INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (slot_id) REFERENCES vendor_slots(id) ON DELETE CASCADE,
                FOREIGN KEY (line_item_id) REFERENCES line_items(id) ON DELETE CASCADE,
                UNIQUE (slot_id, line_item_id)
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                prev_hash TEXT NOT NULL DEFAULT '',
                entry_hash TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );
            """
        )
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(audit_logs)").fetchall()
        }
        if "prev_hash" not in existing_cols:
            conn.execute("ALTER TABLE audit_logs ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''")
        if "entry_hash" not in existing_cols:
            conn.execute("ALTER TABLE audit_logs ADD COLUMN entry_hash TEXT NOT NULL DEFAULT ''")
