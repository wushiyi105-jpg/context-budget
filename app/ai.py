"""Model-driven core packing plus four BYOK review capabilities."""
from __future__ import annotations

import json
from typing import Any

from app import domain, model
from app.store import Store

PACK_SYSTEM = """你是 Context Budget 的上下文装配器。你必须只输出一个 JSON 对象，不要 Markdown。
格式：
{"selected":["候选id"],"excluded":[{"id":"候选id","reason":"为什么舍弃"}],"summary":"装配摘要","confidence":0.0}
硬约束：
1. 只能使用给定候选的 id，不得编造候选、token 或工具结果。
2. selected 中所有候选的 tokens 总和不得超过 budget。
3. 每个候选必须恰好出现在 selected 或 excluded 之一。
4. excluded 的每一条都必须写非空 reason。
5. 至少选一条候选；如果所有候选的 tokens 都超过预算，不要编造或强行超预算，按失败处理并提示人提高预算。
6. summary 要说明这版取舍如何服务当前问题，不超过 300 字。"""

REVIEW_SYSTEM = """你是 Context Budget 的上下文审阅助手。只基于给定上下文包作答，不得编造候选、token 或工具结果。
输出简洁、可核对的中文正文；指出取舍、预算风险和信息缺口。不要输出 Markdown 表格。"""

OBSERVE_SYSTEM = """你是 Context Budget 的观察助手。你只能依据给定上下文包和工具结果作答，不得编造候选或工具结果。
需要工具时只输出 JSON：{"action":"工具名","args":{},"reason":"为什么这一步取决于上一条工具结果"}。
可用工具：list_excluded、candidate_detail、budget_policy、finish。
最终必须调用 finish；在 finish 之前最多再调用两个工具。只输出一个 JSON 对象，不要 Markdown。"""


