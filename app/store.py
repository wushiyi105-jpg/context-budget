"""SQLite persistence with version checks, encrypted settings and recoverable confirmations."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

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

    def public_settings(self) -> dict[str, Any]:
        with self._db() as conn:
            rows = conn.execute("SELECT key,value FROM settings").fetchall()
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

    def settings_snapshot(self) -> dict[str, Any]:
        public = self.public_settings()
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

    def api_key(self) -> str:
        with self._db() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='api_key_ciphertext'").fetchone()
        if not row:
            raise ValueError("尚未保存 API Key，请先在模型设置中填写")
        return security.decrypt_secret(row["value"], self.key_path)

    def remote_attempts_today(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        with self._db() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM ai_pending WHERE provider='byok' AND substr(created_at,1,10)=?",
                (today,),
            ).fetchone()
        return int(row["n"] if row else 0)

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
        rid = secrets.token_hex(6)
        created = _now()
        with self._db() as conn:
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
                    created,
                ),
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
        ttl_seconds: int = 600,
    ) -> dict[str, Any]:
        record = self.get(record_id)
        if not record:
            raise ValueError("记录不存在")
        settings = self.settings_snapshot()
        rid = secrets.token_hex(6)
        now = _now()
        request_digest = _record_digest(record)
        context_digest = self.context_digest()
        config_digest = domain.digest(settings)
        send_digest = domain.digest(request)
        with self._db() as conn:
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
                    request_digest,
                    config_digest,
                    send_digest,
                    _json({"record": domain.snapshot(record["result"]), "version": record["version"]}),
                    _json(settings),
                    record["version"],
                    context_digest,
                ),
            )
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

    def _assert_claim_current(self, conn: sqlite3.Connection, pending_id: str, claim_token: str, record_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM ai_pending WHERE id=?", (pending_id,)).fetchone()
        pending = self._pending(row)
        if not pending:
            raise ValueError("确认单不存在")
        if pending["status"] != "running" or pending["claim_token"] != claim_token:
            raise RuntimeError("确认单已被处理或令牌失效")
        if pending["record_id"] != record_id:
            raise RuntimeError("确认单与记录不匹配")
        record = self.get(record_id)
        if not record:
            raise RuntimeError("记录已不存在")
        if int(record["version"]) != int(pending["record_version"]):
            raise RuntimeError("记录在预览后已更新，请重新预览")
        if self.settings_snapshot() != pending["config_snapshot"]:
            raise RuntimeError("模型配置在预览后已变化，请重新预览")
        if _record_digest(record) != pending["request_digest"]:
            raise RuntimeError("记录内容与预览时不一致，请重新预览")
        if self.context_digest() != pending["context_digest"]:
            raise RuntimeError("上下文集合在预览后已变化，请重新预览")
        return pending

    def claim_pending(self, pending_id: str, record_id: str) -> dict[str, Any]:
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
            record = self.get(record_id)
            if not record or record["id"] != pending["record_id"]:
                conn.rollback()
                raise RuntimeError("确认单与记录不匹配")
            if record["version"] != pending["record_version"] or _record_digest(record) != pending["request_digest"]:
                conn.rollback()
                raise RuntimeError("记录在预览后已更新，请重新预览")
            if self.settings_snapshot() != pending["config_snapshot"]:
                conn.rollback()
                raise RuntimeError("模型配置在预览后已变化，请重新预览")
            if self.context_digest() != pending["context_digest"]:
                conn.rollback()
                raise RuntimeError("上下文集合在预览后已变化，请重新预览")
            token = secrets.token_hex(16)
            conn.execute(
                "UPDATE ai_pending SET status='running',attempted_at=?,started_at=?,claim_token=? WHERE id=?",
                (_now(), _now(), token, pending_id),
            )
            conn.commit()
            fresh = self.get_pending(pending_id)
            if not fresh:
                raise RuntimeError("确认单领取后无法读取")
            return fresh

    def finish_pending(self, pending_id: str, claim_token: str, run_id: str) -> None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM ai_pending WHERE id=?", (pending_id,)).fetchone()
            pending = self._pending(row)
            if not pending:
                raise ValueError("确认单不存在")
            if pending["status"] == "done" and pending["run_id"] == run_id:
                return
            if pending["status"] != "running" or pending["claim_token"] != claim_token:
                raise RuntimeError("确认单已被处理或令牌失效")
            conn.execute(
                "UPDATE ai_pending SET status='done',claim_token='',run_id=?,finished_at=? WHERE id=? AND claim_token=?",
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
            record = self.get(pending["record_id"])
            if not record or record["version"] != pending["record_version"]:
                conn.rollback()
                raise RuntimeError("记录在预览后已更新，请重新预览")
            if self.settings_snapshot() != pending["config_snapshot"]:
                conn.rollback()
                raise RuntimeError("模型配置在预览后已变化，请重新预览")
            if self.context_digest() != pending["context_digest"]:
                conn.rollback()
                raise RuntimeError("上下文集合在预览后已变化，请重新预览")
            nxt_id = secrets.token_hex(6)
            conn.execute(
                "UPDATE ai_pending SET status='done',claim_token='',run_id=?,finished_at=?,next_pending_id=? "
                "WHERE id=? AND claim_token=?",
                (run_id, _now(), nxt_id, pending_id, claim_token),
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
                    pending["request_digest"],
                    pending["config_digest"],
                    pending["send_digest"],
                    _json(pending["request_snapshot"]),
                    _json(pending["config_snapshot"]),
                    pending["record_version"],
                    pending["context_digest"],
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
