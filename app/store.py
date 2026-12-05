import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path=None):
        self.path = Path(path or os.environ.get("APP_DB", "data/app.db"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self):
        with self._conn() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS records ("
                "id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, "
                "result TEXT NOT NULL, created_at TEXT NOT NULL)"
            )

    def save(self, kind, payload, result):
        rid = uuid.uuid4().hex[:12]
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO records (id, kind, payload, result, created_at) VALUES (?, ?, ?, ?, ?)",
                (rid, kind, json.dumps(payload, ensure_ascii=False), json.dumps(result, ensure_ascii=False), _now()),
            )
        return self.get(rid)

    def update_result(self, rid, result):
        with self._conn() as conn:
            conn.execute("UPDATE records SET result = ? WHERE id = ?", (json.dumps(result, ensure_ascii=False), rid))
        return self.get(rid)

    def get(self, rid):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM records WHERE id = ?", (rid,)).fetchone()
        return self._row(row) if row else None

    def list(self, kind=None):
        with self._conn() as conn:
            if kind:
                rows = conn.execute("SELECT * FROM records WHERE kind = ? ORDER BY created_at DESC", (kind,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM records ORDER BY created_at DESC").fetchall()
        return [self._row(row) for row in rows]

    @staticmethod
    def _row(row):
        return {
            "id": row["id"],
            "kind": row["kind"],
            "payload": json.loads(row["payload"]),
            "result": json.loads(row["result"]),
            "created_at": row["created_at"],
        }
