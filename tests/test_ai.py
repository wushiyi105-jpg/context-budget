import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import ai, domain
from app.model import ModelResult
from app.store import Store


def make_pack(store, budget="80", candidates="c1 | 退款 | 5 | 40\nc2 | 广告 | 1 | 50"):
    payload = {"query": "总结投诉", "budget_tokens": budget, "candidates": candidates}
    draft_result = domain.draft(payload)
    draft_result["_test"] = True
    rows = draft_result["candidates"]
    selected, excluded, used = [], [], 0
    for row in rows:
        if used + int(row["tokens"]) <= int(budget):
            selected.append(row["id"])
            used += int(row["tokens"])
        else:
            excluded.append({"id": row["id"], "reason": "超出预算"})
    plan = {"selected": selected, "excluded": excluded, "summary": "测试种子装配", "confidence": 0.7}
    result, _ = domain.validate_plan(draft_result, plan)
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
    return store.save_settings(values, api_key=overrides.pop("api_key", "sk-test-secret"))


def test_local_preview_refuses_all_capabilities_and_writes_no_run(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    for capability in ("judge", "explain", "generate", "observe", domain.CORE_CAPABILITY):
        with pytest.raises(ValueError, match="BYOK"):
            ai.preview(store, record, capability)
    assert store.list_runs(record["id"]) == []


def test_create_pack_in_local_creates_no_record(tmp_path):
    store = Store(tmp_path / "app.db")
    with pytest.raises(ValueError, match="BYOK"):
        ai.create_pack(
            store,
            {"query": "总结投诉", "budget_tokens": "80", "candidates": "c1 | 退款 | 5 | 40\nc2 | 广告 | 1 | 50"},
        )
    assert store.list(domain.KIND) == []
    assert store.remote_attempts_today() == 0


def test_create_pack_confirms_model_plan_into_official_record(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    byok(store)
    plan = {
        "selected": ["c1"],
        "excluded": [{"id": "c2", "reason": "广告与当前投诉无关"}],
        "summary": "只保留退款事实。",
        "confidence": 0.9,
    }
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: ModelResult(json.dumps(plan), 8, 4, 10))
    outcome = ai.create_pack(
        store,
        {"query": "总结投诉", "budget_tokens": "80", "candidates": "c1 | 退款 | 5 | 40\nc2 | 广告 | 1 | 50"},
    )
    pending = outcome["pending"]
    record = store.list(domain.KIND)[0]
    assert record["result"]["status"] == "awaiting_model"
    final = ai.confirm(store, pending["id"], record["id"])
    assert final["done"] is True
    updated = store.get(record["id"])
    assert updated["result"]["status"] == "packed"
    assert [item["id"] for item in updated["result"]["selected"]] == ["c1"]
    assert updated["result"]["excluded"][0]["reason"] == "广告与当前投诉无关"
    assert updated["result"]["model_pack"]["run_id"] == final["run"]["id"]
    assert updated["result"]["model_pack"]["plan_digest"] == updated["result"]["plan_digest"]
    assert store.list_runs(record["id"])[0]["capability"] == domain.CORE_CAPABILITY
    assert store.remote_attempts_today() == 1


def test_invalid_pack_plan_keeps_draft_and_writes_no_run(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    byok(store)
    bad = {
        "selected": ["c1", "c2"],
        "excluded": [],
        "summary": "超预算",
        "confidence": 0.6,
    }
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: ModelResult(json.dumps(bad), 8, 4, 10))
    outcome = ai.create_pack(
        store,
        {"query": "总结投诉", "budget_tokens": "80", "candidates": "c1 | 退款 | 5 | 40\nc2 | 广告 | 1 | 50"},
    )
    record = store.list(domain.KIND)[0]
    with pytest.raises(ValueError, match="超过预算"):
        ai.confirm(store, outcome["pending"]["id"], record["id"])
    assert store.get(record["id"])["result"]["status"] == "awaiting_model"
    assert store.list_runs(record["id"]) == []
    assert store.get_pending(outcome["pending"]["id"])["status"] == "error"


def test_repack_preview_does_not_change_official_record_until_confirm(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = ai.preview(store, record, domain.CORE_CAPABILITY, "40")["pending"]
    assert store.get(record["id"])["result"]["status"] == "packed"
    plan = {
        "selected": ["c1"],
        "excluded": [{"id": "c2", "reason": "新预算较小"}],
        "summary": "缩到 40 tokens。",
        "confidence": 0.8,
    }
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: ModelResult(json.dumps(plan), 5, 2, 3))
    final = ai.confirm(store, pending["id"], record["id"])
    assert final["done"] is True
    updated = store.get(record["id"])
    assert updated["result"]["budget"] == 40
    assert updated["result"]["used"] == 40
    assert updated["result"]["status"] == "packed"


def test_byok_preview_freezes_complete_target_and_hides_key(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, base_url="https://example.invalid/v1/chat/completions", max_output_tokens="321", timeout_seconds="7")

    def explode(**kwargs):
        raise AssertionError("preview must not call the model")

    monkeypatch.setattr(ai.model, "complete", explode)
    pending = ai.preview(store, record, "observe")["pending"]
    preview = pending["preview"]
    assert pending["status"] == "pending"
    assert preview["base_url"] == "https://example.invalid/v1/chat/completions"
    assert preview["model"] == "synthetic"
    assert preview["max_tokens"] == 321
    assert preview["timeout_seconds"] == 7
    assert preview["key_fingerprint"]
    assert preview["config_generation"] == 1
    assert preview["message_count"] == 2
    assert preview["messages"][0]["role"] == "system"
    assert pending["send_digest"] == domain.digest(pending["request_json"])
    assert "sk-test-secret" not in json.dumps(pending, ensure_ascii=False)


def test_byok_judge_confirm_saves_run(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)

    def fake(**kwargs):
        assert kwargs["api_key"] == "sk-test-secret"
        assert kwargs["base_url"] == "https://example.invalid/v1"
        assert kwargs["model"] == "synthetic"
        return ModelResult("风险可控", 10, 4, 12)

    monkeypatch.setattr(ai.model, "complete", fake)
    pending = ai.preview(store, record, "judge")["pending"]
    result = ai.confirm(store, pending["id"], record["id"])
    assert result["done"] is True
    assert result["run"]["output"]["body"] == "风险可控"
    assert store.get_pending(pending["id"])["status"] == "done"
    assert store.remote_attempts_today() == 1


def test_observe_branches_on_actual_tool_results(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    calls = {"n": 0}

    def fake(**kwargs):
        calls["n"] += 1
        prompt = json.loads(kwargs["messages"][1]["content"])
        history = prompt["history"]
        if not history:
            content = {"action": "list_excluded", "args": {}, "reason": "先看舍弃"}
        elif history[-1]["tool"] == "list_excluded":
            item = history[-1]["result"]["excluded"][0]
            content = {"action": "candidate_detail", "args": {"id": item["id"]}, "reason": "读取舍弃候选"}
        elif history[-1]["tool"] == "candidate_detail":
            content = {"action": "budget_policy", "args": {}, "reason": "核对预算规则"}
        else:
            content = {"action": "finish", "args": {}, "reason": "信息足够"}
        return ModelResult(json.dumps(content, ensure_ascii=False), 5, 3, 8)

    monkeypatch.setattr(ai.model, "complete", fake)
    pending = ai.preview(store, record, "observe")["pending"]
    for _ in range(3):
        step = ai.confirm(store, pending["id"], record["id"])
        assert step["done"] is False
        assert step["pending"]["send_digest"] == domain.digest(step["pending"]["request_json"])
        pending = step["pending"]
    final = ai.confirm(store, pending["id"], record["id"])
    assert final["done"] is True
    run = final["run"]
    assert run["output"]["branch"] == "excluded"
    assert [step["tool"] for step in run["output"]["steps"]] == [
        "list_excluded",
        "candidate_detail",
        "budget_policy",
        "finish",
    ]
    assert calls["n"] == 4
    assert store.remote_attempts_today() == 4


def test_observe_clean_branch_uses_two_steps(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store, candidates="c1 | 退款 | 5 | 10")
    byok(store)

    def fake(**kwargs):
        prompt = json.loads(kwargs["messages"][1]["content"])
        if not prompt["history"]:
            content = {"action": "list_excluded", "args": {}, "reason": "先看舍弃"}
        else:
            content = {"action": "finish", "args": {}, "reason": "没有舍弃，直接收口"}
        return ModelResult(json.dumps(content, ensure_ascii=False), 1, 1, 1)

    monkeypatch.setattr(ai.model, "complete", fake)
    first = ai.preview(store, record, "observe")["pending"]
    second = ai.confirm(store, first["id"], record["id"])["pending"]
    final = ai.confirm(store, second["id"], record["id"])
    assert final["done"] is True
    assert [step["tool"] for step in final["run"]["output"]["steps"]] == ["list_excluded", "finish"]
    assert final["run"]["output"]["branch"] == "clean"
    assert store.remote_attempts_today() == 2


def test_unknown_tool_fails_pending(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)

    def fake(**kwargs):
        return ModelResult('{"action":"rm_rf","args":{}}', 1, 1, 1)

    monkeypatch.setattr(ai.model, "complete", fake)
    pending = ai.preview(store, record, "observe")["pending"]
    with pytest.raises(ValueError, match="未登记"):
        ai.confirm(store, pending["id"], record["id"])
    assert store.get_pending(pending["id"])["status"] == "error"


def test_stale_record_blocks_confirmation(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: ModelResult("{}", 1, 1, 1))
    pending = ai.preview(store, record, "judge")["pending"]
    store.update_result(record["id"], {**record["result"], "memo": "changed"}, 0)
    with pytest.raises(RuntimeError, match="预览后已更新"):
        ai.confirm(store, pending["id"], record["id"])
    assert store.get_pending(pending["id"])["status"] == "error"
    assert store.remote_attempts_today() == 0


def test_preview_rejects_config_drift_before_insert(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    original = store.create_pending

    def drift(**kwargs):
        byok(store, model_name="changed-between-capture-and-insert")
        return original(**kwargs)

    monkeypatch.setattr(store, "create_pending", drift)
    with pytest.raises(RuntimeError, match="预览期间"):
        ai.preview(store, record, "judge")
    assert store.remote_attempts_today() == 0


def test_aba_config_change_invalidates_pending(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = ai.preview(store, record, "judge")["pending"]
    byok(store, model_name="other")
    byok(store, model_name="synthetic")
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not send")))
    with pytest.raises(RuntimeError, match="配置"):
        ai.confirm(store, pending["id"], record["id"])
    assert store.remote_attempts_today() == 0


def test_claim_after_config_change_uses_frozen_target_and_writes_no_run(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = ai.preview(store, record, "judge")["pending"]
    captured = {}

    def fake(**kwargs):
        captured.update(kwargs)
        byok(store, base_url="https://changed.invalid/v1", model_name="changed-model", api_key="sk-rotated")
        return ModelResult("should not persist", 1, 1, 1)

    monkeypatch.setattr(ai.model, "complete", fake)
    with pytest.raises(RuntimeError, match="配置"):
        ai.confirm(store, pending["id"], record["id"])
    assert captured["base_url"] == pending["preview"]["base_url"]
    assert captured["model"] == pending["preview"]["model"]
    assert captured["api_key"] == "sk-test-secret"
    assert store.list_runs(record["id"]) == []
    assert store.get_pending(pending["id"])["status"] == "error"


def test_key_change_after_claim_uses_frozen_key_and_no_orphan(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = ai.preview(store, record, "judge")["pending"]
    captured = {}

    def fake(**kwargs):
        captured.update(kwargs)
        byok(store, api_key="sk-rotated")
        return ModelResult("should not persist", 1, 1, 1)

    monkeypatch.setattr(ai.model, "complete", fake)
    with pytest.raises(RuntimeError, match="配置"):
        ai.confirm(store, pending["id"], record["id"])
    assert captured["api_key"] == "sk-test-secret"
    assert store.list_runs(record["id"]) == []


def test_record_change_during_call_leaves_no_orphan_run(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = ai.preview(store, record, "judge")["pending"]

    def fake(**kwargs):
        store.update_result(record["id"], {**record["result"], "memo": "changed-during-call"}, 0)
        return ModelResult("late", 1, 1, 1)

    monkeypatch.setattr(ai.model, "complete", fake)
    with pytest.raises(RuntimeError, match="记录"):
        ai.confirm(store, pending["id"], record["id"])
    assert store.list_runs(record["id"]) == []
    assert store.get_pending(pending["id"])["status"] == "error"


def test_tampered_pending_messages_are_rejected_before_send(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    pending = ai.preview(store, record, "observe")["pending"]
    with sqlite3.connect(tmp_path / "app.db") as conn:
        conn.execute("UPDATE ai_pending SET messages=? WHERE id=?", (json.dumps([{"role": "user", "content": "tampered"}]), pending["id"]))
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not send")))
    with pytest.raises(RuntimeError, match="不一致"):
        ai.confirm(store, pending["id"], record["id"])
    assert store.get_pending(pending["id"])["status"] == "error"
    assert store.remote_attempts_today() == 0


def test_step_config_change_blocks_next_and_recomputes_send_digest(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    calls = {"n": 0}

    def fake(**kwargs):
        calls["n"] += 1
        return ModelResult('{"action":"list_excluded","args":{},"reason":"先看舍弃"}', 1, 1, 1)

    monkeypatch.setattr(ai.model, "complete", fake)
    first = ai.preview(store, record, "observe")["pending"]
    second = ai.confirm(store, first["id"], record["id"])["pending"]
    assert second["send_digest"] == domain.digest(second["request_json"])
    assert second["send_digest"] != first["send_digest"]
    byok(store, model_name="changed-between-steps")
    with pytest.raises(RuntimeError, match="配置"):
        ai.confirm(store, second["id"], record["id"])
    assert calls["n"] == 1
    assert store.list_runs(record["id"]) == []


def test_daily_limit_blocks_claim_not_preview(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, daily_limit="1")
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: ModelResult("ok", 1, 1, 1))
    first = ai.preview(store, record, "judge")["pending"]
    ai.confirm(store, first["id"], record["id"])
    second = ai.preview(store, record, "judge")["pending"]
    with pytest.raises(ValueError, match="上限"):
        ai.confirm(store, second["id"], record["id"])
    assert store.get_pending(second["id"])["status"] == "pending"


def test_missing_key_is_reported(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    store.save_settings({"mode": "byok", "base_url": "https://example.invalid/v1"})
    with pytest.raises(ValueError, match="API Key"):
        ai.preview(store, record, "judge")


def test_actual_synthetic_http_request_matches_preview(tmp_path):
    captured = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            captured.update(
                path=self.path,
                authorization=self.headers.get("Authorization"),
                body=body,
            )
            payload = json.dumps(
                {
                    "choices": [{"message": {"content": "synthetic http ok"}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        store = Store(tmp_path / "app.db")
        record = make_pack(store)
        base_url = f"http://127.0.0.1:{httpd.server_port}/v1"
        byok(store, base_url=base_url, model_name="synthetic-http", max_output_tokens="123")
        pending = ai.preview(store, record, "judge")["pending"]
        run = ai.confirm(store, pending["id"], record["id"])["run"]
        assert captured["path"] == "/v1/chat/completions"
        assert captured["authorization"] == "Bearer sk-test-secret"
        assert captured["body"]["model"] == pending["preview"]["model"]
        assert captured["body"]["max_tokens"] == pending["preview"]["max_tokens"]
        assert captured["body"]["messages"] == pending["preview"]["messages"]
        assert run["output"]["body"] == "synthetic http ok"
        assert store.remote_attempts_today() == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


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


def test_confirm_fault_after_run_insert_rolls_back_and_resume_does_not_resend(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    calls = {"n": 0}

    def fake(**kwargs):
        calls["n"] += 1
        return ModelResult("风险可控", 2, 1, 3)

    monkeypatch.setattr(ai.model, "complete", fake)
    pending = ai.preview(store, record, "judge")["pending"]
    _inject_done_update_failure(tmp_path / "app.db")
    with pytest.raises(sqlite3.IntegrityError, match="injected finalize failure"):
        ai.confirm(store, pending["id"], record["id"])
    assert calls["n"] == 1
    assert store.list_runs(record["id"]) == []
    failed = store.get_pending(pending["id"])
    assert failed["status"] == "running"
    assert failed["run_id"] == ""
    with pytest.raises(RuntimeError, match="未自动重发"):
        store.recover_confirmation(pending["id"])
    assert calls["n"] == 1

    _clear_done_update_failure(tmp_path / "app.db")
    run = store.finalize_pending(
        failed["id"],
        failed["claim_token"],
        record["id"],
        input_data={"request": failed["request_json"]},
        output={"title": "judge 结果", "body": "风险可控"},
        provider="byok",
        model=failed["config_snapshot"]["model_name"],
    )
    assert calls["n"] == 1
    assert len(store.list_runs(record["id"])) == 1
    assert store.get_pending(pending["id"])["status"] == "done"
    again = store.finalize_pending(
        failed["id"],
        failed["claim_token"],
        record["id"],
        input_data={"request": failed["request_json"]},
        output={"title": "judge 结果", "body": "duplicate"},
        provider="byok",
        model=failed["config_snapshot"]["model_name"],
    )
    assert again["id"] == run["id"]
    assert len(store.list_runs(record["id"])) == 1


def test_observe_final_fault_rolls_back_and_resume_does_not_resend(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)
    calls = {"n": 0}

    def fake(**kwargs):
        calls["n"] += 1
        prompt = json.loads(kwargs["messages"][1]["content"])
        history = prompt["history"]
        if not history:
            content = {"action": "list_excluded", "args": {}, "reason": "先看舍弃"}
        elif history[-1]["tool"] == "list_excluded":
            item = history[-1]["result"]["excluded"][0]
            content = {"action": "candidate_detail", "args": {"id": item["id"]}, "reason": "读取舍弃候选"}
        elif history[-1]["tool"] == "candidate_detail":
            content = {"action": "budget_policy", "args": {}, "reason": "核对预算规则"}
        else:
            content = {"action": "finish", "args": {}, "reason": "信息足够"}
        return ModelResult(json.dumps(content, ensure_ascii=False), 2, 1, 3)

    monkeypatch.setattr(ai.model, "complete", fake)
    pending = ai.preview(store, record, "observe")["pending"]
    for _ in range(3):
        pending = ai.confirm(store, pending["id"], record["id"])["pending"]
    _inject_done_update_failure(tmp_path / "app.db")
    with pytest.raises(sqlite3.IntegrityError, match="injected finalize failure"):
        ai.confirm(store, pending["id"], record["id"])
    assert calls["n"] == 4
    assert store.list_runs(record["id"]) == []
    failed = store.get_pending(pending["id"])
    assert failed["status"] == "running"
    assert failed["run_id"] == ""
    with pytest.raises(RuntimeError, match="未自动重发"):
        store.recover_confirmation(pending["id"])
    assert calls["n"] == 4

    _clear_done_update_failure(tmp_path / "app.db")
    history = list(failed["tool_history"])
    finish = domain.run_tool(store.get(record["id"]), "finish", {})
    history.append({"tool": "finish", "args": {}, "reason": "恢复提交", "result": finish})
    output = {
        "title": "观察结论",
        "summary": finish["summary"],
        "status": finish["status"],
        "steps": history,
        "branch": "excluded",
    }
    run = store.finalize_pending(
        failed["id"],
        failed["claim_token"],
        record["id"],
        input_data={"request": failed["request_json"], "history": history},
        output=output,
        provider="byok",
        model=failed["config_snapshot"]["model_name"],
    )
    assert calls["n"] == 4
    assert len(store.list_runs(record["id"])) == 1
    assert store.get_pending(pending["id"])["status"] == "done"
    assert [step["tool"] for step in run["output"]["steps"]] == [
        "list_excluded",
        "candidate_detail",
        "budget_policy",
        "finish",
    ]

