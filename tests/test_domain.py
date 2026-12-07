import pytest

from app import domain

CANDIDATES = (
    "c1 | 投诉集中在退款 | 5 | 40\n"
    "c2 | 物流延迟 | 3 | 30\n"
    "c3 | 无关广告 | 1 | 50"
)


def make(**overrides):
    payload = {"query": "总结投诉", "budget_tokens": "80", "candidates": CANDIDATES}
    payload.update(overrides)
    return domain.create(payload)


def test_pack_selects_high_priority_and_records_exclusions():
    result = make()
    assert result["status"] == "packed"
    assert result["used"] == 70
    assert [item["id"] for item in result["selected"]] == ["c1", "c2"]
    assert [item["id"] for item in result["excluded"]] == ["c3"]
    assert result["excluded"][0]["reason"] == "超出预算"
    assert result["utilization"] == 0.875
    assert all(check["ok"] for check in result["checks"])


def test_priority_then_density_is_deterministic():
    result = domain.create(
        {
            "query": "排序",
            "budget_tokens": "50",
            "candidates": "a | 短 | 5 | 10\nb | 长 | 5 | 40\nc | 低 | 3 | 5",
        }
    )
    assert [item["id"] for item in result["selected"]] == ["a", "b"]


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
        domain.create({"query": "x", "budget_tokens": "10", "candidates": raw})


def test_empty_candidates_and_bad_budget_rejected():
    with pytest.raises(ValueError):
        domain.create({"query": "x", "budget_tokens": "10", "candidates": " "})
    with pytest.raises(ValueError):
        domain.create({"query": "x", "budget_tokens": "0", "candidates": CANDIDATES})


def test_repack_preserves_candidates_and_versions_semantics():
    created = make()
    record = {"id": "abc123", "result": created}
    repacked = domain.act(record, "repack", {"budget_tokens": "40"})
    assert repacked["status"] == "repacked"
    assert repacked["used"] == 40
    assert [item["id"] for item in repacked["selected"]] == ["c1"]
    assert {item["id"] for item in repacked["excluded"]} == {"c2", "c3"}
    assert len(repacked["selected"]) + len(repacked["excluded"]) == 3


def test_memo_is_bounded():
    record = {"id": "abc123", "result": make()}
    assert domain.save_memo(record, {"memo": "  保留  "})["memo"] == "保留"
    with pytest.raises(ValueError, match="500"):
        domain.save_memo(record, {"memo": "x" * 501})


def test_local_capabilities_use_real_pack():
    record = {"id": "abc123", "created_at": "2026-12-07T00:00:00+00:00", "result": make()}
    judge = domain.local_output("judge", record, [record])
    assert judge["verdict"] == "usable"
    explain = domain.local_output("explain", record, [record])
    assert "c1" in explain["body"] and "c3" in explain["body"]
    high = domain.create(
        {
            "query": "高优先级舍弃",
            "budget_tokens": "40",
            "candidates": "a | 必留 | 5 | 40\nb | 高优先级但超预算 | 4 | 20",
        }
    )
    generated = domain.local_output("generate", {"id": "def456", "result": high}, [record])
    assert generated["editable"] is True
    assert "提高预算" in generated["body"]


def test_local_observe_branches_on_tool_results():
    record = {"id": "abc123", "result": make()}
    dirty = domain.local_observe(record)
    assert dirty["branch"] == "excluded"
    assert [step["tool"] for step in dirty["steps"]] == [
        "list_excluded",
        "candidate_detail",
        "budget_policy",
        "finish",
    ]
    clean = domain.create({"query": "干净", "budget_tokens": "100", "candidates": "a | 短 | 5 | 10"})
    observed = domain.local_observe({"id": "def456", "result": clean})
    assert observed["branch"] == "clean"
    assert [step["tool"] for step in observed["steps"]] == ["list_excluded", "budget_policy", "finish"]


def test_unknown_tool_and_bad_candidate_detail_are_rejected():
    record = {"id": "abc123", "result": make()}
    with pytest.raises(ValueError, match="未登记"):
        domain.run_tool(record, "delete_everything")
    with pytest.raises(ValueError, match="候选不存在"):
        domain.run_tool(record, "candidate_detail", {"id": "missing"})


def test_demo_is_end_to_end():
    demo = domain.demo()
    assert demo["created"]["used"] == 70
    assert demo["action"]["budget"] == 60
