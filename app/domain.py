from __future__ import annotations

import hashlib
import json
import re
from typing import Any

TITLE = "Context Budget"
TAGLINE = "在明确 token 预算内挑选上下文，并留下为什么选它、为什么舍弃它的依据。"
VERSION = "0.2.2"
KIND = "context_pack"
CORE_CAPABILITY = "pack"

STATUS_LABEL = {
    "packed": "模型已装配",
    "repacked": "模型已重装配",
    "needs_tuning": "待调整",
    "awaiting_model": "待模型装配",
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


def candidate_rows(record: dict[str, Any], budget: Any = None) -> tuple[str, int, list[dict[str, Any]]]:
    """Rebuild the validated candidate set from the stored payload or result."""
    payload = record.get("payload") or {}
    result = record.get("result") or {}
    query = _text(payload.get("query") or result.get("query"), "当前问题", 120)
    raw_budget = payload.get("budget_tokens") if budget is None else budget
    if raw_budget is None or str(raw_budget).strip() == "":
        raw_budget = result.get("budget")
    budget_value = _int(raw_budget, "预算", 1, _MAX_BUDGET)
    raw = payload.get("candidates")
    if raw is None or str(raw).strip() == "":
        rows = result.get("candidates") or [*result.get("selected", []), *result.get("excluded", [])]
        raw = "\n".join(
            f"{item.get('id')} | {item.get('text')} | {item.get('priority')} | {item.get('tokens')}" for item in rows
        )
    return query, budget_value, [_with_density(item) for item in _candidates(raw)]


def draft(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate inputs and create a draft that explicitly waits for a model plan."""
    query = _text(payload.get("query", ""), "当前问题", 120)
    budget = _int(payload.get("budget_tokens", 0), "预算", 1, _MAX_BUDGET)
    candidates = [_with_density(item) for item in _candidates(payload.get("candidates", ""))]
    return {
        "query": query,
        "budget": budget,
        "candidates": candidates,
        "selected": [],
        "excluded": [],
        "used": 0,
        "remaining": budget,
        "utilization": 0.0,
        "status": "awaiting_model",
        "summary": f"{query}: 已校验 {len(candidates)} 条候选，等待模型在 {budget} tokens 内装配",
        "checks": [
            {
                "key": "budget",
                "label": "输入预算已校验",
                "ok": True,
                "detail": f"0/{budget} tokens；模型计划不得超过预算",
            },
            {
                "key": "coverage",
                "label": "等待模型选择",
                "ok": False,
                "detail": "模型尚未返回入选候选",
            },
            {
                "key": "excluded",
                "label": "等待舍弃理由",
                "ok": False,
                "detail": "每个未入选候选都需要模型给出理由",
            },
        ],
        "resolution": {},
        "memo": "",
        "model_pack": {},
    }


def _plan_ids(value: Any, label: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{label}必须是数组")
    ids: list[str] = []
    for item in value:
        ids.append(_candidate_id(item))
    if len(ids) != len(set(ids)):
        raise ValueError(f"{label}存在重复候选")
    return ids


def validate_plan(draft_result: dict[str, Any], plan: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a model-selected pack against the hard budget and candidate set."""
    if not isinstance(plan, dict):
        raise ValueError("模型装配计划必须是 JSON 对象")
    query = str(draft_result.get("query", ""))
    budget = int(draft_result.get("budget", 0))
    candidates = {str(item["id"]): _with_density(item) for item in (draft_result.get("candidates") or [])}
    if not candidates:
        raise ValueError("草稿缺少候选，无法校验模型装配计划")
    selected_ids = _plan_ids(plan.get("selected"), "模型 selected")
    if not selected_ids:
        raise ValueError("模型至少需要选择一条上下文")
    unknown = [rid for rid in selected_ids if rid not in candidates]
    if unknown:
        raise ValueError(f"模型选择了不存在的候选：{', '.join(unknown[:5])}")

    raw_excluded = plan.get("excluded")
    if not isinstance(raw_excluded, list):
        raise ValueError("模型 excluded 必须是数组")
    excluded_reasons: dict[str, str] = {}
    for entry in raw_excluded:
        if not isinstance(entry, dict):
            raise ValueError("模型 excluded 的每一项必须是对象")
        rid = _candidate_id(entry.get("id"))
        if rid in excluded_reasons:
            raise ValueError(f"模型舍弃列表重复：{rid}")
        if rid not in candidates:
            raise ValueError(f"模型舍弃了不存在的候选：{rid}")
        if rid in selected_ids:
            raise ValueError(f"候选同时被选择和舍弃：{rid}")
        excluded_reasons[rid] = _text(entry.get("reason"), f"候选 {rid} 的舍弃理由", 200)

    missing = [rid for rid in candidates if rid not in selected_ids and rid not in excluded_reasons]
    if missing:
        raise ValueError(f"模型没有为这些候选给出取舍：{', '.join(missing[:5])}")

    selected = [dict(candidates[rid]) for rid in selected_ids]
    excluded = [{**candidates[rid], "reason": excluded_reasons[rid]} for rid in excluded_reasons]
    used = sum(int(item["tokens"]) for item in selected)
    if used > budget:
        raise ValueError(f"模型选择的 tokens 为 {used}，超过预算 {budget}")
    utilization = round(used / budget, 4) if budget else 0.0
    summary = str(plan.get("summary") or "").strip()
    if len(summary) > 300:
        raise ValueError("模型摘要不能超过 300 个字符")
    try:
        confidence = float(plan.get("confidence", 0.5))
    except (TypeError, ValueError) as exc:
        raise ValueError("模型置信度必须是 0 到 1 的数字") from exc
    if not 0 <= confidence <= 1:
        raise ValueError("模型置信度必须在 0 到 1 之间")
    if not summary:
        summary = f"{query}: 模型选择 {len(selected)} 条，舍弃 {len(excluded)} 条，使用 {used}/{budget} tokens"

    checks = [
        {"key": "budget", "label": "预算未超", "ok": True, "detail": f"{used}/{budget} tokens"},
        {"key": "coverage", "label": "至少一条入选", "ok": True, "detail": f"{len(selected)} 条入选"},
        {
            "key": "excluded",
            "label": "舍弃有记录",
            "ok": True,
            "detail": f"{len(excluded)} 条舍弃" if excluded else "无舍弃",
        },
        {
            "key": "model_plan",
            "label": "模型计划已校验",
            "ok": True,
            "detail": f"{len(selected)} 条入选 / {len(excluded)} 条舍弃",
        },
    ]
    clean_plan = {
        "selected": selected_ids,
        "excluded": [{"id": rid, "reason": reason} for rid, reason in excluded_reasons.items()],
        "summary": summary,
        "confidence": round(confidence, 4),
    }
    result = {
        "query": query,
        "budget": budget,
        "candidates": list(candidates.values()),
        "selected": selected,
        "excluded": excluded,
        "used": used,
        "remaining": budget - used,
        "utilization": utilization,
        "status": "packed",
        "summary": summary,
        "checks": checks,
        "resolution": {},
        "memo": str(draft_result.get("memo", "")),
        "model_pack": {},
        "plan_digest": digest(clean_plan),
    }
    return result, clean_plan


def redraft(record: dict[str, Any], budget: Any = None) -> dict[str, Any]:
    """Build a draft with a new budget without mutating the official record."""
    query, budget_value, candidates = candidate_rows(record, budget)
    draft_result = draft(
        {
            "query": query,
            "budget_tokens": budget_value,
            "candidates": "\n".join(
                f"{item['id']} | {item['text']} | {item['priority']} | {item['tokens']}" for item in candidates
            ),
        }
    )
    draft_result["memo"] = str((record.get("result") or {}).get("memo", ""))
    return draft_result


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
        "candidates": result.get("candidates", []),
        "selected": result.get("selected", []),
        "excluded": result.get("excluded", []),
        "used": result.get("used"),
        "remaining": result.get("remaining"),
        "utilization": result.get("utilization"),
        "status": result.get("status"),
        "summary": result.get("summary"),
        "checks": result.get("checks", []),
        "resolution": result.get("resolution", {}),
        "memo": result.get("memo", ""),
        "model_pack": result.get("model_pack", {}),
        "plan_digest": result.get("plan_digest", ""),
    }


def pack_context(records: list[dict[str, Any]]) -> dict[str, Any]:
    items = [item for item in records if item.get("kind", KIND) == KIND]
    utilizations = [
        float(item.get("result", {}).get("utilization") or 0)
        for item in items
        if item.get("result", {}).get("status") in {"packed", "repacked"}
    ]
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
                "模型必须为每个候选给出入选或舍弃，且理由不得为空",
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


def demo() -> dict[str, Any]:
    return {
        "draft": draft(
            {
                "query": "总结投诉",
                "budget_tokens": "80",
                "candidates": "c1 | 退款投诉上升 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 无关广告 | 1 | 50",
            }
        ),
        "model_required": "正式装配需要配置 BYOK 模型并由用户预览确认；本地规则只做输入校验，不产生正式上下文包。",
    }
