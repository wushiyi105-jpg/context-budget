"""Four model capabilities: local rules, BYOK preview, confirmation and bounded observation."""
from __future__ import annotations

import json
from typing import Any

from app import domain, model
from app.store import Store

SYSTEM = """你是 Context Budget 的上下文装配审阅助手。你只审阅给定的上下文包，不得编造候选或工具结果。
需要工具时只输出 JSON：{"action":"工具名","args":{},"reason":"为什么这一步取决于上一条工具结果"}。
可用工具：list_excluded、candidate_detail、budget_policy、finish。
最终必须调用 finish；在 finish 之前最多再调用两个工具。只输出一个 JSON 对象，不要 Markdown。"""



def _context(store: Store, record: dict[str, Any]) -> dict[str, Any]:
    records = store.list(kind=domain.KIND, limit=500)
    return {"record": domain.snapshot(record["result"]), "context": domain.pack_context(records)}


def _messages(record: dict[str, Any], capability: str, store: Store, history: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    payload = _context(store, record)
    payload.update({"capability": capability, "history": history or [], "tool_specs": domain.TOOL_SPECS})
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _safe_preview(capability: str, record: dict[str, Any], settings: dict[str, Any], messages: list[dict[str, str]], step: int) -> dict[str, Any]:
    return {
        "capability": capability,
        "record_id": record["id"],
        "record_version": record["version"],
        "step": step,
        "provider": "byok" if settings["mode"] == "byok" else "local",
        "base_url": settings["base_url"],
        "model": settings["model_name"],
        "key_fingerprint": settings["key_fingerprint"],
        "config_generation": settings["generation"],
        "message_count": len(messages),
        "messages": messages,
        "note": "确认前不会发起任何外发请求；API Key 不写入浏览器和确认单。",
    }


def preview(store: Store, record: dict[str, Any], capability: str) -> dict[str, Any]:
    if capability not in {item["key"] for item in domain.CAPABILITIES}:
        raise ValueError("未知模型能力")
    settings = store.settings_snapshot()
    if settings["mode"] == "local":
        output = domain.local_observe(record) if capability == "observe" else domain.local_output(capability, record, store.list(limit=500))
        run = store.save_run(
            record["id"],
            capability,
            _context(store, record),
            output,
            provider="local",
            model="local-rules",
            latency_ms=0,
        )
        return {"mode": "local", "capability": capability, "run": run}
    public = store.public_settings()
    if not public["has_key"]:
        raise ValueError("BYOK 模式尚未保存 API Key")
    if public["daily_limit"] and store.remote_attempts_today() >= public["daily_limit"]:
        raise ValueError("已达到今日 BYOK 调用上限，请明天再试或调整设置")
    messages = _messages(record, capability, store)
    request = {
        "messages": messages,
        "model": settings["model_name"],
        "max_tokens": settings["max_output_tokens"],
        "record_id": record["id"],
        "record_version": record["version"],
        "history": [],
    }
    pending = store.create_pending(
        record_id=record["id"],
        capability=capability,
        payload={"record_version": record["version"], "history": []},
        messages=messages,
        preview=_safe_preview(capability, record, settings, messages, 0),
        request=request,
        provider="byok",
        model=settings["model_name"],
    )
    return {"mode": "byok", "capability": capability, "pending": pending}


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


def confirm(store: Store, pending_id: str, record_id: str) -> dict[str, Any]:
    pending = store.claim_pending(pending_id, record_id)
    if pending["status"] == "pending" and pending.get("previous_pending_id"):
        return {"done": False, "pending": pending}
    if pending["status"] != "running":
        raise RuntimeError("确认单状态异常")
    token = pending["claim_token"]
    record = store.get(record_id)
    if not record:
        store.fail_pending(pending_id, token, "记录不存在")
        raise ValueError("记录不存在")
    public = store.public_settings()
    try:
        key = store.api_key()
    except ValueError as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise
    history = list(pending.get("tool_history") or [])
    messages = pending["messages"]
    try:
        response = model.complete(
            base_url=public["base_url"],
            api_key=key,
            model=public["model_name"],
            messages=messages,
            max_tokens=public["max_output_tokens"],
            timeout=float(public["timeout_seconds"]),
        )
    except Exception as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise
    try:
        store.assert_claim_current(pending_id, token, record_id)
    except RuntimeError as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise

    if pending["capability"] != "observe":
        output = {"title": f"{pending['capability']} 结果", "body": response.content}
        run = store.save_run(
            record_id,
            pending["capability"],
            {"request": pending["request_json"]},
            output,
            provider="byok",
            model=public["model_name"],
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        store.finish_pending(pending_id, token, run["id"])
        return {"done": True, "run": run}

    try:
        payload = _extract_json(response.content)
        action, args, reason = _validate_action(payload)
    except ValueError as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise
    try:
        tool_result = domain.run_tool(record, action, args)
    except ValueError as exc:
        store.fail_pending(pending_id, token, f"工具 {action} 执行失败：{exc}")
        raise ValueError(f"工具 {action} 执行失败：{exc}") from exc
    history.append({"tool": action, "args": args, "reason": reason, "result": tool_result})
    current = store.get(record_id)
    if not current:
        store.fail_pending(pending_id, token, "记录不存在")
        raise ValueError("记录不存在")

    if action == "finish" or len(history) >= 4:
        if action != "finish":
            finish = domain.run_tool(current, "finish", {})
            history.append({"tool": "finish", "args": {}, "reason": "达到工具步数上限，按实际结果收口", "result": finish})
        output = _final_from_tool(action if action == "finish" else "finish", history[-1]["result"], history)
        run = store.save_run(
            record_id,
            "observe",
            {"request": pending["request_json"], "history": history},
            output,
            provider="byok",
            model=public["model_name"],
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        store.finish_pending(pending_id, token, run["id"])
        return {"done": True, "run": run}

    next_messages = _messages(current, "observe", store, history)
    request = {
        "messages": next_messages,
        "model": public["model_name"],
        "max_tokens": public["max_output_tokens"],
        "record_id": record_id,
        "record_version": current["version"],
        "history": history,
    }
    nxt = store.finish_pending_and_create_next(
        pending_id,
        token,
        "",
        messages=next_messages,
        preview=_safe_preview("observe", current, public, next_messages, len(history)),
        request=request,
        provider="byok",
        model=public["model_name"],
    )
    return {"done": False, "pending": nxt}


def cancel(store: Store, pending_id: str) -> None:
    store.cancel_pending(pending_id)
