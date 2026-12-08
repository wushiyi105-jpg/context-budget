import http.client
import json
import threading
import urllib.parse
from http.server import ThreadingHTTPServer

import pytest

from app import ai, domain, server
from app.model import ModelResult
from app.store import Store


def request(port, method, path, data=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {}
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    raw = response.read()
    result = response.status, dict(response.getheaders()), raw
    conn.close()
    return result


@pytest.fixture
def live(tmp_path):
    store = Store(tmp_path / "app.db")
    server.STORE = store
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_port, store
    httpd.shutdown()
    httpd.server_close()
    server.STORE = None


def byok_settings(port):
    status, _, body = request(
        port,
        "POST",
        "/app/settings/ai",
        {
            "mode": "byok",
            "base_url": "https://example.invalid/v1",
            "model_name": "synthetic",
            "timeout_seconds": "5",
            "max_output_tokens": "256",
            "daily_limit": "20",
            "api_key": "sk-ui-test-secret",
        },
    )
    assert status == 200, body[:200]


def seed_pack(store, budget="80", candidates="c1 | 退款投诉 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 广告 | 1 | 50"):
    payload = {"query": "本周投诉", "budget_tokens": budget, "candidates": candidates}
    draft = domain.draft(payload)
    selected, excluded, used = [], [], 0
    for row in draft["candidates"]:
        if used + int(row["tokens"]) <= int(budget):
            selected.append(row["id"])
            used += int(row["tokens"])
        else:
            excluded.append({"id": row["id"], "reason": "超出预算"})
    plan = {"selected": selected, "excluded": excluded, "summary": "测试种子装配", "confidence": 0.7}
    result, _ = domain.validate_plan(draft, plan)
    return store.save(domain.KIND, payload, result)


def test_health_landing_and_help(live):
    port, _ = live
    status, _, body = request(port, "GET", "/api/health")
    assert status == 200
    assert b'"schema_version": 3' in body
    status, _, body = request(port, "GET", "/")
    assert status == 200 and b"Context Budget" in body
    assert b"Context Budget 0.2.2" in body
    status, _, body = request(port, "GET", "/help")
    assert status == 200 and "键盘".encode() in body


def test_create_requires_byok_and_writes_nothing(live):
    port, store = live
    status, _, body = request(
        port,
        "POST",
        "/app/packs/create",
        {
            "query": "本周投诉",
            "budget_tokens": "80",
            "candidates": "c1 | 退款投诉 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 广告 | 1 | 50",
        },
    )
    assert status == 400
    assert "BYOK".encode() in body
    assert store.list(domain.KIND) == []
    assert store.remote_attempts_today() == 0


def test_byok_create_confirm_detail_and_export(live, monkeypatch):
    port, store = live
    byok_settings(port)
    plan = {
        "selected": ["c1", "c2"],
        "excluded": [{"id": "c3", "reason": "广告与当前投诉无关"}],
        "summary": "保留退款与物流事实。",
        "confidence": 0.85,
    }
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: ModelResult(json.dumps(plan), 10, 5, 8))
    status, headers, body = request(
        port,
        "POST",
        "/app/packs/create",
        {
            "query": "本周投诉",
            "budget_tokens": "80",
            "candidates": "c1 | 退款投诉 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 广告 | 1 | 50",
        },
    )
    assert status == 303, body[:200]
    pending_path = headers["Location"]
    pending_id = pending_path.rsplit("/", 1)[-1]
    pending = store.get_pending(pending_id)
    rid = pending["record_id"]
    status, headers, body = request(port, "POST", f"/app/ai/pending/{pending_id}/confirm", {"record_id": rid})
    assert status == 303, body[:200]
    assert headers["Location"].startswith(f"/app/packs/{rid}")
    status, _, body = request(port, "GET", f"/app/packs/{rid}")
    assert status == 200
    assert "本周投诉".encode() in body
    assert b"c3" in body
    assert "模型装配".encode() in body
    status, headers, body = request(port, "GET", f"/app/packs/{rid}/export")
    assert status == 200
    exported = json.loads(body)
    assert exported["model_packed"] is True
    assert exported["model_pack"]["run_id"]
    assert exported["model_pack"]["plan"]["selected"] == ["c1", "c2"]
    assert exported["key_material_included"] is False
    assert b"sk-" not in body


def test_invalid_pack_plan_returns_409_and_keeps_draft(live, monkeypatch):
    port, store = live
    byok_settings(port)
    bad = {"selected": ["c1", "c2", "c3"], "excluded": [], "summary": "全部选", "confidence": 0.4}
    monkeypatch.setattr(ai.model, "complete", lambda **kwargs: ModelResult(json.dumps(bad), 10, 5, 8))
    status, headers, body = request(
        port,
        "POST",
        "/app/packs/create",
        {
            "query": "本周投诉",
            "budget_tokens": "80",
            "candidates": "c1 | 退款投诉 | 5 | 40\nc2 | 物流延迟 | 3 | 30\nc3 | 广告 | 1 | 50",
        },
    )
    assert status == 303
    pending_id = headers["Location"].rsplit("/", 1)[-1]
    pending = store.get_pending(pending_id)
    rid = pending["record_id"]
    status, _, body = request(port, "POST", f"/app/ai/pending/{pending_id}/confirm", {"record_id": rid})
    assert status == 409
    assert "超过预算".encode() in body
    assert store.get(rid)["result"]["status"] == "awaiting_model"
    assert store.list_runs(rid) == []


def test_form_validation_returns_400(live):
    port, _ = live
    status, _, body = request(
        port,
        "POST",
        "/app/packs/create",
        {"query": "x", "budget_tokens": "10", "candidates": "bad"},
    )
    assert status == 400
    assert "候选格式".encode() in body


def test_local_ai_flow_is_refused(live):
    port, store = live
    rid = seed_pack(store)["id"]
    status, _, body = request(
        port,
        "POST",
        "/app/settings/ai",
        {
            "mode": "local",
            "base_url": "https://example.invalid/v1",
            "model_name": "local-rules",
            "timeout_seconds": "5",
            "max_output_tokens": "128",
            "daily_limit": "3",
        },
    )
    assert status == 200 and "设置已保存".encode() in body
    status, _, body = request(port, "POST", f"/app/packs/{rid}/ai/judge", {})
    assert status == 400
    assert "BYOK".encode() in body
    assert store.list_runs(rid) == []


def test_settings_byok_key_is_never_rendered(live):
    port, store = live
    byok_settings(port)
    status, _, body = request(port, "GET", "/app/settings/ai")
    assert status == 200
    assert b"sk-ui-test-secret" not in body
    settings = store.public_settings()
    assert settings["has_key"] is True
    assert settings["key_fingerprint"]


def test_404_and_bad_record(live):
    port, _ = live
    status, _, body = request(port, "GET", "/app/packs/notfound")
    assert status == 404
    assert "不存在".encode() in body
    status, _, body = request(port, "GET", "/app/packs/create/export")
    assert status == 404


def test_ui_contains_responsive_and_keyboard_rules(live):
    port, _ = live
    _, _, body = request(port, "GET", "/")
    text = body.decode("utf-8")
    assert "@media(max-width:950px)" in text
    assert "@media(max-width:680px)" in text
    assert "@media(max-width:380px)" in text
    assert "focus-visible" in text
    assert "outline:3px" in text
    assert "aria-label=\"主导航\"" in text


def test_workbench_empty(live):
    port, _ = live
    status, _, body = request(port, "GET", "/app")
    assert status == 200
    assert "还没有上下文包".encode() in body
    assert domain.KIND.encode() not in body
