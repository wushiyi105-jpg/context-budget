"""Dependency-free, versioned SQLite migrations for Context Budget."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

LATEST = 3

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    result TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT,
    version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ai_runs (
    id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    input TEXT NOT NULL,
    output TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'local',
    model TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_pending (
    id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    payload TEXT NOT NULL,
    messages TEXT NOT NULL,
    preview TEXT NOT NULL,
    request_json TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    request_digest TEXT NOT NULL DEFAULT '',
    config_digest TEXT NOT NULL DEFAULT '',
    send_digest TEXT NOT NULL DEFAULT '',
    request_snapshot TEXT NOT NULL DEFAULT '{}',
    config_snapshot TEXT NOT NULL DEFAULT '{}',
    attempted_at TEXT,
    step INTEGER NOT NULL DEFAULT 0,
    tool_history TEXT NOT NULL DEFAULT '[]',
    record_version INTEGER NOT NULL DEFAULT 0,
    claim_token TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    previous_pending_id TEXT NOT NULL DEFAULT '',
    next_pending_id TEXT NOT NULL DEFAULT '',
    context_digest TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_records_created ON records(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_runs_record ON ai_runs(record_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_pending_record ON ai_pending(record_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_pending_status ON ai_pending(status, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_pending_attempted ON ai_pending(attempted_at);
"""

VERSION2_COLUMNS = {
    "records": (
        ("updated_at", "TEXT"),
        ("version", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "ai_pending": (
        ("request_digest", "TEXT NOT NULL DEFAULT ''"),
        ("config_digest", "TEXT NOT NULL DEFAULT ''"),
        ("send_digest", "TEXT NOT NULL DEFAULT ''"),
        ("request_snapshot", "TEXT NOT NULL DEFAULT '{}'"),
        ("config_snapshot", "TEXT NOT NULL DEFAULT '{}'"),
        ("attempted_at", "TEXT"),
        ("step", "INTEGER NOT NULL DEFAULT 0"),
        ("tool_history", "TEXT NOT NULL DEFAULT '[]'"),
        ("record_version", "INTEGER NOT NULL DEFAULT 0"),
        ("claim_token", "TEXT NOT NULL DEFAULT ''"),
        ("run_id", "TEXT NOT NULL DEFAULT ''"),
        ("previous_pending_id", "TEXT NOT NULL DEFAULT ''"),
        ("next_pending_id", "TEXT NOT NULL DEFAULT ''"),
        ("context_digest", "TEXT NOT NULL DEFAULT ''"),
    ),
}


VERSION3_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_attempts (
    id TEXT PRIMARY KEY,
    pending_id TEXT NOT NULL UNIQUE,
    record_id TEXT NOT NULL,
    day_utc TEXT NOT NULL,
    attempt_at TEXT NOT NULL,
    claim_token TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_attempts_day ON ai_attempts(day_utc);
CREATE INDEX IF NOT EXISTS idx_ai_attempts_record ON ai_attempts(record_id, attempt_at DESC);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def migrate(conn: sqlite3.Connection) -> int:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied = {int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    if 1 not in applied:
        conn.executescript(BASE_SCHEMA)
        conn.execute("INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (1, ?)", (_now(),))
    if 2 not in applied:
        for table, columns in VERSION2_COLUMNS.items():
            for column, definition in columns:
                _ensure_column(conn, table, column, definition)
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES ('settings_generation','0',?)",
            (_now(),),
        )
        conn.execute("INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (2, ?)", (_now(),))
    if 3 not in applied:
        conn.executescript(VERSION3_SCHEMA)
        conn.execute("INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (3, ?)", (_now(),))
    return LATEST
