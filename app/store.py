"""SQLite persistence with version checks, encrypted settings and recoverable confirmations."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from app import domain, migrations, security

DEFAULT_SETTINGS = {
    "mode": "local",
    "base_url": "https://api.openai.com/v1",
    "model_name": "gpt-4o-mini",
    "timeout_seconds": "30",
    "max_output_tokens": "512",
    "daily_limit": "20",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _expired(value: str | None) -> bool:
    if not value:
        return False
    try:
        return datetime.fromisoformat(value) < datetime.now(timezone.utc)
    except ValueError:
        return True


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load(value: str | None, fallback: Any) -> Any:
    try:
        return json.loads(value or "")
    except (TypeError, json.JSONDecodeError):
        return fallback


def _key_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16] if key else ""


def _record_digest(record: dict[str, Any]) -> str:
    return domain.digest({"id": record["id"], "version": record["version"], "result": domain.snapshot(record["result"])})


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.key_path = self.path.with_name(".context-budget-secret")
        with self._db() as conn:
            migrations.migrate(conn)

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @staticmethod
    def _record(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if not row:
            return None
        item = dict(row)
        item["payload"] = _load(item.get("payload"), {})
        item["result"] = _load(item.get("result"), {})
        item["version"] = int(item.get("version") or 0)
        return item

    def save(self, kind: str, payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        rid = secrets.token_hex(6)
        created = _now()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO records (id, kind, payload, result, created_at, updated_at, version) VALUES (?,?,?,?,?,?,0)",
                (rid, kind, _json(payload), _json(result), created, created),
            )
        item = self.get(rid)
        if not item:
            raise RuntimeError("记录写入后无法读取")
        return item

    def get(self, rid: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
        return self._record(row)

    def delete_record(self, rid: str) -> None:
        with self._db() as conn:
            conn.execute("DELETE FROM records WHERE id=?", (rid,))

    def list(self, kind: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit), 500))
        with self._db() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM records WHERE kind=? ORDER BY created_at DESC, id DESC LIMIT ?", (kind, cap)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM records ORDER BY created_at DESC, id DESC LIMIT ?", (cap,)).fetchall()
        return [item for item in (self._record(row) for row in rows) if item]

    def update_result(self, rid: str, result: dict[str, Any], expected_version: int) -> dict[str, Any]:
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
            current = self._record(row)
            if not current:
                conn.rollback()
                raise ValueError("记录不存在")
            if int(current["version"]) != int(expected_version):
                conn.rollback()
                raise RuntimeError("记录已被其他操作更新，请刷新后再试")
            conn.execute(
                "UPDATE records SET result=?, updated_at=?, version=version+1 WHERE id=? AND version=?",
                (_json(result), _now(), rid, int(expected_version)),
            )
            conn.commit()
        item = self.get(rid)
        if not item:
            raise RuntimeError("记录更新后无法读取")
        return item

    def context_digest(self) -> str:
        rows = self.list(limit=500)
        return domain.digest([{"id": item["id"], "version": item["version"], "result": domain.snapshot(item["result"])} for item in rows])

    def save_settings(self, values: dict[str, Any], api_key: str | None = None) -> dict[str, Any]:
        mode = str(values.get("mode", "local")).strip()
        if mode not in {"local", "byok"}:
            raise ValueError("模型模式必须是 local 或 byok")
        base_url = str(values.get("base_url", "")).strip() or DEFAULT_SETTINGS["base_url"]
        if mode == "byok" and not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise ValueError("模型端点必须是 http:// 或 https:// 地址")
        model_name = str(values.get("model_name", "")).strip() or DEFAULT_SETTINGS["model_name"]
        try:
            timeout = int(str(values.get("timeout_seconds", "30")).strip())
            max_out = int(str(values.get("max_output_tokens", "512")).strip())
            daily = int(str(values.get("daily_limit", "20")).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("超时、输出上限和每日上限必须是整数") from exc
        if not 1 <= timeout <= 120:
            raise ValueError("超时必须在 1 到 120 秒之间")
        if not 64 <= max_out <= 4096:
            raise ValueError("单次输出上限必须在 64 到 4096 之间")
        if not 0 <= daily <= 10_000:
            raise ValueError("每日上限必须在 0 到 10000 之间")
        clean = {
            "mode": mode,
            "base_url": base_url,
            "model_name": model_name[:120],
            "timeout_seconds": str(timeout),
            "max_output_tokens": str(max_out),
            "daily_limit": str(daily),
        }
        current = self.public_settings()
        with self._db() as conn:
            for key, value in clean.items():
                conn.execute(
                    "INSERT INTO settings (key,value,updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, value, _now()),
                )
            if api_key is not None and str(api_key).strip():
                key = str(api_key).strip()
                conn.execute(
                    "INSERT INTO settings (key,value,updated_at) VALUES ('api_key_ciphertext',?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (security.encrypt_secret(key, self.key_path), _now()),
                )
                conn.execute(
                    "INSERT INTO settings (key,value,updated_at) VALUES ('key_fingerprint',?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (_key_fingerprint(key), _now()),
                )
            changed = any(str(current.get(key)) != str(value) for key, value in clean.items())
            if changed or (api_key is not None and str(api_key).strip()):
                row = conn.execute("SELECT value FROM settings WHERE key='settings_generation'").fetchone()
                generation = int(row["value"]) + 1 if row else 1
                conn.execute(
                    "INSERT INTO settings (key,value,updated_at) VALUES ('settings_generation',?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (str(generation), _now()),
                )
        return self.public_settings()

    @staticmethod
    def _public_from_rows(rows: list[sqlite3.Row]) -> dict[str, Any]:
        values = {row["key"]: row["value"] for row in rows}
        result = dict(DEFAULT_SETTINGS)
        for key in DEFAULT_SETTINGS:
            if key in values:
                result[key] = values[key]
        result["generation"] = int(values.get("settings_generation", "0") or 0)
        result["has_key"] = bool(values.get("api_key_ciphertext"))
        result["key_fingerprint"] = values.get("key_fingerprint", "")
        result["schema_version"] = migrations.LATEST
        try:
            result["timeout_seconds"] = int(result["timeout_seconds"])
            result["max_output_tokens"] = int(result["max_output_tokens"])
            result["daily_limit"] = int(result["daily_limit"])
        except (TypeError, ValueError):
            result.update({"timeout_seconds": 30, "max_output_tokens": 512, "daily_limit": 20})
        return result

    @classmethod
    def _public_from_conn(cls, conn: sqlite3.Connection) -> dict[str, Any]:
        rows = conn.execute("SELECT key,value FROM settings").fetchall()
        return cls._public_from_rows(rows)

    @staticmethod
    def _config_from_public(public: dict[str, Any]) -> dict[str, Any]:
        return {
            "mode": public["mode"],
            "base_url": public["base_url"],
            "model_name": public["model_name"],
            "timeout_seconds": public["timeout_seconds"],
            "max_output_tokens": public["max_output_tokens"],
            "daily_limit": public["daily_limit"],
            "generation": public["generation"],
            "key_fingerprint": public["key_fingerprint"],
        }

    def public_settings(self) -> dict[str, Any]:
        with self._db() as conn:
            return self._public_from_conn(conn)

    def settings_snapshot(self) -> dict[str, Any]:
        return self._config_from_public(self.public_settings())

    def _snapshot_from_conn(self, conn: sqlite3.Connection, record_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
        record = self._record(row)
        if not record:
            raise ValueError("记录不存在")
        rows = conn.execute(
            "SELECT * FROM records ORDER BY created_at DESC, id DESC LIMIT 500"
        ).fetchall()
        records = [item for item in (self._record(item) for item in rows) if item]
        public = self._public_from_conn(conn)
        config = self._config_from_public(public)
        context_digest = domain.digest(
            [{"id": item["id"], "version": item["version"], "result": domain.snapshot(item["result"])} for item in records]
        )
        return {
            "record": record,
            "records": records,
            "settings": public,
            "config": config,
            "record_digest": _record_digest(record),
            "context_digest": context_digest,
        }

    def capture(self, record_id: str) -> dict[str, Any]:
        """Read record, context and settings from one consistent SQLite snapshot."""
        with self._db() as conn:
            conn.execute("BEGIN")
            snapshot = self._snapshot_from_conn(conn, record_id)
            conn.commit()
        return snapshot

    def api_key(self) -> str:
        with self._db() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='api_key_ciphertext'").fetchone()
        if not row:
            raise ValueError("尚未保存 API Key，请先在模型设置中填写")
        return security.decrypt_secret(row["value"], self.key_path)

    def remote_attempts_today(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        with self._db() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM ai_attempts WHERE day_utc=?", (today,)).fetchone()
        return int(row["n"] if row else 0)

    def _attempts_today(self, conn: sqlite3.Connection) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        row = conn.execute("SELECT COUNT(*) AS n FROM ai_attempts WHERE day_utc=?", (today,)).fetchone()
        return int(row["n"] if row else 0)

    @staticmethod
    def _insert_run(
        conn: sqlite3.Connection,
        record_id: str,
        capability: str,
        input_data: dict[str, Any],
        output: dict[str, Any],
        *,
        provider: str,
        model: str,
        latency_ms: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> str:
        rid = secrets.token_hex(6)
        conn.execute(
            "INSERT INTO ai_runs (id,record_id,capability,input,output,provider,model,latency_ms,input_tokens,output_tokens,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                record_id,
                capability,
                _json(input_data),
                _json(output),
                provider,
                model,
                int(latency_ms),
                int(input_tokens),
                int(output_tokens),
                _now(),
            ),
        )
        return rid

    def save_run(
        self,
        record_id: str,
        capability: str,
        input_data: dict[str, Any],
        output: dict[str, Any],
        *,
        provider: str,
        model: str,
        latency_ms: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> dict[str, Any]:
        with self._db() as conn:
            rid = self._insert_run(
                conn,
                record_id,
                capability,
                input_data,
                output,
                provider=provider,
                model=model,
                latency_ms=latency_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        run = self.get_run(rid)
        if not run:
            raise RuntimeError("模型运行写入后无法读取")
        return run

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM ai_runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["input"] = _load(item.get("input"), {})
        item["output"] = _load(item.get("output"), {})
        return item

    def list_runs(self, record_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._db() as conn:
            if record_id:
                rows = conn.execute(
                    "SELECT * FROM ai_runs WHERE record_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
                    (record_id, max(1, min(limit, 200))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM ai_runs ORDER BY created_at DESC, id DESC LIMIT ?", (max(1, min(limit, 200)),)
                ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["input"] = _load(item.get("input"), {})
            item["output"] = _load(item.get("output"), {})
            result.append(item)
        return result

    def run_counts(self, record_id: str) -> dict[str, int]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT capability, COUNT(*) AS n FROM ai_runs WHERE record_id=? GROUP BY capability", (record_id,)
            ).fetchall()
        return {row["capability"]: int(row["n"]) for row in rows}

    @staticmethod
    def _pending(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if not row:
            return None
        item = dict(row)
        for key in ("payload", "messages", "preview", "request_json", "request_snapshot", "config_snapshot", "tool_history"):
            item[key] = _load(item.get(key), [] if key == "tool_history" else {})
        item["step"] = int(item.get("step") or 0)
        item["record_version"] = int(item.get("record_version") or 0)
        return item

    @staticmethod
    def _validate_pending_request(
        record: dict[str, Any],
        messages: list[dict[str, str]],
        preview: dict[str, Any],
        request: dict[str, Any],
        config: dict[str, Any],
    ) -> None:
        if not isinstance(messages, list) or not messages:
            raise ValueError("确认单消息为空")
        if not isinstance(preview, dict) or preview.get("messages") != messages:
            raise ValueError("确认单展示消息与实际消息不一致")
        if not isinstance(request, dict) or request.get("messages") != messages:
            raise ValueError("确认单请求消息与展示不一致")
        if request.get("record_id") != record["id"] or int(request.get("record_version", -1)) != int(record["version"]):
            raise ValueError("确认单请求记录与当前记录不一致")
        if request.get("base_url") != config["base_url"]:
            raise ValueError("确认单请求端点与配置快照不一致")
        if request.get("model") != config["model_name"]:
            raise ValueError("确认单请求模型与配置快照不一致")
        if int(request.get("max_tokens", -1)) != int(config["max_output_tokens"]):
            raise ValueError("确认单请求输出上限与配置快照不一致")
        if int(request.get("timeout_seconds", -1)) != int(config["timeout_seconds"]):
            raise ValueError("确认单请求超时与配置快照不一致")
        if not isinstance(request.get("history", []), list):
            raise ValueError("确认单工具历史格式错误")
        expected = {
            "record_id": record["id"],
            "record_version": record["version"],
            "base_url": config["base_url"],
            "model": config["model_name"],
            "key_fingerprint": config["key_fingerprint"],
            "config_generation": config["generation"],
            "max_tokens": config["max_output_tokens"],
            "timeout_seconds": config["timeout_seconds"],
            "message_count": len(messages),
        }
        for key, value in expected.items():
            if preview.get(key) != value:
                raise ValueError(f"确认单展示字段 {key} 与绑定快照不一致")
        if int(preview.get("step", 0)) < 0:
            raise ValueError("确认单步骤号非法")

    def create_pending(
        self,
        *,
        record_id: str,
        capability: str,
        payload: dict[str, Any],
        messages: list[dict[str, str]],
        preview: dict[str, Any],
        request: dict[str, Any],
        provider: str,
        model: str,
        snapshot: dict[str, Any],
        ttl_seconds: int = 600,
    ) -> dict[str, Any]:
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = self._snapshot_from_conn(conn, record_id)
            except ValueError:
                conn.rollback()
                raise
            if (
                snapshot.get("record_digest") != current["record_digest"]
                or snapshot.get("context_digest") != current["context_digest"]
                or snapshot.get("config") != current["config"]
            ):
                conn.rollback()
                raise RuntimeError("预览期间记录、配置或上下文已变化，请重新预览")
            record = current["record"]
            config = current["config"]
            try:
                self._validate_pending_request(record, messages, preview, request, config)
            except ValueError:
                conn.rollback()
                raise
            rid = secrets.token_hex(6)
            now = _now()
            conn.execute(
                "INSERT INTO ai_pending (id,record_id,capability,payload,messages,preview,request_json,provider,model,status,"
                "created_at,expires_at,request_digest,config_digest,send_digest,request_snapshot,config_snapshot,"
                "record_version,context_digest) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    record_id,
                    capability,
                    _json(payload),
                    _json(messages),
                    _json(preview),
                    _json(request),
                    provider,
                    model,
                    "pending",
                    now,
                    _after(ttl_seconds),
                    current["record_digest"],
                    domain.digest(config),
                    domain.digest(request),
                    _json({"record": domain.snapshot(record["result"]), "version": record["version"]}),
                    _json(config),
                    record["version"],
                    current["context_digest"],
                ),
            )
            conn.commit()
        item = self.get_pending(rid)
        if not item:
            raise RuntimeError("确认单写入后无法读取")
        return item

    def get_pending(self, pending_id: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM ai_pending WHERE id=?", (pending_id,)).fetchone()
        return self._pending(row)

    def list_pending(self, record_id: str | None = None, status: str = "pending") -> list[dict[str, Any]]:
        with self._db() as conn:
            if record_id:
                rows = conn.execute(
                    "SELECT * FROM ai_pending WHERE record_id=? AND status=? ORDER BY created_at DESC, id DESC",
                    (record_id, status),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM ai_pending WHERE status=? ORDER BY created_at DESC, id DESC", (status,)
                ).fetchall()
        return [item for item in (self._pending(row) for row in rows) if item]

    @staticmethod
    def _pending_error(conn: sqlite3.Connection, pending_id: str, token: str, message: str) -> None:
        conn.execute(
            "UPDATE ai_pending SET status='error',claim_token='',error=?,finished_at=? "
            "WHERE id=? AND status='running' AND claim_token=?",
            (str(message)[:1000], _now(), pending_id, token),
        )

    def _assert_pending_binding(self, conn: sqlite3.Connection, pending: dict[str, Any], record_id: str) -> dict[str, Any]:
        if pending["record_id"] != record_id:
            raise RuntimeError("确认单与记录不匹配")
        current = self._snapshot_from_conn(conn, record_id)
        if current["record_digest"] != pending["request_digest"]:
            raise RuntimeError("记录在预览后已更新，请重新预览")
        if current["config"] != pending["config_snapshot"] or domain.digest(current["config"]) != pending["config_digest"]:
            raise RuntimeError("模型配置在预览后已变化，请重新预览")
        if current["context_digest"] != pending["context_digest"]:
            raise RuntimeError("上下文集合在预览后已变化，请重新预览")
        if pending["provider"] != "byok" or pending["model"] != current["config"]["model_name"]:
            raise RuntimeError("确认单提供方与配置快照不一致")
        request = pending["request_json"]
        if not isinstance(request, dict):
            raise RuntimeError("确认单请求内容损坏")
        if domain.digest(request) != pending["send_digest"]:
            raise RuntimeError("确认单发送摘要不一致，请重新预览")
        request_snapshot = pending["request_snapshot"]
        if (
            not isinstance(request_snapshot, dict)
            or int(request_snapshot.get("version", -1)) != int(current["record"]["version"])
            or request_snapshot.get("record") != domain.snapshot(current["record"]["result"])
        ):
            raise RuntimeError("确认单记录快照与当前记录不一致，请重新预览")
        try:
            self._validate_pending_request(
                current["record"], pending["messages"], pending["preview"], request, current["config"]
            )
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        return current

    def _assert_claim_current(self, conn: sqlite3.Connection, pending_id: str, claim_token: str, record_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM ai_pending WHERE id=?", (pending_id,)).fetchone()
        pending = self._pending(row)
        if not pending:
            raise ValueError("确认单不存在")
        if pending["status"] != "running" or pending["claim_token"] != claim_token:
            raise RuntimeError("确认单已被处理或令牌失效")
        self._assert_pending_binding(conn, pending, record_id)
        return pending

    @staticmethod
    def _decrypt_key_from_conn(conn: sqlite3.Connection, key_path: Path, expected_fingerprint: str) -> str:
        row = conn.execute("SELECT value FROM settings WHERE key='api_key_ciphertext'").fetchone()
        if not row:
            raise ValueError("尚未保存 API Key，请先在模型设置中填写")
        key = security.decrypt_secret(row["value"], key_path)
        if _key_fingerprint(key) != expected_fingerprint:
            raise ValueError("API Key 与预览时已变化，请重新预览")
        return key

    def claim_pending(self, pending_id: str, record_id: str, *, include_key: bool = False) -> dict[str, Any]:
        key: str | None = None
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_pending WHERE id=?", (pending_id,)).fetchone()
            pending = self._pending(row)
            if not pending:
                conn.rollback()
                raise ValueError("确认单不存在")
            if pending["status"] == "done" and pending["next_pending_id"]:
                conn.rollback()
                nxt = self.get_pending(pending["next_pending_id"])
                if not nxt:
                    raise RuntimeError("下一步确认单丢失")
                if nxt["status"] != "pending":
                    raise RuntimeError("下一步确认单正在处理，不能重复确认")
                return nxt
            if pending["status"] == "done":
                conn.rollback()
                raise RuntimeError("该确认单已完成，没有后续步骤")
            if pending["status"] == "running":
                conn.rollback()
                raise RuntimeError("该确认单正在调用模型，请稍后刷新；若长时间无响应可用恢复入口")
            if pending["status"] != "pending":
                conn.rollback()
                raise RuntimeError(f"确认单状态为 {pending['status']}，不能确认")
            if _expired(pending["expires_at"]):
                conn.execute("UPDATE ai_pending SET status='expired',finished_at=? WHERE id=?", (_now(), pending_id))
                conn.commit()
                raise RuntimeError("确认单已过期，请重新预览")
            try:
                self._assert_pending_binding(conn, pending, record_id)
            except Exception as exc:
                conn.execute(
                    "UPDATE ai_pending SET status='error',claim_token='',error=?,finished_at=? "
                    "WHERE id=? AND status='pending'",
                    (str(exc)[:1000], _now(), pending_id),
                )
                conn.commit()
                raise
            config = pending["config_snapshot"]
            limit = int(config.get("daily_limit", 20))
            attempts = self._attempts_today(conn)
            if limit <= 0:
                conn.rollback()
                raise ValueError("每日 BYOK 上限为 0，已禁用远程调用；请调整设置")
            if attempts >= limit:
                conn.rollback()
                raise ValueError("已达到今日 BYOK 调用上限，请明天再试或调整设置")
            if include_key:
                try:
                    key = self._decrypt_key_from_conn(conn, self.key_path, config["key_fingerprint"])
                except Exception as exc:
                    conn.execute(
                        "UPDATE ai_pending SET status='error',claim_token='',error=?,finished_at=? "
                        "WHERE id=? AND status='pending'",
                        (str(exc)[:1000], _now(), pending_id),
                    )
                    conn.commit()
                    raise
            token = secrets.token_hex(16)
            now = _now()
            conn.execute(
                "UPDATE ai_pending SET status='running',attempted_at=?,started_at=?,claim_token=? WHERE id=?",
                (now, now, token, pending_id),
            )
            conn.execute(
                "INSERT INTO ai_attempts (id,pending_id,record_id,day_utc,attempt_at,claim_token) VALUES (?,?,?,?,?,?)",
                (secrets.token_hex(6), pending_id, record_id, datetime.now(timezone.utc).date().isoformat(), now, token),
            )
            conn.commit()
        fresh = self.get_pending(pending_id)
        if not fresh:
            raise RuntimeError("确认单领取后无法读取")
        if include_key:
            fresh["_claim_key"] = key
        return fresh

    def finalize_pending(
        self,
        pending_id: str,
        claim_token: str,
        record_id: str,
        *,
        input_data: dict[str, Any],
        output: dict[str, Any],
        provider: str,
        model: str,
        latency_ms: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        result_builder: Callable[[str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        run_id = ""
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_pending WHERE id=?", (pending_id,)).fetchone()
            pending = self._pending(row)
            if not pending:
                conn.rollback()
                raise ValueError("确认单不存在")
            if pending["status"] == "done" and pending["run_id"]:
                conn.rollback()
                run = self.get_run(pending["run_id"])
                if not run:
                    raise RuntimeError("已完成确认单对应的运行记录丢失")
                return run
            if pending["status"] != "running" or pending["claim_token"] != claim_token:
                conn.rollback()
                raise RuntimeError("确认单已被处理或令牌失效")
            try:
                current = self._assert_pending_binding(conn, pending, record_id)
            except Exception as exc:
                self._pending_error(conn, pending_id, claim_token, str(exc))
                conn.commit()
                raise
            if provider != pending["provider"] or model != current["config"]["model_name"]:
                self._pending_error(conn, pending_id, claim_token, "结果提供方与确认快照不一致")
                conn.commit()
                raise RuntimeError("结果提供方与确认快照不一致")
            run_id = self._insert_run(
                conn,
                record_id,
                pending["capability"],
                input_data,
                output,
                provider=provider,
                model=model,
                latency_ms=latency_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
            if result_builder is not None:
                new_result = result_builder(run_id)
                if not isinstance(new_result, dict):
                    raise RuntimeError("模型结果构造器没有返回对象")
                updated = conn.execute(
                    "UPDATE records SET result=?, updated_at=?, version=version+1 WHERE id=? AND version=?",
                    (_json(new_result), _now(), record_id, int(current["record"]["version"])),
                )
                if updated.rowcount != 1:
                    raise RuntimeError("模型结果写入时记录版本已变化")
            conn.execute(
                "UPDATE ai_pending SET status='done',claim_token='',run_id=?,finished_at=? "
                "WHERE id=? AND status='running' AND claim_token=?",
                (run_id, _now(), pending_id, claim_token),
            )
            conn.commit()
        run = self.get_run(run_id)
        if not run:
            raise RuntimeError("模型运行写入后无法读取")
        return run

    def advance_pending(
        self,
        pending_id: str,
        claim_token: str,
        record_id: str,
        *,
        messages: list[dict[str, str]],
        preview: dict[str, Any],
        request: dict[str, Any],
        provider: str,
        model: str,
        ttl_seconds: int = 600,
    ) -> dict[str, Any]:
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_pending WHERE id=?", (pending_id,)).fetchone()
            pending = self._pending(row)
            if not pending:
                conn.rollback()
                raise ValueError("确认单不存在")
            if pending["status"] == "done" and pending["next_pending_id"]:
                conn.rollback()
                nxt = self.get_pending(pending["next_pending_id"])
                if not nxt:
                    raise RuntimeError("下一步确认单丢失")
                if nxt["status"] != "pending":
                    raise RuntimeError("下一步确认单正在处理，不能重复确认")
                return nxt
            if pending["status"] != "running" or pending["claim_token"] != claim_token:
                conn.rollback()
                raise RuntimeError("确认单已被处理或令牌失效")
            try:
                current = self._assert_pending_binding(conn, pending, record_id)
                if provider != pending["provider"] or model != current["config"]["model_name"]:
                    raise RuntimeError("下一步提供方与确认快照不一致")
                self._validate_pending_request(current["record"], messages, preview, request, current["config"])
            except Exception as exc:
                self._pending_error(conn, pending_id, claim_token, str(exc))
                conn.commit()
                raise
            nxt_id = secrets.token_hex(6)
            conn.execute(
                "UPDATE ai_pending SET status='done',claim_token='',run_id='',finished_at=?,next_pending_id=? "
                "WHERE id=? AND claim_token=?",
                (_now(), nxt_id, pending_id, claim_token),
            )
            conn.execute(
                "INSERT INTO ai_pending (id,record_id,capability,payload,messages,preview,request_json,provider,model,status,"
                "created_at,expires_at,request_digest,config_digest,send_digest,request_snapshot,config_snapshot,"
                "record_version,context_digest,step,tool_history,previous_pending_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    nxt_id,
                    pending["record_id"],
                    pending["capability"],
                    _json(pending["payload"]),
                    _json(messages),
                    _json(preview),
                    _json(request),
                    provider,
                    model,
                    "pending",
                    _now(),
                    _after(ttl_seconds),
                    current["record_digest"],
                    domain.digest(current["config"]),
                    domain.digest(request),
                    _json({"record": domain.snapshot(current["record"]["result"]), "version": current["record"]["version"]}),
                    _json(current["config"]),
                    current["record"]["version"],
                    current["context_digest"],
                    pending["step"] + 1,
                    _json(request.get("history", [])),
                    pending_id,
                ),
            )
            conn.commit()
        item = self.get_pending(nxt_id)
        if not item:
            raise RuntimeError("下一步确认单写入后无法读取")
        return item

    def finish_pending(self, pending_id: str, claim_token: str, run_id: str) -> None:
        with self._db() as conn:
            conn.execute(
                "UPDATE ai_pending SET status='done',claim_token='',run_id=?,finished_at=? "
                "WHERE id=? AND status='running' AND claim_token=?",
                (run_id, _now(), pending_id, claim_token),
            )

    def finish_pending_and_create_next(
        self,
        pending_id: str,
        claim_token: str,
        run_id: str,
        *,
        messages: list[dict[str, str]],
        preview: dict[str, Any],
        request: dict[str, Any],
        provider: str,
        model: str,
        ttl_seconds: int = 600,
    ) -> dict[str, Any]:
        pending = self.get_pending(pending_id)
        if not pending:
            raise ValueError("确认单不存在")
        return self.advance_pending(
            pending_id,
            claim_token,
            pending["record_id"],
            messages=messages,
            preview=preview,
            request=request,
            provider=provider,
            model=model,
            ttl_seconds=ttl_seconds,
        )

    def assert_claim_current(self, pending_id: str, claim_token: str, record_id: str) -> dict[str, Any]:
        with self._db() as conn:
            return self._assert_claim_current(conn, pending_id, claim_token, record_id)

    def recover_confirmation(self, pending_id: str) -> dict[str, Any] | None:
        pending = self.get_pending(pending_id)
        if not pending:
            raise ValueError("确认单不存在")
        if pending["status"] == "done":
            if pending["next_pending_id"]:
                nxt = self.get_pending(pending["next_pending_id"])
                if not nxt:
                    raise RuntimeError("下一步确认单丢失")
                if nxt["status"] != "pending":
                    raise RuntimeError("下一步确认单正在处理，不能重复确认")
                return nxt
            return None
        if pending["status"] == "running" and _expired(pending.get("attempted_at")):
            raise RuntimeError("上次模型调用结果未知，未自动重发；请取消该确认单后重新预览")
        if pending["status"] == "pending" and _expired(pending["expires_at"]):
            with self._db() as conn:
                conn.execute("UPDATE ai_pending SET status='expired',finished_at=? WHERE id=?", (_now(), pending_id))
            raise RuntimeError("确认单已过期，请重新预览")
        return pending

    def fail_pending(self, pending_id: str, claim_token: str, error: str) -> None:
        with self._db() as conn:
            conn.execute(
                "UPDATE ai_pending SET status='error',claim_token='',error=?,finished_at=? WHERE id=? AND claim_token=?",
                (str(error)[:1000], _now(), pending_id, claim_token),
            )

    def cancel_pending(self, pending_id: str) -> None:
        with self._db() as conn:
            conn.execute(
                "UPDATE ai_pending SET status='cancelled',claim_token='',finished_at=? WHERE id=? AND status IN ('pending','error','expired')",
                (_now(), pending_id),
            )

    def close(self) -> None:
        return
