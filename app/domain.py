from __future__ import annotations

import hashlib
import json
import re
from typing import Any

TITLE = "Context Budget"
TAGLINE = "在明确 token 预算内挑选上下文，并留下为什么选它、为什么舍弃它的依据。"
VERSION = "0.2.1"
KIND = "context_pack"

STATUS_LABEL = {
    "packed": "已装配",
    "repacked": "已重装配",
    "needs_tuning": "待调整",
}

FIELDS = [
    {"name": "query", "label": "当前问题", "type": "text", "required": True, "placeholder": "总结本周客户投诉"},
    {"name": "budget_tokens", "label": "预算 tokens", "type": "number", "required": True, "placeholder": "80"},
    {
        "name": "candidates",
        "label": "候选（每行：id | 文本 | 优先级1-5 | tokens）",
        "type": "textarea",
        "required": True,
        "placeholder": "c1 | 投诉集中在退款 | 5 | 40\nc2 | 物流延迟 | 3 | 30",
    },
]
ACTIONS = [{"value": "repack", "label": "按新预算重新装配"}]
CAPABILITIES = [
    {"key": "judge", "label": "判断", "hint": "判断当前装配是否可信、是否有高优先级内容被舍弃"},
    {"key": "explain", "label": "解释", "hint": "解释每条为什么入选或被舍弃"},
    {"key": "generate", "label": "生成", "hint": "生成可编辑的下一版装配方案"},
    {"key": "observe", "label": "观察", "hint": "按工具结果逐步检查舍弃项与预算规则"},
]

_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_MAX_CANDIDATES = 200
_MAX_TEXT = 300
_MAX_TOKENS = 100_000
_MAX_BUDGET = 1_000_000


