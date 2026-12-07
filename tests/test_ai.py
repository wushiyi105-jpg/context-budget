import json

import pytest

from app import ai, domain
from app.model import ModelResult
from app.store import Store


def make_pack(store, budget="80", candidates="c1 | 退款 | 5 | 40\nc2 | 广告 | 1 | 50"):
    payload = {"query": "总结投诉", "budget_tokens": budget, "candidates": candidates}
    return store.save(domain.KIND, payload, domain.create(payload))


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


def test_local_preview_persists_all_four_capabilities(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    for capability in ("judge", "explain", "generate", "observe"):
        outcome = ai.preview(store, record, capability)
        assert outcome["mode"] == "local"
        assert outcome["run"]["provider"] == "local"
        assert outcome["run"]["record_id"] == record["id"]
    assert len(store.list_runs(record["id"])) == 4


def test_byok_preview_does_not_call_model_and_hides_key(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)

    def explode(**kwargs):
        raise AssertionError("preview must not call the model")

    monkeypatch.setattr(ai.model, "complete", explode)
    outcome = ai.preview(store, record, "observe")
    assert outcome["mode"] == "byok"
    pending = outcome["pending"]
    assert pending["status"] == "pending"
    assert pending["config_snapshot"]["key_fingerprint"]
    assert "sk-test-secret" not in json.dumps(pending, ensure_ascii=False)
    assert pending["preview"]["messages"][0]["role"] == "system"


def test_byok_judge_confirm_saves_run(tmp_path, monkeypatch):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store)

    def fake(**kwargs):
        assert kwargs["api_key"] == "sk-test-secret"
        return ModelResult("风险可控", 10, 4, 12)

    monkeypatch.setattr(ai.model, "complete", fake)
    outcome = ai.preview(store, record, "judge")
    result = ai.confirm(store, outcome["pending"]["id"], record["id"])
    assert result["done"] is True
    assert result["run"]["output"]["body"] == "风险可控"
    assert store.get_pending(outcome["pending"]["id"])["status"] == "done"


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
    outcome = ai.preview(store, record, "observe")
    pending = outcome["pending"]
    for _ in range(3):
        step = ai.confirm(store, pending["id"], record["id"])
        assert step["done"] is False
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


def test_daily_limit_blocks_new_preview(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    byok(store, daily_limit="1")
    ai.preview(store, record, "judge")
    with pytest.raises(ValueError, match="上限"):
        ai.preview(store, record, "explain")


def test_missing_key_is_reported(tmp_path):
    store = Store(tmp_path / "app.db")
    record = make_pack(store)
    store.save_settings({"mode": "byok", "base_url": "https://example.invalid/v1"})
    with pytest.raises(ValueError, match="API Key"):
        ai.preview(store, record, "judge")
