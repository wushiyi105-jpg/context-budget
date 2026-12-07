import http.client
import threading
import urllib.parse
from http.server import ThreadingHTTPServer

import pytest

from app import domain, server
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


def create_pack(port):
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
    return headers["Location"].rsplit("/", 1)[-1]


def test_health_landing_and_help(live):
    port, _ = live
    status, _, body = request(port, "GET", "/api/health")
    assert status == 200
    assert b'"schema_version": 3' in body
    status, _, body = request(port, "GET", "/")
    assert status == 200 and b"Context Budget" in body
    assert b"Context Budget 0.2.1" in body
    status, _, body = request(port, "GET", "/help")
    assert status == 200 and "键盘".encode() in body


def test_create_detail_and_export_without_key_leak(live):
    port, _ = live
    rid = create_pack(port)
    status, _, body = request(port, "GET", f"/app/packs/{rid}")
    assert status == 200
    assert "本周投诉".encode() in body
    assert b"c3" in body
    status, headers, body = request(port, "GET", f"/app/packs/{rid}/export")
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    assert b'"key_material_included": false' in body
    assert b"sk-" not in body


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


def test_settings_and_local_ai_flow(live):
    port, store = live
    rid = create_pack(port)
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
    status, headers, body = request(port, "POST", f"/app/packs/{rid}/ai/judge", {})
    assert status == 303, body[:200]
    run_path = headers["Location"]
    status, _, body = request(port, "GET", run_path)
    assert status == 200 and b"judge" in body
    assert len(store.list_runs(rid)) == 1


def test_settings_byok_key_is_never_rendered(live):
    port, store = live
    create_pack(port)
    status, _, body = request(
        port,
        "POST",
        "/app/settings/ai",
        {
            "mode": "byok",
            "base_url": "https://example.invalid/v1",
            "model_name": "synthetic",
            "timeout_seconds": "5",
            "max_output_tokens": "128",
            "daily_limit": "3",
            "api_key": "sk-ui-test-secret",
        },
    )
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
