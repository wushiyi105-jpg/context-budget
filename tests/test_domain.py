import pytest

from app import domain

CANDIDATES = "c1 | 投诉集中在退款 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 无关广告 | 1 | 50"


def make(**overrides):
    payload = {"query": "总结投诉", "budget_tokens": "80", "candidates": CANDIDATES}
    payload.update(overrides)
    return domain.draft(payload)


def plan(selected=None, excluded=None, **overrides):
    value = {
        "selected": ["c1", "c2"] if selected is None else selected,
        "excluded": [{"id": "c3", "reason": "低优先级且超出剩余预算"}] if excluded is None else excluded,
        "summary": "优先保留退款与物流事实。",
        "confidence": 0.8,
    }
    value.update(overrides)
    return value


def test_draft_waits_for_model_and_records_candidates():
    result = make()
    assert result["status"] == "awaiting_model"
    assert result["selected"] == [] and result["excluded"] == []
    assert result["used"] == 0
    assert [item["id"] for item in result["candidates"]] == ["c1", "c2", "c3"]
    assert result["candidates"][0]["density"] == 0.125
    assert result["model_pack"] == {}
    assert any(not check["ok"] for check in result["checks"])


def test_model_plan_is_validated_and_becomes_official_result():
    draft = make()
    result, clean = domain.validate_plan(draft, plan())
    assert result["status"] == "packed"
    assert result["used"] == 70
    assert [item["id"] for item in result["selected"]] == ["c1", "c2"]
    assert [item["id"] for item in result["excluded"]] == ["c3"]
    assert result["excluded"][0]["reason"] == "低优先级且超出剩余预算"
    assert result["utilization"] == 0.875
    assert all(check["ok"] for check in result["checks"])
    assert clean["selected"] == ["c1", "c2"]
    assert clean["excluded"][0]["id"] == "c3"
    assert result["plan_digest"] == domain.digest(clean)


def test_over_budget_plan_is_rejected():
    draft = make()
    with pytest.raises(ValueError, match="超过预算"):
        domain.validate_plan(
            draft,
            plan(selected=["c1", "c3"], excluded=[{"id": "c2", "reason": "放不下"}]),
        )


def test_plan_must_cover_every_non_selected_candidate():
    draft = make()
    with pytest.raises(ValueError, match="没有为这些候选给出取舍"):
        domain.validate_plan(draft, plan(selected=["c1"], excluded=[{"id": "c3", "reason": "低优先级"}]))


def test_plan_rejects_unknown_duplicate_empty_reason_and_no_selection():
    draft = make()
    with pytest.raises(ValueError, match="不存在"):
        domain.validate_plan(draft, plan(selected=["missing"], excluded=[]))
    with pytest.raises(ValueError, match="重复"):
        domain.validate_plan(
            draft,
            plan(selected=["c1", "c1"], excluded=[{"id": "c2", "reason": "x"}, {"id": "c3", "reason": "y"}]),
        )
    with pytest.raises(ValueError, match="舍弃理由"):
        domain.validate_plan(
            draft,
            plan(selected=["c1", "c2"], excluded=[{"id": "c3", "reason": " "}]),
        )
    with pytest.raises(ValueError, match="至少需要选择"):
        domain.validate_plan(
            draft,
            plan(selected=[], excluded=[{"id": rid, "reason": "放不下"} for rid in ("c1", "c2", "c3")]),
        )


@pytest.mark.parametrize(
    "raw,message",
    [
        ("a | 文本 | 5", "格式"),
        ("a | 文本 | 6 | 10", "优先级"),
        ("a | 文本 | 5 | 0", "tokens"),
        ("a | 文本 | 5 | 10\na | 重复 | 4 | 10", "重复"),
        ("a b | 文本 | 5 | 10", "ID"),
    ],
)
def test_invalid_candidates_are_rejected(raw, message):
    with pytest.raises(ValueError, match=message):
        domain.draft({"query": "x", "budget_tokens": "10", "candidates": raw})


def test_empty_candidates_and_bad_budget_rejected():
    with pytest.raises(ValueError):
        domain.draft({"query": "x", "budget_tokens": "10", "candidates": " "})
    with pytest.raises(ValueError):
        domain.draft({"query": "x", "budget_tokens": "0", "candidates": CANDIDATES})


def test_redraft_preserves_candidates_and_requires_new_model_plan():
    created, _ = domain.validate_plan(make(), plan())
    record = {"id": "abc123", "payload": {"query": "总结投诉", "budget_tokens": "80", "candidates": CANDIDATES}, "result": created}
    redrafted = domain.redraft(record, "40")
    assert redrafted["status"] == "awaiting_model"
    assert redrafted["budget"] == 40
    assert [item["id"] for item in redrafted["candidates"]] == ["c1", "c2", "c3"]


def test_memo_is_bounded():
    record = {"id": "abc123", "result": make()}
    assert domain.save_memo(record, {"memo": "  保留  "})["memo"] == "保留"
    with pytest.raises(ValueError, match="500"):
        domain.save_memo(record, {"memo": "x" * 501})


def test_unknown_tool_and_bad_candidate_detail_are_rejected():
    record = {"id": "abc123", "result": make()}
    with pytest.raises(ValueError, match="未登记"):
        domain.run_tool(record, "delete_everything")
    with pytest.raises(ValueError, match="候选不存在"):
        domain.run_tool(record, "candidate_detail", {"id": "missing"})


def test_demo_requires_a_model():
    demo = domain.demo()
    assert demo["draft"]["status"] == "awaiting_model"
    assert "BYOK" in demo["model_required"]
