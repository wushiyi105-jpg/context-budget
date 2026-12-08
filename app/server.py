from __future__ import annotations

import json
import os
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from app import __version__, ai, domain, migrations, ui
from app.store import Store

STORE: Store | None = None
MAX_BODY = 1_048_576


def _default_db() -> Path:
    return Path(os.environ.get("CONTEXT_BUDGET_DB", "data/context-budget.db"))


def get_store() -> Store:
    global STORE
    if STORE is None:
        STORE = Store(_default_db())
    return STORE


def _form(raw: bytes) -> dict[str, str]:
    if len(raw) > MAX_BODY:
        raise ValueError("表单超过 1 MiB 上限")
    parsed = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}


def _redirect(location: str) -> tuple[int, dict[str, str], bytes]:
    # HTTP headers are latin-1; percent-encode non-ASCII query text before sending.
    safe_location = urllib.parse.quote(location, safe="/:?&=#%")
    return HTTPStatus.SEE_OTHER, {"Location": safe_location}, b""


def _html(status: int, text: str) -> tuple[int, dict[str, str], bytes]:
    return status, {"Content-Type": "text/html; charset=utf-8"}, text.encode("utf-8")


def _json(status: int, value: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
    return status, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(value, ensure_ascii=False).encode("utf-8")


def _record_or_404(store: Store, rid: str) -> dict[str, Any]:
    record = store.get(rid)
    if not record or record.get("kind") != domain.KIND:
        raise LookupError("上下文包不存在")
    return record


def export_payload(store: Store, record: dict[str, Any]) -> dict[str, Any]:
    return {
        "product": domain.TITLE,
        "version": domain.VERSION,
        "exported_record": {
            "id": record["id"],
            "version": record["version"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "payload": record["payload"],
            "result": record["result"],
        },
        "context": domain.pack_context(store.list(kind=domain.KIND, limit=500)),
        "model_packed": bool((record["result"].get("model_pack") or {}).get("run_id")),
        "model_pack": record["result"].get("model_pack") or {},
        "plan_digest": record["result"].get("plan_digest", ""),
        "candidates_digest": domain.digest(record["result"].get("candidates", [])),
        "runs": [
            {
                "id": run["id"],
                "capability": run["capability"],
                "provider": run["provider"],
                "model": run["model"],
                "output": run["output"],
                "created_at": run["created_at"],
            }
            for run in store.list_runs(record["id"], limit=200)
        ],
        "key_material_included": False,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = f"ContextBudget/{__version__}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        try:
            status, headers, body = self.route_get()
        except LookupError as exc:
            status, headers, body = _html(404, ui.page_empty(str(exc)))
        except Exception as exc:  # keep the server fail-visible without leaking internals
            status, headers, body = _html(500, ui.page_empty(f"服务异常：{exc}"))
        self._send(status, headers, body)

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > MAX_BODY:
                raise ValueError("请求体超过 1 MiB 上限")
            raw = self.rfile.read(length)
            status, headers, body = self.route_post(_form(raw))
        except LookupError as exc:
            status, headers, body = _html(404, ui.page_empty(str(exc)))
        except Exception as exc:
            status, headers, body = _html(500, ui.page_empty(f"服务异常：{exc}"))
        self._send(status, headers, body)

    def route_get(self) -> tuple[int, dict[str, str], bytes]:
        store = get_store()
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)
        if path == "/":
            return _html(200, ui.page_landing(domain.pack_context(store.list(kind=domain.KIND, limit=500))))
        if path == "/api/health":
            return _json(
                200,
                {
                    "status": "ok",
                    "product": domain.TITLE,
                    "version": domain.VERSION,
                    "schema_version": migrations.LATEST,
                    "records": len(store.list(kind=domain.KIND, limit=500)),
                },
            )
        if path == "/app":
            records = store.list(kind=domain.KIND, limit=500)
            return _html(
                200,
                ui.page_workbench(
                    domain.pack_context(records),
                    store.list_runs(limit=100),
                    store.list_pending(status="pending"),
                ),
            )
        if path == "/app/packs":
            q = (query.get("q") or [""])[0].strip().lower()
            records = store.list(kind=domain.KIND, limit=500)
            if q:
                records = [item for item in records if q in str(item["result"].get("query", "")).lower()]
            return _html(200, ui.page_packs(records, q))
        if path == "/app/packs/new":
            return _html(200, ui.page_new())
        if path == "/app/ai":
            record_id = (query.get("record_id") or [None])[0]
            return _html(200, ui.page_ai(store.list_runs(record_id=record_id, limit=200)))
        if path == "/app/settings/ai":
            settings = store.public_settings()
            settings["remote_attempts_today"] = store.remote_attempts_today()
            return _html(200, ui.page_settings(settings))
        if path == "/help":
            return _html(200, ui.page_help())
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[:2] == ["app", "packs"]:
            record = _record_or_404(store, parts[2])
            return _html(
                200,
                ui.page_detail(
                    record,
                    store.list_runs(record["id"], limit=100),
                    store.list_pending(record["id"], status="pending"),
                    (query.get("message") or [""])[0],
                ),
            )
        if len(parts) == 4 and parts[:2] == ["app", "packs"] and parts[3] == "export":
            record = _record_or_404(store, parts[2])
            data = json.dumps(export_payload(store, record), ensure_ascii=False, indent=2).encode("utf-8")
            headers = {"Content-Type": "application/json; charset=utf-8"}
            if not query.get("inline"):
                headers["Content-Disposition"] = f'attachment; filename="context-budget-{record["id"]}.json"'
            return 200, headers, data
        if len(parts) == 4 and parts[:2] == ["app", "ai"] and parts[2] == "runs":
            run = store.get_run(parts[3])
            if not run:
                raise LookupError("AI 运行不存在")
            return _html(200, ui.page_run(run))
        if len(parts) == 4 and parts[:2] == ["app", "ai"] and parts[2] == "pending":
            pending = store.get_pending(parts[3])
            if not pending:
                raise LookupError("确认单不存在")
            record = _record_or_404(store, pending["record_id"])
            return _html(200, ui.page_pending(pending, record))
        raise LookupError("页面不存在")

    def route_post(self, form: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        store = get_store()
        path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
        parts = path.strip("/").split("/")
        if path == "/app/packs/create":
            try:
                outcome = ai.create_pack(store, form)
            except (ValueError, RuntimeError) as exc:
                return _html(400, ui.page_new(str(exc), form))
            return _redirect(f"/app/ai/pending/{outcome['pending']['id']}")
        if len(parts) == 4 and parts[:2] == ["app", "packs"] and parts[3] == "act":
            record = _record_or_404(store, parts[2])
            try:
                outcome = ai.preview(store, record, domain.CORE_CAPABILITY, form.get("budget_tokens"))
            except (ValueError, RuntimeError) as exc:
                return _html(
                    400,
                    ui.page_detail(record, store.list_runs(record["id"]), store.list_pending(record["id"]), str(exc)),
                )
            return _redirect(f"/app/ai/pending/{outcome['pending']['id']}")
        if len(parts) == 4 and parts[:2] == ["app", "packs"] and parts[3] == "memo":
            record = _record_or_404(store, parts[2])
            try:
                result = domain.save_memo(record, form)
                item = store.update_result(record["id"], result, record["version"])
                return _redirect(f"/app/packs/{item['id']}?message=" + urllib.parse.quote("备注已保存，记录版本已提升"))
            except (ValueError, RuntimeError) as exc:
                return _html(
                    400,
                    ui.page_detail(record, store.list_runs(record["id"]), store.list_pending(record["id"]), str(exc)),
                )
        if len(parts) == 5 and parts[:2] == ["app", "packs"] and parts[3] == "ai":
            record = _record_or_404(store, parts[2])
            try:
                outcome = ai.preview(store, record, parts[4])
            except (ValueError, RuntimeError) as exc:
                return _html(
                    400,
                    ui.page_detail(record, store.list_runs(record["id"]), store.list_pending(record["id"]), str(exc)),
                )
            return _redirect(f"/app/ai/pending/{outcome['pending']['id']}")
        if len(parts) == 5 and parts[:2] == ["app", "ai"] and parts[2] == "pending" and parts[4] == "confirm":
            pending = store.get_pending(parts[3])
            if not pending:
                raise LookupError("确认单不存在")
            record = _record_or_404(store, pending["record_id"])
            try:
                outcome = ai.confirm(store, parts[3], record["id"])
            except (ValueError, RuntimeError) as exc:
                pending = store.get_pending(parts[3]) or pending
                return _html(409, ui.page_pending(pending, record, str(exc)))
            if outcome["done"]:
                if outcome.get("record_id"):
                    return _redirect(
                        f"/app/packs/{outcome['record_id']}?message="
                        + urllib.parse.quote("模型装配已校验并写入正式上下文包")
                    )
                return _redirect(f"/app/ai/runs/{outcome['run']['id']}")
            return _redirect(f"/app/ai/pending/{outcome['pending']['id']}")
        if len(parts) == 5 and parts[:2] == ["app", "ai"] and parts[2] == "pending" and parts[4] == "recover":
            try:
                nxt = store.recover_confirmation(parts[3])
            except (ValueError, RuntimeError) as exc:
                pending = store.get_pending(parts[3])
                if not pending:
                    raise LookupError("确认单不存在") from exc
                record = _record_or_404(store, pending["record_id"])
                return _html(409, ui.page_pending(pending, record, str(exc)))
            if nxt:
                return _redirect(f"/app/ai/pending/{nxt['id']}")
            pending = store.get_pending(parts[3])
            if not pending:
                raise LookupError("确认单不存在")
            return _redirect(f"/app/packs/{pending['record_id']}?message=" + urllib.parse.quote("该确认流程已完成"))
        if len(parts) == 5 and parts[:2] == ["app", "ai"] and parts[2] == "pending" and parts[4] == "cancel":
            pending = store.get_pending(parts[3])
            if not pending:
                raise LookupError("确认单不存在")
            store.cancel_pending(parts[3])
            return _redirect(f"/app/packs/{pending['record_id']}?message=" + urllib.parse.quote("已取消该确认单"))
        if path == "/app/settings/ai":
            try:
                store.save_settings(form, api_key=form.get("api_key") or None)
            except ValueError as exc:
                settings = store.public_settings()
                settings["remote_attempts_today"] = store.remote_attempts_today()
                return _html(400, ui.page_settings(settings, error=str(exc)))
            settings = store.public_settings()
            settings["remote_attempts_today"] = store.remote_attempts_today()
            return _html(200, ui.page_settings(settings, message="设置已保存；旧确认单已因配置代际变化失效"))
        raise LookupError("页面不存在")


class Server(ThreadingHTTPServer):
    daemon_threads = True


def serve(host: str = "127.0.0.1", port: int = 8765, db: Path | None = None) -> None:
    global STORE
    STORE = Store(db or _default_db())
    httpd = Server((host, port), Handler)
    print(f"Context Budget {domain.VERSION} · http://{host}:{httpd.server_port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
