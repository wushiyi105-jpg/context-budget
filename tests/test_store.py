import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import domain
from app.store import Store


def make_pack(store, query="总结投诉", budget="80", candidates="c1 | 退款 | 5 | 40\nc2 | 广告 | 1 | 50"):
    payload = {"query": query, "budget_tokens": budget, "candidates": candidates}
    draft_result = domain.draft(payload)
    rows = draft_result["candidates"]
    selected, excluded, used = [], [], 0
    for row in rows:
        if used + int(row["tokens"]) <= int(budget):
            selected.append(row["id"])
            used += int(row["tokens"])
        else:
            excluded.append({"id": row["id"], "reason": "超出预算"})
    result, _ = domain.validate_plan(
        draft_result,
        {"selected": selected, "excluded": excluded, "summary": "测试种子装配", "confidence": 0.7},
    )
    return store.save(domain.KIND, payload, result)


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


def pending_parts(store, record, capability="observe", history=None, messages=None):
    snapshot = store.capture(record["id"])
    config = snapshot["config"]
    messages = messages or [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    history = history or []
    request = {
        "messages": messages,
        "base_url": config["base_url"],
        "model": config["model_name"],
        "max_tokens": config["max_output_tokens"],
        "timeout_seconds": config["timeout_seconds"],
        "record_id": record["id"],
        "record_version": record["version"],
        "history": history,
    }
    preview = {
        "capability": capability,
        "record_id": record["id"],
        "record_version": record["version"],
        "step": len(history),
        "provider": "byok",
        "base_url": config["base_url"],
        "model": config["model_name"],
        "key_fingerprint": config["key_fingerprint"],
        "config_generation": config["generation"],
        "max_tokens": config["max_output_tokens"],
        "timeout_seconds": config["timeout_seconds"],
        "daily_limit": config["daily_limit"],
        "message_count": len(messages),
        "messages": messages,
    }
    return snapshot, messages, preview, request


def create_pending(store, record, capability="observe", history=None, messages=None):
    snapshot, messages, preview, request = pending_parts(store, record, capability, history, messages)
    return store.create_pending(
        record_id=record["id"],
        capability=capability,
        payload={"record_version": record["version"]},
        messages=messages,
        preview=preview,
        request=request,
        provider="byok",
        model=snapshot["config"]["model_name"],
        snapshot=snapshot,
    )


def next_parts(store, pending, history):
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": json.dumps({"history": history})}]
    snapshot = store.capture(pending["record_id"])
    config = snapshot["config"]
    request = {
        "messages": messages,
        "base_url": config["base_url"],
        "model": config["model_name"],
        "max_tokens": config["max_output_tokens"],
        "timeout_seconds": config["timeout_seconds"],
        "record_id": pending["record_id"],
        "record_version": snapshot["record"]["version"],
        "history": history,
    }
    preview = {
        "capability": pending["capability"],
        "record_id": pending["record_id"],
        "record_version": snapshot["record"]["version"],
        "step": len(history),
        "provider": "byok",
        "base_url": config["base_url"],
        "model": config["model_name"],
        "key_fingerprint": config["key_fingerprint"],
        "config_generation": config["generation"],
        "max_tokens": config["max_output_tokens"],
        "timeout_seconds": config["timeout_seconds"],
        "daily_limit": config["daily_limit"],
        "message_count": len(messages),
        "messages": messages,
    }
    return messages, preview, request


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
        attempts = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert versions == {1, 2, 3}
    assert {"version", "updated_at"} <= columns
    assert "ai_attempts" in attempts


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
    assert store.get_pending(second["id"])["status"] == "error"


def test_pending_rejects_config_and_context_drift(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    byok(store, model_name="changed")
    with pytest.raises(RuntimeError, match="配置"):
        store.claim_pending(pending["id"], record["id"])
    assert store.get_pending(pending["id"])["status"] == "error"

    store2 = Store(tmp_path / "second.db")
    record2 = make_pack(store2)
    byok(store2)
    pending2 = create_pending(store2, record2)
    make_pack(store2, query="另一个")
    with pytest.raises(RuntimeError, match="上下文集合"):
        store2.claim_pending(pending2["id"], record2["id"])
    assert store2.get_pending(pending2["id"])["status"] == "error"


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
    assert store.remote_attempts_today() == 0


def test_preview_snapshot_rejects_drift_before_insert(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    snapshot, messages, preview, request = pending_parts(store, record)
    byok(store, model_name="changed")
    with pytest.raises(RuntimeError, match="预览期间"):
        store.create_pending(
            record_id=record["id"],
            capability="observe",
            payload={"record_version": record["version"]},
            messages=messages,
            preview=preview,
            request=request,
            provider="byok",
            model="synthetic",
            snapshot=snapshot,
        )
    assert store.remote_attempts_today() == 0


def test_next_pending_recomputes_send_digest_and_recovers_idempotently(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    claimed = store.claim_pending(pending["id"], record["id"])
    history = [{"tool": "list_excluded", "args": {}, "reason": "先看舍弃", "result": {"excluded": []}}]
    messages, preview, request = next_parts(store, claimed, history)
    nxt = store.advance_pending(
        pending["id"],
        claimed["claim_token"],
        record["id"],
        messages=messages,
        preview=preview,
        request=request,
        provider="byok",
        model="synthetic",
    )
    assert nxt["step"] == 1
    assert nxt["send_digest"] == domain.digest(request)
    assert nxt["send_digest"] != pending["send_digest"]
    assert nxt["tool_history"] == history
    assert store.recover_confirmation(pending["id"])["id"] == nxt["id"]
    again = store.advance_pending(
        pending["id"],
        claimed["claim_token"],
        record["id"],
        messages=messages,
        preview=preview,
        request=request,
        provider="byok",
        model="synthetic",
    )
    assert again["id"] == nxt["id"]


def test_cancel_and_expired_do_not_consume_attempts(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, daily_limit="2")
    cancelled = create_pending(store, record)
    store.cancel_pending(cancelled["id"])
    expired = create_pending(store, record)
    with sqlite3.connect(tmp_path / "app.db") as conn:
        conn.execute("UPDATE ai_pending SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (expired["id"],))
    with pytest.raises(RuntimeError, match="过期"):
        store.claim_pending(expired["id"], record["id"])
    assert store.remote_attempts_today() == 0
    live = create_pending(store, record)
    store.claim_pending(live["id"], record["id"])
    assert store.remote_attempts_today() == 1


def test_daily_limit_zero_disables_remote_claims(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, daily_limit="0")
    pending = create_pending(store, record)
    with pytest.raises(ValueError, match="上限为 0"):
        store.claim_pending(pending["id"], record["id"])
    assert store.get_pending(pending["id"])["status"] == "pending"
    assert store.remote_attempts_today() == 0


def test_daily_limit_concurrent_claim_counts_once(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, daily_limit="1")
    first = create_pending(store, record)
    second = create_pending(store, record)
    barrier = threading.Barrier(2)
    outcomes = []

    def claim(pending_id):
        barrier.wait()
        try:
            outcomes.append(("ok", store.claim_pending(pending_id, record["id"])["id"]))
        except Exception as exc:
            outcomes.append(("error", str(exc)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(claim, [first["id"], second["id"]]))
    assert sum(1 for kind, _ in outcomes if kind == "ok") == 1
    assert any("上限" in value for kind, value in outcomes if kind == "error")
    assert store.remote_attempts_today() == 1


def test_cross_day_attempts_do_not_block_today(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, daily_limit="1")
    first = create_pending(store, record)
    store.claim_pending(first["id"], record["id"])
    assert store.remote_attempts_today() == 1
    with sqlite3.connect(tmp_path / "app.db") as conn:
        conn.execute("UPDATE ai_attempts SET day_utc='2000-01-01'")
    assert store.remote_attempts_today() == 0
    second = create_pending(store, record)
    assert store.claim_pending(second["id"], record["id"])["status"] == "running"


def test_tampered_request_or_messages_fails_without_attempt(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    with sqlite3.connect(tmp_path / "app.db") as conn:
        conn.execute("UPDATE ai_pending SET messages=? WHERE id=?", (json.dumps([{"role": "user", "content": "tampered"}]), pending["id"]))
    with pytest.raises(RuntimeError, match="不一致"):
        store.claim_pending(pending["id"], record["id"])
    assert store.get_pending(pending["id"])["status"] == "error"
    assert store.remote_attempts_today() == 0


def test_finalize_is_atomic_and_idempotent(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    claimed = store.claim_pending(pending["id"], record["id"])
    run = store.finalize_pending(
        pending["id"],
        claimed["claim_token"],
        record["id"],
        input_data={"request": claimed["request_json"]},
        output={"body": "ok"},
        provider="byok",
        model="synthetic",
    )
    assert store.get_pending(pending["id"])["status"] == "done"
    again = store.finalize_pending(
        pending["id"],
        claimed["claim_token"],
        record["id"],
        input_data={"request": claimed["request_json"]},
        output={"body": "duplicate"},
        provider="byok",
        model="synthetic",
    )
    assert again["id"] == run["id"]
    assert len(store.list_runs(record["id"])) == 1


def _inject_done_update_failure(path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TRIGGER fail_pending_done BEFORE UPDATE OF status ON ai_pending "
        "WHEN NEW.status='done' BEGIN SELECT RAISE(ABORT, 'injected finalize failure'); END"
    )
    conn.commit()
    conn.close()


def _clear_done_update_failure(path):
    conn = sqlite3.connect(path)
    conn.execute("DROP TRIGGER fail_pending_done")
    conn.commit()
    conn.close()


def test_finalize_rolls_back_run_insert_when_pending_done_update_fails(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record, capability="judge")
    claimed = store.claim_pending(pending["id"], record["id"])
    _inject_done_update_failure(tmp_path / "app.db")
    with pytest.raises(sqlite3.IntegrityError, match="injected finalize failure"):
        store.finalize_pending(
            pending["id"],
            claimed["claim_token"],
            record["id"],
            input_data={"request": claimed["request_json"]},
            output={"body": "must roll back"},
            provider="byok",
            model="synthetic",
        )
    assert store.list_runs(record["id"]) == []
    failed = store.get_pending(pending["id"])
    assert failed["status"] == "running"
    assert failed["run_id"] == ""

    _clear_done_update_failure(tmp_path / "app.db")
    run = store.finalize_pending(
        pending["id"],
        failed["claim_token"],
        record["id"],
        input_data={"request": claimed["request_json"]},
        output={"body": "after recovery"},
        provider="byok",
        model="synthetic",
    )
    assert len(store.list_runs(record["id"])) == 1
    assert store.get_pending(pending["id"])["status"] == "done"
    assert store.get_pending(pending["id"])["run_id"] == run["id"]

    again = store.finalize_pending(
        pending["id"],
        failed["claim_token"],
        record["id"],
        input_data={"request": claimed["request_json"]},
        output={"body": "duplicate"},
        provider="byok",
        model="synthetic",
    )
    assert again["id"] == run["id"]
    assert len(store.list_runs(record["id"])) == 1


def test_concurrent_finalize_returns_one_run_and_one_done_state(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record, capability="judge")
    claimed = store.claim_pending(pending["id"], record["id"])
    barrier = threading.Barrier(2)
    outcomes = []

    def finalize(index):
        barrier.wait()
        try:
            run = store.finalize_pending(
                pending["id"],
                claimed["claim_token"],
                record["id"],
                input_data={"request": claimed["request_json"]},
                output={"body": f"result-{index}"},
                provider="byok",
                model="synthetic",
            )
            outcomes.append(("ok", run["id"]))
        except Exception as exc:
            outcomes.append(("error", str(exc)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(finalize, [1, 2]))
    assert [kind for kind, _ in outcomes].count("ok") == 2
    assert len({run_id for kind, run_id in outcomes if kind == "ok"}) == 1
    assert len(store.list_runs(record["id"])) == 1
    assert store.get_pending(pending["id"])["status"] == "done"



def test_late_result_after_failure_writes_no_orphan_run(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    claimed = store.claim_pending(pending["id"], record["id"])
    store.fail_pending(pending["id"], claimed["claim_token"], "network timeout")
    with pytest.raises(RuntimeError, match="令牌失效|已被处理"):
        store.finalize_pending(
            pending["id"],
            claimed["claim_token"],
            record["id"],
            input_data={"request": claimed["request_json"]},
            output={"body": "late"},
            provider="byok",
            model="synthetic",
        )
    assert store.list_runs(record["id"]) == []
    assert store.get_pending(pending["id"])["status"] == "error"


def test_finalize_config_drift_leaves_no_orphan_run(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = create_pending(store, record)
    claimed = store.claim_pending(pending["id"], record["id"])
    byok(store, model_name="changed-after-claim")
    with pytest.raises(RuntimeError, match="配置"):
        store.finalize_pending(
            pending["id"],
            claimed["claim_token"],
            record["id"],
            input_data={"request": claimed["request_json"]},
            output={"body": "late"},
            provider="byok",
            model="changed-after-claim",
        )
    assert store.list_runs(record["id"]) == []
    assert store.get_pending(pending["id"])["status"] == "error"
