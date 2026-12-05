TITLE = "Context Budget"
TAGLINE = "在明确 token 预算内挑选上下文，并留下为什么选它、为什么舍弃它的依据。"
KIND = "context_pack"
FIELDS = [
    {"name": "query", "label": "当前问题", "type": "text", "required": True, "placeholder": "总结本周客户投诉"},
    {"name": "budget_tokens", "label": "预算 tokens", "type": "number", "required": True, "placeholder": "120"},
    {"name": "candidates", "label": "候选（每行：id | 文本 | 优先级1-5 | tokens）", "type": "textarea", "required": True, "placeholder": "c1 | 投诉集中在退款 | 5 | 40"},
]
ACTIONS = [{"value": "repack", "label": "按新预算重新装配"}]


def _candidates(raw):
    rows = []
    for line in str(raw).splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 4:
            raise ValueError("候选格式必须是 id | 文本 | 优先级 | tokens")
        rows.append({"id": parts[0], "text": parts[1], "priority": int(parts[2]), "tokens": int(parts[3])})
    if not rows:
        raise ValueError("至少需要一个候选")
    return rows


def _pack(candidates, budget):
    ranked = sorted(candidates, key=lambda x: (x["priority"], x["priority"] / max(x["tokens"], 1)), reverse=True)
    selected, excluded, used = [], [], 0
    for item in ranked:
        if used + item["tokens"] <= budget:
            selected.append(item)
            used += item["tokens"]
        else:
            excluded.append({**item, "reason": "超出预算"})
    return selected, excluded, used


def create(p, existing=None):
    budget = int(p.get("budget_tokens") or 0)
    if budget <= 0:
        raise ValueError("预算必须大于 0")
    selected, excluded, used = _pack(_candidates(p.get("candidates", "")), budget)
    return {
        "query": p.get("query", ""),
        "budget": budget,
        "selected": selected,
        "excluded": excluded,
        "used": used,
        "status": "packed",
        "summary": f"{p.get('query', '')}: {used}/{budget} tokens, {len(selected)} 条入选",
    }


def act(record, action, form):
    if action != "repack":
        raise ValueError("未知操作")
    try:
        budget = int(form.get("note") or record["result"]["budget"])
    except ValueError:
        raise ValueError("预算必须是整数")
    candidates = record["result"]["selected"] + [{k: v for k, v in x.items() if k != "reason"} for x in record["result"]["excluded"]]
    selected, excluded, used = _pack(candidates, budget)
    result = dict(record["result"])
    result.update({"budget": budget, "selected": selected, "excluded": excluded, "used": used, "status": "repacked"})
    result["summary"] = f"{result['query']}: {used}/{budget} tokens, {len(selected)} 条入选"
    return result


def demo():
    created = create({"query": "总结投诉", "budget_tokens": "80", "candidates": "c1 | 退款投诉上升 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 无关广告 | 1 | 50"})
    return {"created": created, "action": act({"result": created}, "repack", {"note": "60"})}