def _context(store: Store, record: dict[str, Any], records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = records if records is not None else store.list(kind=domain.KIND, limit=500)
    return {"record": domain.snapshot(record["result"]), "context": domain.pack_context(rows)}


def _pack_payload(store: Store, record: dict[str, Any], budget: Any = None) -> dict[str, Any]:
    draft_result = domain.redraft(record, budget)
    return {
        "capability": domain.CORE_CAPABILITY,
        "draft": domain.snapshot(draft_result),
        "context": domain.pack_context(store.list(kind=domain.KIND, limit=500)),
        "rules": {
            "budget": draft_result["budget"],
            "candidate_count": len(draft_result["candidates"]),
            "max_excluded_reason_chars": 200,
        },
    }


def _messages(
    record: dict[str, Any],
    capability: str,
    store: Store,
    history: list[dict[str, Any]] | None = None,
    records: list[dict[str, Any]] | None = None,
    budget: Any = None,
) -> list[dict[str, str]]:
    if capability == domain.CORE_CAPABILITY:
        system = PACK_SYSTEM
        payload = _pack_payload(store, record, budget)
    elif capability == "observe":
        system = OBSERVE_SYSTEM
        payload = _context(store, record, records)
        payload.update({"capability": capability, "history": history or [], "tool_specs": domain.TOOL_SPECS})
    else:
        system = REVIEW_SYSTEM
        payload = _context(store, record, records)
        payload.update({"capability": capability, "history": history or []})
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _messages_from_pending(pending: dict[str, Any], history: list[dict[str, Any]]) -> list[dict[str, str]]:
    messages = pending["messages"]
    if not isinstance(messages, list) or len(messages) < 2:
        raise ValueError("确认单消息快照损坏")
    payload = json.loads(messages[1]["content"])
    if not isinstance(payload, dict):
        raise ValueError("确认单消息快照不是对象")
    payload["history"] = history
    return [
        {"role": "system", "content": messages[0]["content"]},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _request(
    record: dict[str, Any],
    config: dict[str, Any],
    messages: list[dict[str, str]],
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "messages": messages,
        "base_url": config["base_url"],
        "model": config["model_name"],
        "max_tokens": int(config["max_output_tokens"]),
        "timeout_seconds": int(config["timeout_seconds"]),
        "record_id": record["id"],
        "record_version": record["version"],
        "history": history or [],
    }


def _safe_preview(
    capability: str,
    record: dict[str, Any],
    settings: dict[str, Any],
    messages: list[dict[str, str]],
    step: int,
) -> dict[str, Any]:
    return {
        "capability": capability,
        "record_id": record["id"],
        "record_version": record["version"],
        "step": step,
        "provider": "byok",
        "base_url": settings["base_url"],
        "model": settings["model_name"],
        "key_fingerprint": settings["key_fingerprint"],
        "config_generation": settings["generation"],
        "max_tokens": int(settings["max_output_tokens"]),
        "timeout_seconds": int(settings["timeout_seconds"]),
        "daily_limit": int(settings["daily_limit"]),
        "message_count": len(messages),
        "messages": messages,
        "note": "确认前不会发起任何外发请求；API Key 不写入浏览器和确认单。",
    }


def _preview(store: Store, record: dict[str, Any], capability: str, budget: Any = None) -> dict[str, Any]:
    snapshot = store.capture(record["id"])
    record = snapshot["record"]
    settings = snapshot["settings"]
    if settings["mode"] != "byok":
        raise ValueError("核心装配与四项模型能力需要 BYOK 模型；本地规则只做输入校验，不产生正式上下文包或模型运行")
    if not settings["has_key"]:
        raise ValueError("BYOK 模式尚未保存 API Key，无法装配；请先在模型设置中完成配置")
    messages = _messages(record, capability, store, records=snapshot["records"], budget=budget)
    request = _request(record, snapshot["config"], messages)
    pending = store.create_pending(
        record_id=record["id"],
        capability=capability,
        payload={"record_version": record["version"], "history": [], "budget": budget},
        messages=messages,
        preview=_safe_preview(capability, record, settings, messages, 0),
        request=request,
        provider="byok",
        model=settings["model_name"],
        snapshot=snapshot,
    )
    return {"mode": "byok", "capability": capability, "pending": pending}


def create_pack(store: Store, form: dict[str, str]) -> dict[str, Any]:
    """Create a validated draft and send the model plan preview for confirmation."""
    draft_result = domain.draft(form)
    settings = store.public_settings()
    if settings["mode"] != "byok" or not settings["has_key"]:
        raise ValueError("新建上下文包需要 BYOK 模型；本地规则只做输入校验，不产生正式上下文包")
    payload = {key: form.get(key, "") for key in ("query", "budget_tokens", "candidates")}
    record = store.save(domain.KIND, payload, draft_result)
    try:
        return _preview(store, record, domain.CORE_CAPABILITY)
    except Exception:
        store.delete_record(record["id"])
        raise


def preview(store: Store, record: dict[str, Any], capability: str, budget: Any = None) -> dict[str, Any]:
    if capability not in {item["key"] for item in domain.CAPABILITIES} and capability != domain.CORE_CAPABILITY:
        raise ValueError("未知模型能力")
    return _preview(store, record, capability, budget)


def _extract_json(text: str) -> dict[str, Any]:
    value = text.strip()
    if value.startswith("```"):
        value = value.strip("`")
        if value.startswith("json"):
            value = value[4:]
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end < start:
        raise ValueError("模型没有返回 JSON 对象")
    try:
        parsed = json.loads(value[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError("模型返回的 JSON 无法解析") from exc
    if not isinstance(parsed, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    return parsed


def _validate_action(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    action = str(payload.get("action", "")).strip()
    if action not in {item["name"] for item in domain.TOOL_SPECS}:
        raise ValueError(f"模型请求了未登记的工具：{action or '(空)'}")
    args = payload.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("工具参数必须是对象")
    reason = str(payload.get("reason", "")).strip()
    return action, args, reason


def _final_from_tool(action: str, tool_result: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "title": "观察结论",
        "summary": tool_result.get("summary", ""),
        "status": tool_result.get("status", ""),
        "steps": history,
        "branch": "excluded" if any(step.get("tool") == "candidate_detail" for step in history) else "clean",
    }


def _pending_record(pending: dict[str, Any]) -> dict[str, Any]:
    snapshot = pending.get("request_snapshot") or {}
    if not isinstance(snapshot, dict) or not snapshot.get("record"):
        raise RuntimeError("确认单记录快照损坏")
    return {"id": pending["record_id"], "version": int(snapshot["version"]), "result": snapshot["record"]}


def _pack_result_builder(
    draft_result: dict[str, Any],
    plan: dict[str, Any],
    config: dict[str, Any],
    base_result: dict[str, Any],
):
    def build(run_id: str) -> dict[str, Any]:
        return {
            **base_result,
            "model_pack": {
                "provider": "byok",
                "model": config["model_name"],
                "run_id": run_id,
                "confidence": plan["confidence"],
                "plan": plan,
                "plan_digest": draft_result["plan_digest"],
            },
        }

    return build


def confirm(store: Store, pending_id: str, record_id: str) -> dict[str, Any]:
    pending = store.claim_pending(pending_id, record_id, include_key=True)
    if pending["status"] == "pending" and pending.get("previous_pending_id"):
        return {"done": False, "pending": pending}
    if pending["status"] != "running":
        raise RuntimeError("确认单状态异常")
    token = pending["claim_token"]
    config = pending["config_snapshot"]
    key = pending.get("_claim_key")
    if not key:
        store.fail_pending(pending_id, token, "领取时未绑定 API Key")
        raise RuntimeError("领取时未绑定 API Key")
    history = list(pending.get("tool_history") or [])
    messages = pending["messages"]
    try:
        response = model.complete(
            base_url=config["base_url"],
            api_key=key,
            model=config["model_name"],
            messages=messages,
            max_tokens=int(config["max_output_tokens"]),
            timeout=float(config["timeout_seconds"]),
        )
    except Exception as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise

    if pending["capability"] == domain.CORE_CAPABILITY:
        try:
            if not response.content.strip():
                raise ValueError("模型返回空装配结果")
            plan = _extract_json(response.content)
            record = _pending_record(pending)
            draft_result = domain.redraft(record, (pending.get("payload") or {}).get("budget"))
            result, clean_plan = domain.validate_plan(draft_result, plan)
            output = {
                "title": "模型装配方案",
                "body": clean_plan["summary"],
                "status": result["status"],
                "plan": clean_plan,
                "plan_digest": result["plan_digest"],
                "selected": clean_plan["selected"],
                "excluded": clean_plan["excluded"],
            }
            run = store.finalize_pending(
                pending_id,
                token,
                record_id,
                input_data={"request": pending["request_json"], "draft": domain.snapshot(draft_result)},
                output=output,
                provider="byok",
                model=config["model_name"],
                latency_ms=response.latency_ms,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                result_builder=_pack_result_builder(draft_result, clean_plan, config, result),
            )
            return {"done": True, "run": run, "record_id": record_id}
        except (ValueError, RuntimeError) as exc:
            store.fail_pending(pending_id, token, str(exc))
            raise

    if pending["capability"] != "observe":
        if not response.content.strip():
            store.fail_pending(pending_id, token, "模型返回空结果")
            raise ValueError("模型返回空结果")
        output = {"title": f"{pending['capability']} 结果", "body": response.content}
        run = store.finalize_pending(
            pending_id,
            token,
            record_id,
            input_data={"request": pending["request_json"]},
            output=output,
            provider="byok",
            model=config["model_name"],
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        return {"done": True, "run": run}

    try:
        payload = _extract_json(response.content)
        action, args, reason = _validate_action(payload)
        record = _pending_record(pending)
        tool_result = domain.run_tool(record, action, args)
    except (ValueError, RuntimeError) as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise
    history.append({"tool": action, "args": args, "reason": reason, "result": tool_result})

    if action == "finish" or len(history) >= 4:
        if action != "finish":
            finish = domain.run_tool(record, "finish", {})
            history.append({"tool": "finish", "args": {}, "reason": "达到工具步数上限，按实际结果收口", "result": finish})
        output = _final_from_tool("finish", history[-1]["result"], history)
        run = store.finalize_pending(
            pending_id,
            token,
            record_id,
            input_data={"request": pending["request_json"], "history": history},
            output=output,
            provider="byok",
            model=config["model_name"],
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        return {"done": True, "run": run}

    next_messages = _messages_from_pending(pending, history)
    record = _pending_record(pending)
    next_request = _request(record, config, next_messages, history)
    nxt = store.advance_pending(
        pending_id,
        token,
        record_id,
        messages=next_messages,
        preview=_safe_preview("observe", record, config, next_messages, len(history)),
        request=next_request,
        provider="byok",
        model=config["model_name"],
    )
    return {"done": False, "pending": nxt}


def cancel(store: Store, pending_id: str) -> None:
    store.cancel_pending(pending_id)