def digest(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _text(value: Any, label: str, limit: int) -> str:
    text = str(value or "").strip()
    if not 1 <= len(text) <= limit:
        raise ValueError(f"{label}必须在 1 到 {limit} 个字符之间")
    return text


def _int(value: Any, label: str, low: int, high: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是整数") from exc
    if not low <= parsed <= high:
        raise ValueError(f"{label}必须在 {low} 到 {high} 之间")
    return parsed


def _candidate_id(value: Any) -> str:
    text = str(value or "").strip()
    if not _ID.match(text):
        raise ValueError("候选 ID 只能使用字母、数字、下划线或短横线")
    return text


def _candidates(raw: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in str(raw or "").splitlines():
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 4:
            raise ValueError("候选格式必须是 id | 文本 | 优先级 | tokens")
        rid = _candidate_id(parts[0])
        if rid in seen:
            raise ValueError(f"候选 ID 重复：{rid}")
        seen.add(rid)
        rows.append(
            {
                "id": rid,
                "text": _text(parts[1], "候选文本", _MAX_TEXT),
                "priority": _int(parts[2], "优先级", 1, 5),
                "tokens": _int(parts[3], "候选 tokens", 1, _MAX_TOKENS),
            }
        )
    if not rows:
        raise ValueError("至少需要一个候选")
    if len(rows) > _MAX_CANDIDATES:
        raise ValueError(f"候选不能超过 {_MAX_CANDIDATES} 条")
    return rows


def _with_density(candidate: dict[str, Any]) -> dict[str, Any]:
    item = dict(candidate)
    item["density"] = round(float(item["priority"]) / max(int(item["tokens"]), 1), 6)
    return item


def _pack(candidates: list[dict[str, Any]], budget: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    ranked = sorted(
        [_with_density(item) for item in candidates],
        key=lambda item: (-int(item["priority"]), -float(item["density"]), str(item["id"])),
    )
    selected: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    used = 0
    for item in ranked:
        if used + int(item["tokens"]) <= budget:
            selected.append(item)
            used += int(item["tokens"])
        else:
            excluded.append({**item, "reason": "超出预算"})
    return selected, excluded, used


def _result(query: str, budget: int, selected: list[dict[str, Any]], excluded: list[dict[str, Any]], used: int) -> dict[str, Any]:
    utilization = round(used / budget, 4) if budget else 0.0
    check_budget = {"key": "budget", "label": "预算未超", "ok": used <= budget, "detail": f"{used}/{budget} tokens"}
    check_cover = {"key": "coverage", "label": "至少一条入选", "ok": bool(selected), "detail": f"{len(selected)} 条入选"}
    check_excluded = {
        "key": "excluded",
        "label": "舍弃有记录",
        "ok": True,
        "detail": f"{len(excluded)} 条舍弃" if excluded else "无舍弃",
    }
    return {
        "query": query,
        "budget": budget,
        "selected": selected,
        "excluded": excluded,
        "used": used,
        "remaining": budget - used,
        "utilization": utilization,
        "status": "packed",
        "summary": f"{query}: {used}/{budget} tokens, {len(selected)} 条入选",
        "checks": [check_budget, check_cover, check_excluded],
        "resolution": {},
        "memo": "",
    }


def create(payload: dict[str, Any], existing: Any = None) -> dict[str, Any]:
    del existing
    query = _text(payload.get("query", ""), "当前问题", 120)
    budget = _int(payload.get("budget_tokens", 0), "预算", 1, _MAX_BUDGET)
    selected, excluded, used = _pack(_candidates(payload.get("candidates", "")), budget)
    return _result(query, budget, selected, excluded, used)


def act(record: dict[str, Any], action: str, form: dict[str, Any]) -> dict[str, Any]:
    if action != "repack":
        raise ValueError("未知操作")
    raw_budget = form.get("budget_tokens", form.get("note", record["result"].get("budget", 0)))
    budget = _int(raw_budget, "预算", 1, _MAX_BUDGET)
    candidates = [
        {key: value for key, value in item.items() if key in {"id", "text", "priority", "tokens"}}
        for item in [*record["result"].get("selected", []), *record["result"].get("excluded", [])]
    ]
    selected, excluded, used = _pack(candidates, budget)
    result = _result(str(record["result"].get("query", "")), budget, selected, excluded, used)
    result["status"] = "repacked"
    result["summary"] = f"{result['query']}: {used}/{budget} tokens, {len(selected)} 条入选（已重装配）"
    return result


def save_memo(record: dict[str, Any], form: dict[str, Any]) -> dict[str, Any]:
    memo = str(form.get("memo", "")).strip()
    if len(memo) > 500:
        raise ValueError("备注不能超过 500 个字符")
    result = dict(record["result"])
    result["memo"] = memo
    return result


def snapshot(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "query": result.get("query"),
        "budget": result.get("budget"),
        "selected": result.get("selected", []),
        "excluded": result.get("excluded", []),
        "used": result.get("used"),
        "remaining": result.get("remaining"),
        "utilization": result.get("utilization"),
        "status": result.get("status"),
        "checks": result.get("checks", []),
        "resolution": result.get("resolution", {}),
        "memo": result.get("memo", ""),
    }


def pack_context(records: list[dict[str, Any]]) -> dict[str, Any]:
    items = [item for item in records if item.get("kind", KIND) == KIND]
    utilizations = [float(item.get("result", {}).get("utilization") or 0) for item in items]
    statuses: dict[str, int] = {}
    for item in items:
        status = str(item.get("result", {}).get("status", "packed"))
        statuses[status] = statuses.get(status, 0) + 1
    return {
        "total": len(items),
        "statuses": statuses,
        "average_utilization": round(sum(utilizations) / len(utilizations), 4) if utilizations else 0.0,
        "recent": [
            {
                "id": item["id"],
                "query": item.get("result", {}).get("query"),
                "status": item.get("result", {}).get("status"),
                "used": item.get("result", {}).get("used"),
                "budget": item.get("result", {}).get("budget"),
            }
            for item in sorted(items, key=lambda value: str(value.get("created_at", "")), reverse=True)[:5]
        ],
    }


def local_output(capability: str, record: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    result = record["result"]
    selected = result.get("selected", [])
    excluded = result.get("excluded", [])
    context = pack_context(records)
    high_excluded = [item for item in excluded if int(item.get("priority", 0)) >= 4]
    utilization = float(result.get("utilization") or 0)
    if capability == "judge":
        if not selected:
            verdict, risk = "blocked", "high"
        elif high_excluded or utilization > 0.95:
            verdict, risk = "needs_tuning", "medium"
        else:
            verdict, risk = "usable", "low"
        findings = [
            {"qid": item["id"], "finding": f"优先级 {item['priority']} 的候选因预算被舍弃"}
            for item in high_excluded[:5]
        ]
        if utilization > 0.95:
            findings.append({"qid": record["id"], "finding": "预算利用率超过 95%，后续补充容易挤掉高优先级内容"})
        return {
            "verdict": verdict,
            "risk": risk,
            "confidence": 0.8,
            "findings": findings,
            "missing": [],
            "next_action": "优先核对被舍弃的高优先级候选，必要时提高预算或缩短低密度文本",
        }
    if capability == "explain":
        body = (
            f"当前装配 {context['total']} 个包，本包预算 {result.get('budget')} tokens，"
            f"已用 {result.get('used')}，利用率 {round(utilization * 100, 1)}%。"
            f"入选 {len(selected)} 条，舍弃 {len(excluded)} 条。"
        )
        if selected:
            body += " 入选：" + "、".join(f"{item['id']}（优先级 {item['priority']}）" for item in selected[:8]) + "。"
        if excluded:
            body += " 舍弃：" + "、".join(f"{item['id']}（{item.get('reason', '超出预算')}）" for item in excluded[:8]) + "。"
        return {
            "title": "这版上下文为什么这样装配",
            "body": body,
            "citations": [record["id"]],
            "uncertainties": ["候选文本和 token 数是人工输入，未做外部计数校验"],
        }
    if capability == "generate":
        suggestions = [
            {"qid": item["id"], "suggestion": f"若必须保留 {item['id']}，提高预算或把它压缩到 {max(1, int(item['tokens']) // 2)} tokens 以内"}
            for item in high_excluded[:5]
        ]
        if not suggestions:
            suggestions.append({"qid": record["id"], "suggestion": "当前预算已覆盖高优先级候选；可继续补充来源或降低低密度候选的 token"})
        lines = [f"# {result.get('query', '上下文')} 的下一版装配方案", ""]
        for suggestion in suggestions:
            lines.append(f"- [{suggestion['qid']}] {suggestion['suggestion']}")
        return {"title": "下一版上下文装配方案", "body": "\n".join(lines), "suggestions": suggestions, "editable": True}
    raise ValueError("未知模型能力")


TOOL_SPECS = [
    {"name": "list_excluded", "description": "列出当前包因预算被舍弃的候选", "args": {}},
    {"name": "candidate_detail", "description": "读取一条候选的文本、优先级、tokens 与入选状态", "args": {"id": "string"}},
    {"name": "budget_policy", "description": "读取预算、优先级与舍弃规则", "args": {}},
    {"name": "finish", "description": "结束观察并给出结论", "args": {}},
]


def _all_candidates(result: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for entry in result.get("selected", []):
        rows.append({**entry, "selected": True})
    for entry in result.get("excluded", []):
        rows.append({**entry, "selected": False})
    return rows


def run_tool(record: dict[str, Any], tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    args = args or {}
    result = record["result"]
    if tool == "list_excluded":
        return {"tool": tool, "count": len(result.get("excluded", [])), "excluded": result.get("excluded", [])}
    if tool == "candidate_detail":
        candidate_id = str(args.get("id", "")).strip()
        if not candidate_id:
            raise ValueError("candidate_detail 需要候选 ID")
        item = next((entry for entry in _all_candidates(result) if entry.get("id") == candidate_id), None)
        if not item:
            raise ValueError(f"候选不存在：{candidate_id}")
        return {"tool": tool, "candidate": item}
    if tool == "budget_policy":
        return {
            "tool": tool,
            "rules": [
                "总入选 tokens 不得超过预算",
                "先按优先级，再按优先级/token 密度排序",
                "超预算的候选必须进入舍弃列表并说明原因",
                "高优先级候选被舍弃时，必须由人确认是提高预算还是压缩文本",
                "重装配必须保留同一批候选，不静默新增或丢失",
            ],
        }
    if tool == "finish":
        excluded_count = len(result.get("excluded", []))
        return {
            "tool": tool,
            "summary": f"{result.get('used')}/{result.get('budget')} tokens，入选 {len(result.get('selected', []))} 条，舍弃 {excluded_count} 条。",
            "status": "needs_attention" if excluded_count else "healthy",
        }
    raise ValueError(f"未登记的工具：{tool}")


def local_observe(record: dict[str, Any]) -> dict[str, Any]:
    steps = []
    first = run_tool(record, "list_excluded")
    steps.append({"tool": "list_excluded", "args": {}, "result": first, "reason": "先确认舍弃数量"})
    if first["count"]:
        candidate = first["excluded"][0]
        detail = run_tool(record, "candidate_detail", {"id": candidate["id"]})
        steps.append(
            {
                "tool": "candidate_detail",
                "args": {"id": candidate["id"]},
                "result": detail,
                "reason": "读取首个舍弃候选的事实与优先级",
            }
        )
        branch = "excluded"
    else:
        branch = "clean"
    policy = run_tool(record, "budget_policy")
    steps.append({"tool": "budget_policy", "args": {}, "result": policy, "reason": "核对预算规则"})
    finish = run_tool(record, "finish")
    steps.append({"tool": "finish", "args": {}, "result": finish, "reason": "已获得足够信息，结束观察"})
    return {
        "title": "观察结论",
        "branch": branch,
        "summary": finish["summary"],
        "steps": steps,
        "status": finish["status"],
    }


def demo() -> dict[str, Any]:
    created = create(
        {
            "query": "总结投诉",
            "budget_tokens": "80",
            "candidates": "c1 | 退款投诉上升 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 无关广告 | 1 | 50",
        }
    )
    return {"created": created, "action": act({"result": created}, "repack", {"budget_tokens": "60"})}
