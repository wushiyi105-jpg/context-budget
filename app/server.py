import argparse
import html
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import domain
from .store import Store

STORE = None


def esc(value):
    return html.escape(str(value), quote=True)


def render_field(field):
    name = esc(field["name"])
    label = esc(field["label"])
    required = " required" if field.get("required") else ""
    placeholder = esc(field.get("placeholder", ""))
    if field.get("type") == "textarea":
        control = f'<textarea name="{name}" rows="5" placeholder="{placeholder}"{required}></textarea>'
    elif field.get("type") == "select":
        opts = "".join(f'<option value="{esc(o)}">{esc(o)}</option>' for o in field.get("options", []))
        control = f'<select name="{name}"{required}>{opts}</select>'
    else:
        control = f'<input name="{name}" type="{esc(field.get("type", "text"))}" placeholder="{placeholder}"{required}>'
    return f'<label>{label}{control}</label>'


def layout(title, body):
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<style>
body{{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;max-width:980px;margin:32px auto;padding:0 18px;color:#1f2937;background:#f8fafc}}
h1{{font-size:28px;margin-bottom:4px}} .tag{{color:#64748b;margin-bottom:24px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:18px;margin:16px 0;box-shadow:0 4px 14px #0f172a0a}}
label{{display:block;margin:10px 0;font-weight:600}} input,textarea,select{{display:block;width:100%;box-sizing:border-box;margin-top:6px;padding:10px;border:1px solid #cbd5e1;border-radius:8px;font:inherit}}
button{{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:10px 16px;margin:8px 8px 0 0;cursor:pointer}}
button.secondary{{background:#475569}} a{{color:#2563eb}} pre{{white-space:pre-wrap;word-break:break-word;background:#0f172a;color:#e2e8f0;padding:14px;border-radius:10px;overflow:auto}}
.status{{display:inline-block;padding:2px 8px;border-radius:999px;background:#dbeafe;color:#1d4ed8;font-size:12px}}
</style></head><body><h1>{esc(domain.TITLE)}</h1><div class="tag">{esc(domain.TAGLINE)}</div>{body}</body></html>'''


def index_page():
    fields = "".join(render_field(f) for f in domain.FIELDS)
    records = STORE.list(domain.KIND)
    items = "".join(
        f'<li><a href="/record/{esc(r["id"])}">{esc(r["result"].get("summary", r["id"]))}</a> '
        f'<span class="status">{esc(r["result"].get("status", "saved"))}</span></li>'
        for r in records
    ) or "<li>暂无记录</li>"
    return layout(domain.TITLE, f'''
<div class="card"><h2>新建</h2><form method="post" action="/create">{fields}<button type="submit">创建并保存</button></form></div>
<div class="card"><h2>已保存记录</h2><ul>{items}</ul></div>''')


def record_page(record):
    actions = "".join(
        f'<form method="post" action="/record/{esc(record["id"])}/act">'
        f'<input type="hidden" name="action" value="{esc(a["value"])}">'
        f'<label>备注 / 输入<textarea name="note" rows="3"></textarea></label>'
        f'<button type="submit">{esc(a["label"])}</button></form>'
        for a in domain.ACTIONS
    )
    return layout(domain.TITLE, f'''
<div class="card"><a href="/">← 返回</a><h2>记录 {esc(record["id"])}</h2>
<p><span class="status">{esc(record["result"].get("status", "saved"))}</span></p>
<h3>业务对象</h3><pre>{esc(json.dumps(record["payload"], ensure_ascii=False, indent=2))}</pre>
<h3>当前结果</h3><pre>{esc(json.dumps(record["result"], ensure_ascii=False, indent=2))}</pre>
<h3>操作</h3>{actions}</div>''')


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_form(self):
        length = min(int(self.headers.get("Content-Length", "0")), 1_000_000)
        raw = self.rfile.read(length).decode("utf-8")
        return {k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True).items()}

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, index_page())
        if path == "/api/records":
            data = json.dumps(STORE.list(domain.KIND), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        match = re.fullmatch(r"/record/([a-f0-9]+)", path)
        if match:
            record = STORE.get(match.group(1))
            if record:
                return self._send(200, record_page(record))
        return self._send(404, layout("未找到", "<div class=card>记录不存在。</div>"))

    def do_POST(self):
        path = urlparse(self.path).path
        form = self._read_form()
        try:
            if path == "/create":
                result = domain.create(form, existing=STORE.list(domain.KIND))
                STORE.save(domain.KIND, form, result)
                return self._send(303, "")
            match = re.fullmatch(r"/record/([a-f0-9]+)/act", path)
            if match:
                record = STORE.get(match.group(1))
                if not record:
                    raise ValueError("记录不存在")
                action = form.get("action", "")
                result = domain.act(record, action, form)
                STORE.update_result(record["id"], result)
                return self._send(303, "")
        except ValueError as exc:
            return self._send(400, layout(domain.TITLE, f'<div class="card"><p>输入无效：{esc(exc)}</p><a href="/">返回</a></div>'))
        return self._send(404, layout("未找到", "<div class=card>路径不存在。</div>"))

    def log_message(self, fmt, *args):
        return


def main(argv=None):
    global STORE
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)
    STORE = Store(args.db)
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"{domain.TITLE} running at http://127.0.0.1:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
