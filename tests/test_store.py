import sqlite3

import pytest

from app import domain
from app.store import Store


def make_pack(store, query="总结投诉", budget="80", candidates="c1 | 退款 | 5 | 40\nc2 | 广告 | 1 | 50"):
    result = domain.create({"query": query, "budget_tokens": budget, "candidates": candidates})
    return store.save(domain.KIND, {"query": query, "budget_tokens": budget, "candidates": candidates}, result)


def byok(store, **overrides):
    values = {
        "mode": "byok",
        "base_url": "https://example.invalid/v1",
        "model_name": "synthetic",
        "timeout_seconds": "5",
        "max_output_tokens": "256",
        "daily_limit": "20",
    }
    values.update(overrides)
    return store.save_settings(values, api_key="sk-test-secret")


def create_pending(store, record, capability="observe"):
    settings = store.settings_snapshot()
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    return store.create_pending(
        record_id=record["id"],
        capability=capability,
        payload={"record_version": record["version"]},
        messages=messages,
        preview={"capability": capability},
        request={"messages": messages, "model": settings["model_name"]},
        provider="byok",
        model=settings["model_name"],
    )


def test_save_update_and_version_conflict(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    assert record["version"] == 0
    updated = store.update_result(record["id"], {**record["result"], "memo": "x"}, 0)
    assert updated["version"] == 1
    with pytest.raises(RuntimeError, match="其他操作"):
        store.update_result(record["id"], record["result"], 0)
    assert store.get("missing") is None
    assert len(store.list(domain.KIND)) == 1


def test_migration_repairs_legacy_database(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT, payload TEXT, result TEXT, created_at TEXT)")
    conn.execute("INSERT INTO records VALUES ('oldone','context_pack','{}','{}','2026-01-01')")
    conn.commit()
    conn.close()
    store = Store(path)
    item = store.get("oldone")
    assert item and item["version"] == 0
    with sqlite3.connect(path) as check:
        versions = {row[0] for row in check.execute("SELECT version FROM schema_migrations")}
        columns = {row[1] for row in check.execute("PRAGMA table_info(records)")}
    assert versions == {1, 2}
    assert {"version", "updated_at"} <= columns


def test_settings_are_encrypted_and_generation_changes(tmp_path):
    store = Store(tmp_path / "app.db")
    saved = store.save_settings(
        {
            "mode": "byok",
            "base_url": "https://example.invalid/v1",
            "model_name": "m",
            "timeout_seconds": "5",
            "max_output_tokens": "128",
            "daily_limit": "3",
        },
        api_key="sk-plain-secret",
    )
    assert saved["has_key"] is True
    assert saved["key_fingerprint"]
    assert saved["generation"] == 1
    raw = (tmp_path / "app.db").read_bytes()
    assert b"sk-plain-secret" not in raw
    assert store.api_key() == "sk-plain-secret"
    second = store.save_settings({"mode": "byok", "model_name": "m2"}, api_key=None)
    assert second["generation"] == 2
    assert second["key_fingerprint"] == saved["key_fingerprint"]


def test_settings_validation(tmp_path):
    store = Store(tmp_path / "app.db")
    with pytest.raises(ValueError, match="模式"):
        store.save_settings({"mode": "magic"})
    with pytest.raises(ValueError, match="超时"):
        store.save_settings({"timeout_seconds": "0"})
    with pytest.raises(ValueError, match="输出"):
        store.save_settings({"max_output_tokens": "1"})
    with pytest.raises(ValueError, match="端点"):
        store.save_settings({"mode": "byok", "base_url": "file:///tmp/key"})


def test_pending_lifecycle_and_stale_record_rejected(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    claimed = store.claim_pending(pending["id"], record["id"])
    assert claimed["status"] == "running"
    with pytest.raises(RuntimeError, match="正在调用"):
        store.claim_pending(pending["id"], record["id"])
    store.finish_pending(pending["id"], claimed["claim_token"], "run123")
    assert store.get_pending(pending["id"])["status"] == "done"

    second = create_pending(store, record)
    store.update_result(record["id"], record["result"], 0)
    with pytest.raises(RuntimeError, match="预览后已更新"):
        store.claim_pending(second["id"], record["id"])


def test_pending_rejects_config_and_context_drift(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    byok(store, model_name="changed")
    with pytest.raises(RuntimeError, match="配置"):
        store.claim_pending(pending["id"], record["id"])

    store2 = Store(tmp_path / "second.db")
    record2 = make_pack(store2)
    byok(store2)
    pending2 = create_pending(store2, record2)
    make_pack(store2, query="另一个")
    with pytest.raises(RuntimeError, match="上下文集合"):
        store2.claim_pending(pending2["id"], record2["id"])


def test_pending_expiry_and_cancel(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    with sqlite3.connect(tmp_path / "app.db") as conn:
        conn.execute("UPDATE ai_pending SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (pending["id"],))
    with pytest.raises(RuntimeError, match="过期"):
        store.claim_pending(pending["id"], record["id"])
    assert store.get_pending(pending["id"])["status"] == "expired"


def test_next_pending_and_recovery_are_idempotent(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    claimed = store.claim_pending(pending["id"], record["id"])
    nxt = store.finish_pending_and_create_next(
        pending["id"],
        claimed["claim_token"],
        "",
        messages=[{"role": "system", "content": "s"}],
        preview={"capability": "observe"},
        request={"messages": [], "history": []},
        provider="byok",
        model="synthetic",
    )
    assert nxt["step"] == 1
    assert store.recover_confirmation(pending["id"])["id"] == nxt["id"]
    again = store.finish_pending_and_create_next(
        pending["id"],
        claimed["claim_token"],
        "",
        messages=[{"role": "system", "content": "s"}],
        preview={},
        request={},
        provider="byok",
        model="synthetic",
    )
    assert again["id"] == nxt["id"]


def test_daily_attempt_count_and_cancel(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, daily_limit="2")
    first = create_pending(store, record)
    create_pending(store, record)
    assert store.remote_attempts_today() == 2
    store.cancel_pending(first["id"])
    assert store.get_pending(first["id"])["status"] == "cancelled"
