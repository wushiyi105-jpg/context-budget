"""CI-only browser evidence for Context Budget 0.2.2.

Starts the real HTTP handler with a temporary SQLite database, drives a
synthetic OpenAI-compatible endpoint through the model-driven pack path and the
four BYOK review capabilities, captures desktop/mobile screenshots and writes a
manifest. The local path is asserted to fail without creating records or runs.
No real key, model, customer data or outbound network is used.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import struct
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from app import __version__, server
from app.store import Store


def pack_plan(draft: dict) -> dict:
    query = str(draft.get("query", ""))
    budget = int(draft.get("budget", 0))
    rows = draft.get("candidates") or []
    lookup = {str(row["id"]): int(row["tokens"]) for row in rows}
    if "低预算" in query:
        preferred = ["x1"]
    elif "客服周报" in query:
        preferred = ["k1", "k2"]
    elif budget <= 45:
        preferred = ["c1"]
    else:
        preferred = ["c1", "c2"]
    selected: list[str] = []
    used = 0
    for rid in preferred:
        if rid in lookup and used + lookup[rid] <= budget:
            selected.append(rid)
            used += lookup[rid]
    if not selected and rows:
        smallest = min(rows, key=lambda row: int(row["tokens"]))
        if int(smallest["tokens"]) <= budget:
            selected = [str(smallest["id"])]
    excluded = [
        {
            "id": str(row["id"]),
            "reason": "与当前问题相关性较低，或加入后会超过预算",
        }
        for row in rows
        if str(row["id"]) not in selected
    ]
    return {
        "selected": selected,
        "excluded": excluded,
        "summary": f"合成模型在 {budget} tokens 内选择 {len(selected)} 条，舍弃 {len(excluded)} 条。",
        "confidence": 0.86,
    }


class SyntheticModel(BaseHTTPRequestHandler):
    calls = 0
    requests: list[dict] = []

    def _json(self, content: str) -> None:
        data = json.dumps(
            {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 6},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls += 1
        auth = self.headers.get("Authorization", "")
        type(self).requests.append(
            {
                "path": self.path,
                "model": body.get("model"),
                "authorization_sha256": hashlib.sha256(auth.encode("utf-8")).hexdigest()[:16],
            }
        )
        prompt = json.loads(body["messages"][1]["content"])
        capability = prompt.get("capability")
        if capability == "pack":
            self._json(json.dumps(pack_plan(prompt["draft"]), ensure_ascii=False))
            return
        if capability == "observe":
            history = prompt.get("history", [])
            if not history:
                content = {"action": "list_excluded", "args": {}, "reason": "先确认舍弃数量"}
            elif history[-1]["tool"] == "list_excluded":
                excluded = history[-1]["result"].get("excluded", [])
                if excluded:
                    content = {
                        "action": "candidate_detail",
                        "args": {"id": excluded[0]["id"]},
                        "reason": "按 list_excluded 的实际结果读取首个舍弃候选",
                    }
                else:
                    content = {"action": "budget_policy", "args": {}, "reason": "没有舍弃，核对预算规则"}
            elif history[-1]["tool"] == "candidate_detail":
                content = {"action": "budget_policy", "args": {}, "reason": "候选事实已读取，核对预算规则"}
            else:
                content = {"action": "finish", "args": {}, "reason": "工具结果已足够，结束观察"}
            self._json(json.dumps(content, ensure_ascii=False))
            return
        self._json(
            "合成模型审阅：当前装配的预算与取舍已核对；"
            f"能力={capability}，请人工复核高风险舍弃项。"
        )

    def log_message(self, *args: object) -> None:
        return


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("not a PNG")
    return struct.unpack(">II", data[16:24])


def post(port: int, path: str, data: dict[str, str] | None = None) -> tuple[int, str, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    body = urllib.parse.urlencode(data or {})
    conn.request("POST", path, body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    response = conn.getresponse()
    text = response.read().decode("utf-8")
    result = (response.status, response.getheader("Location") or "", text)
    conn.close()
    return result


def get(port: int, path: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.request("GET", path)
    response = conn.getresponse()
    data = response.read()
    status = response.status
    conn.close()
    return status, data


def save_manifest(manifest: list[dict], target: Path, data: bytes, **extra) -> None:
    pixel_width, pixel_height = png_size(data)
    entry = {
        "file": target.name,
        "viewport": extra.pop("viewport", None),
        "pixels": f"{pixel_width}x{pixel_height}",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    entry.update(extra)
    manifest.append(entry)


def capture(
    page,
    base: str,
    path: str,
    filename: str,
    out: Path,
    width: int,
    manifest: list[dict],
    *,
    check_overflow: bool = True,
) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(base + path, wait_until="networkidle")
    if check_overflow:
        overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
        if overflow:
            raise AssertionError(f"horizontal overflow at {width}px: {path}")
    target = out / filename
    page.screenshot(path=str(target), full_page=True)
    save_manifest(manifest, target, target.read_bytes(), path=path, viewport=f"{width}x900")


def capture_html(
    page,
    base: str,
    html_text: str,
    filename: str,
    out: Path,
    width: int,
    manifest: list[dict],
    *,
    path: str,
    http_status: int,
) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.set_content(html_text.replace("<head>", f'<head><base href="{base}/">', 1), wait_until="load")
    if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2"):
        raise AssertionError(f"horizontal overflow at {width}px: {path}")
    target = out / filename
    page.screenshot(path=str(target), full_page=True)
    save_manifest(
        manifest,
        target,
        target.read_bytes(),
        path=path,
        viewport=f"{width}x900",
        http_status=http_status,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tmp = tempfile.TemporaryDirectory()
    synthetic = ThreadingHTTPServer(("127.0.0.1", 0), SyntheticModel)
    threading.Thread(target=synthetic.serve_forever, daemon=True).start()
    SyntheticModel.calls = 0
    SyntheticModel.requests = []
    store = Store(Path(tmp.name) / "app.db")
    server.STORE = store
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_port
    base = f"http://127.0.0.1:{port}"
    manifest: list[dict] = []
    try:
        def create_pending(data: dict[str, str]) -> tuple[str, str]:
            status, location, body = post(port, "/app/packs/create", data)
            if status != 303:
                raise AssertionError(f"create failed: {status} {body[:300]}")
            pending_id = location.rsplit("/", 1)[-1]
            pending = store.get_pending(pending_id)
            if not pending:
                raise AssertionError("pack pending missing")
            return pending_id, pending["record_id"]

        def confirm(pending_id: str, record_id: str) -> str:
            status, location, body = post(port, f"/app/ai/pending/{pending_id}/confirm", {"record_id": record_id})
            if status != 303:
                raise AssertionError(f"confirm failed: {status} {body[:300]}")
            return location

        def save_ai(mode: str, **extra: str) -> None:
            values = {
                "mode": mode,
                "base_url": f"http://127.0.0.1:{synthetic.server_port}/v1",
                "model_name": extra.pop("model_name", "synthetic-ui-model"),
                "timeout_seconds": "5",
                "max_output_tokens": "256",
                "daily_limit": "30",
            }
            values.update(extra)
            status, _, body = post(port, "/app/settings/ai", values)
            if status != 200:
                raise AssertionError(f"settings failed: {status} {body[:200]}")

        dirty_data = {
            "query": "本周客户投诉摘要",
            "budget_tokens": "80",
            "candidates": "c1 | 退款投诉集中在预售订单 | 5 | 40\n"
            "c2 | 物流延迟集中在华东 | 3 | 30\n"
            "c3 | 赔付口径但超出预算 | 4 | 50",
        }
        clean_data = {
            "query": "客服周报的三个事实",
            "budget_tokens": "100",
            "candidates": "k1 | 退款率下降 2% | 5 | 20\nk2 | 平均响应 4 分钟 | 3 | 20",
        }
        low_data = {
            "query": "低预算实验",
            "budget_tokens": "30",
            "candidates": "x1 | 短句一 | 5 | 10\nx2 | 短句二 | 4 | 10\nx3 | 长段落 | 2 | 40",
        }

        status, _, body = post(
            port,
            "/app/settings/ai",
            {
                "mode": "byok",
                "base_url": f"http://127.0.0.1:{synthetic.server_port}/v1",
                "model_name": "synthetic-ui-model",
                "timeout_seconds": "5",
                "max_output_tokens": "256",
                "daily_limit": "30",
                "api_key": "sk-synthetic-ui",
            },
        )
        if status != 200:
            raise AssertionError(f"byok settings failed: {status} {body[:200]}")

        dirty_pending, dirty = create_pending(dirty_data)

        dirty_record = store.get(dirty)
        if dirty_record["result"]["status"] != "awaiting_model":
            raise AssertionError("dirty pack was not left as a model draft before confirmation")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(device_scale_factor=1, locale="zh-CN")
            capture(page, base, "/", "01-landing-1280.png", out, 1280, manifest)
            capture(page, base, "/app", "02-workbench-1280.png", out, 1280, manifest)
            capture(page, base, "/app/packs/new", "03-new-pack-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/packs/{dirty}", "04-pack-draft-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/pending/{dirty_pending}", "05-pack-pending-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/pending/{dirty_pending}", "06-pack-pending-390.png", out, 390, manifest)
            capture(page, base, "/app/settings/ai", "07-settings-1280.png", out, 1280, manifest)

            location = confirm(dirty_pending, dirty)
            if not location.startswith(f"/app/packs/{dirty}"):
                raise AssertionError(f"pack confirmation redirected to {location}")
            dirty = location.split("?", 1)[0].rsplit("/", 1)[-1]
            packed = store.get(dirty)
            if [item["id"] for item in packed["result"]["selected"]] != ["c1", "c2"]:
                raise AssertionError("dirty pack selection mismatch")
            if [item["id"] for item in packed["result"]["excluded"]] != ["c3"]:
                raise AssertionError("dirty pack exclusion mismatch")
            if not packed["result"]["model_pack"]["run_id"]:
                raise AssertionError("dirty pack did not bind a model run")

            capture(page, base, f"/app/packs/{dirty}", "08-pack-packed-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/packs/{dirty}", "09-pack-packed-768.png", out, 768, manifest)
            capture(page, base, f"/app/packs/{dirty}", "10-pack-packed-390.png", out, 390, manifest)
            capture(page, base, f"/app/packs/{dirty}", "11-pack-packed-360.png", out, 360, manifest)
            capture(page, base, f"/app/ai/runs/{packed['result']['model_pack']['run_id']}", "12-pack-run-1280.png", out, 1280, manifest)

            clean_pending, clean = create_pending(clean_data)
            confirm(clean_pending, clean)
            clean_record = store.get(clean)
            if clean_record["result"]["status"] != "packed":
                raise AssertionError("clean pack was not model-packed")
            if [item["id"] for item in clean_record["result"]["selected"]] != ["k1", "k2"]:
                raise AssertionError("clean pack selection mismatch")
            low_pending, low = create_pending(low_data)
            confirm(low_pending, low)
            low_record = store.get(low)
            if [item["id"] for item in low_record["result"]["selected"]] != ["x1"]:
                raise AssertionError("low-budget pack selection mismatch")

            before_records = len(store.list())
            before_runs = len(store.list_runs())
            status, _, body = post(
                port,
                "/app/settings/ai",
                {
                    "mode": "local",
                    "base_url": "https://api.openai.com/v1",
                    "model_name": "local-rules",
                    "timeout_seconds": "5",
                    "max_output_tokens": "256",
                    "daily_limit": "30",
                },
            )
            if status != 200:
                raise AssertionError("local settings failed")
            status, _, local_body = post(port, f"/app/packs/{dirty}/ai/judge", {})
            if status != 400:
                raise AssertionError(f"local judge was not refused: {status}")
            local_refused = {
                "status": status,
                "records_before": before_records,
                "records_after": len(store.list()),
                "runs_before": before_runs,
                "runs_after": len(store.list_runs()),
                "message_present": "BYOK" in local_body,
            }
            capture_html(
                page,
                base,
                local_body,
                "13-local-refused-1280.png",
                out,
                1280,
                manifest,
                path=f"/app/packs/{dirty}/ai/judge",
                http_status=status,
            )
            save_ai("byok", model_name="synthetic-ui-model")

            # Repack the same candidate set with a smaller budget; the model must decide again.
            status, location, body = post(port, f"/app/packs/{dirty}/act", {"budget_tokens": "40"})
            if status != 303:
                raise AssertionError(f"repack preview failed: {status} {body[:200]}")
            repack_pending = location.rsplit("/", 1)[-1]
            capture(page, base, f"/app/ai/pending/{repack_pending}", "14-repack-pending-1280.png", out, 1280, manifest)
            confirm(repack_pending, dirty)
            repacked = store.get(dirty)
            if repacked["result"]["budget"] != 40 or [item["id"] for item in repacked["result"]["selected"]] != ["c1"]:
                raise AssertionError("repack did not apply the model-selected plan")
            capture(page, base, f"/app/packs/{dirty}", "15-repacked-detail-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/runs/{repacked['result']['model_pack']['run_id']}", "16-repack-run-1280.png", out, 1280, manifest)

            runs = {}
            for capability in ("judge", "explain", "generate"):
                status, location, body = post(port, f"/app/packs/{dirty}/ai/{capability}", {})
                if status != 303:
                    raise AssertionError(f"{capability} preview failed: {status} {body[:200]}")
                pending_id = location.rsplit("/", 1)[-1]
                final = confirm(pending_id, dirty)
                runs[capability] = final.rsplit("/", 1)[-1]
            capture(page, base, f"/app/ai/runs/{runs['judge']}", "17-judge-run-1280.png", out, 1280, manifest)

            status, location, body = post(port, f"/app/packs/{dirty}/ai/observe", {})
            if status != 303:
                raise AssertionError(f"observe preview failed: {status} {body[:200]}")
            pending_one = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{pending_one}/confirm", {"record_id": dirty})
            if status != 303:
                raise AssertionError(f"observe first step failed: {status} {body[:200]}")
            pending_two = location.rsplit("/", 1)[-1]
            calls_after_first = SyntheticModel.calls
            status, location, _ = post(port, f"/app/ai/pending/{pending_one}/recover", {})
            if status != 303 or location != f"/app/ai/pending/{pending_two}":
                raise AssertionError("completed step did not recover to the same next pending")
            if SyntheticModel.calls != calls_after_first:
                raise AssertionError("recovering a completed step sent another model request")
            recovery = {
                "from_pending": pending_one,
                "to_pending": pending_two,
                "model_calls_before": calls_after_first,
                "model_calls_after": SyntheticModel.calls,
            }
            capture(page, base, f"/app/ai/pending/{pending_two}", "18-observe-pending-1280.png", out, 1280, manifest)
            status, location, body = post(port, f"/app/ai/pending/{pending_two}/confirm", {"record_id": dirty})
            if status != 303:
                raise AssertionError(f"observe second step failed: {status} {body[:200]}")
            pending_three = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{pending_three}/confirm", {"record_id": dirty})
            if status != 303:
                raise AssertionError(f"observe third step failed: {status} {body[:200]}")
            pending_four = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{pending_four}/confirm", {"record_id": dirty})
            if status != 303:
                raise AssertionError(f"observe finish failed: {status} {body[:200]}")
            runs["observe"] = location.rsplit("/", 1)[-1]
            dirty_steps = [step["tool"] for step in store.get_run(runs["observe"])["output"]["steps"]]
            if dirty_steps != ["list_excluded", "candidate_detail", "budget_policy", "finish"]:
                raise AssertionError(f"unexpected dirty branch: {dirty_steps}")

            status, location, body = post(port, f"/app/packs/{clean}/ai/observe", {})
            if status != 303:
                raise AssertionError("clean observe preview failed")
            clean_pending_one = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{clean_pending_one}/confirm", {"record_id": clean})
            if status != 303:
                raise AssertionError(f"clean observe first step failed: {status} {body[:200]}")
            clean_pending_two = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{clean_pending_two}/confirm", {"record_id": clean})
            if status != 303:
                raise AssertionError(f"clean observe second step failed: {status} {body[:200]}")
            clean_pending_three = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{clean_pending_three}/confirm", {"record_id": clean})
            if status != 303:
                raise AssertionError(f"clean observe finish failed: {status} {body[:200]}")
            runs["observe_clean"] = location.rsplit("/", 1)[-1]
            clean_steps = [step["tool"] for step in store.get_run(runs["observe_clean"])["output"]["steps"]]
            if clean_steps != ["list_excluded", "budget_policy", "finish"]:
                raise AssertionError(f"unexpected clean branch: {clean_steps}")

            capture(page, base, "/app/ai", "19-ai-audit-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/runs/{runs['observe']}", "20-observe-run-1280.png", out, 1280, manifest)
            capture(page, base, "/app/packs", "21-packs-list-1280.png", out, 1280, manifest)
            capture(page, base, "/app", "22-workbench-390.png", out, 390, manifest)
            capture(page, base, "/app/packs/new", "23-new-pack-390.png", out, 390, manifest)
            capture(
                page,
                base,
                f"/app/packs/{dirty}/export?inline=1",
                "24-export-390.png",
                out,
                390,
                manifest,
                check_overflow=False,
            )

            page.set_viewport_size({"width": 1280, "height": 900})
            page.goto(base + "/app/packs/new", wait_until="networkidle")
            page.locator('input[name="query"]').focus()
            page.keyboard.type("键盘录入的上下文包")
            page.locator('input[name="budget_tokens"]').focus()
            page.keyboard.press("Control+A")
            page.keyboard.type("60")
            page.locator('textarea[name="candidates"]').focus()
            page.keyboard.type("k1 | 键盘输入 | 5 | 20")
            page.locator('input[name="query"]').focus()
            keyboard_target = out / "25-keyboard-form-1280.png"
            page.screenshot(path=str(keyboard_target), full_page=True)
            save_manifest(
                manifest,
                keyboard_target,
                keyboard_target.read_bytes(),
                path="/app/packs/new",
                viewport="1280x900",
                keyboard_focus=True,
            )
            page.locator('button[type="submit"]').focus()
            page.keyboard.press("Enter")
            page.wait_for_url(re.compile(r"/app/ai/pending/[a-f0-9]{12}$"), timeout=15000)
            keyboard_pending = page.url.rsplit("/", 1)[-1]
            keyboard_meta = store.get_pending(keyboard_pending)
            keyboard_run = keyboard_meta["record_id"]
            confirm(keyboard_pending, keyboard_run)
            capture(page, base, f"/app/packs/{keyboard_run}", "26-keyboard-packed-1280.png", out, 1280, manifest)

            status, location, body = post(port, f"/app/packs/{dirty}/ai/judge", {})
            if status != 303:
                raise AssertionError(f"drift preview failed: {status} {body[:200]}")
            drift_pending = location.rsplit("/", 1)[-1]
            capture(page, base, f"/app/ai/pending/{drift_pending}", "27-pending-frozen-target-1280.png", out, 1280, manifest)
            calls_before_drift = SyntheticModel.calls
            status, _, body = post(
                port,
                "/app/settings/ai",
                {
                    "mode": "byok",
                    "base_url": f"http://127.0.0.1:{synthetic.server_port}/v1",
                    "model_name": "synthetic-drift-model",
                    "timeout_seconds": "5",
                    "max_output_tokens": "256",
                    "daily_limit": "30",
                },
            )
            if status != 200:
                raise AssertionError(f"drift settings change failed: {status} {body[:200]}")
            status, _, body = post(port, f"/app/ai/pending/{drift_pending}/confirm", {"record_id": dirty})
            if status != 409:
                raise AssertionError(f"drift confirmation was not blocked: {status} {body[:200]}")
            if SyntheticModel.calls != calls_before_drift:
                raise AssertionError("drift-blocked confirmation sent a model request")
            drift_record = store.get_pending(drift_pending)
            if not drift_record or drift_record["status"] != "error":
                raise AssertionError("drift confirmation did not become an error state")
            capture(page, base, f"/app/ai/pending/{drift_pending}", "28-drift-blocked-1280.png", out, 1280, manifest)
            browser.close()

        status, data = get(port, f"/app/packs/{dirty}/export")
        if status != 200:
            raise AssertionError("export failed")
        export = out / "context-budget-export.json"
        export.write_bytes(data)
        exported = json.loads(data)
        if "sk-" in data.decode("utf-8", errors="ignore"):
            raise AssertionError("export leaked a key-like string")
        if not exported.get("model_packed"):
            raise AssertionError("export did not mark model_packed")
        if not exported.get("model_pack", {}).get("run_id"):
            raise AssertionError("export did not bind a model run")
        manifest.append(
            {
                "file": export.name,
                "path": f"/app/packs/{dirty}/export",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "record_id": dirty,
                "record_version": exported["exported_record"]["version"],
                "model_packed": exported["model_packed"],
            }
        )
        report = {
            "product": "Context Budget",
            "version": __version__,
            "record_id": dirty,
            "clean_record_id": clean,
            "low_budget_record_id": low,
            "keyboard_record_id": keyboard_run,
            "runs": runs,
            "recovery": recovery,
            "pack_core": {
                "dirty_selected": [item["id"] for item in repacked["result"]["selected"]],
                "dirty_budget": repacked["result"]["budget"],
                "dirty_excluded": [item["id"] for item in repacked["result"]["excluded"]],
                "dirty_plan_digest": repacked["result"]["plan_digest"],
                "dirty_model_run": repacked["result"]["model_pack"]["run_id"],
                "initial_budget": 80,
                "initial_selected": ["c1", "c2"],
                "repack_selected": ["c1"],
                "repack_budget": 40,
            },
            "model_plan_changes": {
                "same_candidates": True,
                "initial_budget": 80,
                "initial_selected": ["c1", "c2"],
                "repacked_budget": 40,
                "repacked_selected": ["c1"],
            },
            "local_refused": local_refused,
            "observe_branches": {
                "excluded": {"tools": dirty_steps, "run_id": runs["observe"]},
                "clean": {"tools": clean_steps, "run_id": runs["observe_clean"]},
            },
            "files": manifest,
            "context_scope": "all_context_packs",
            "ui_list_limit": 500,
            "synthetic_model_sent": True,
            "synthetic_model_calls": SyntheticModel.calls,
            "synthetic_http_targets": SyntheticModel.requests,
            "drift_blocked": {
                "pending_id": drift_pending,
                "http_status": 409,
                "pending_status": drift_record["status"],
                "model_calls_before": calls_before_drift,
                "model_calls_after": SyntheticModel.calls,
            },
            "real_model_sent": False,
            "identity_authenticated": False,
            "screen_reader_tested": False,
            "wcag_full_audit": False,
            "horizontal_overflow": False,
            "key_leak": False,
        }
        (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"files": len(manifest), "record_id": dirty}, ensure_ascii=False))
    finally:
        httpd.shutdown()
        httpd.server_close()
        synthetic.shutdown()
        synthetic.server_close()
        server.STORE = None
        tmp.cleanup()


if __name__ == "__main__":
    main()
