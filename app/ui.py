"""Server-rendered, dependency-free multi-page workbench."""
from __future__ import annotations

import html
import json
from typing import Any

from app import domain

CSS = """
:root{--ink:#152521;--muted:#5d6f6a;--paper:#f5f2ea;--card:#fffdf7;--line:#d9d4c7;
--teal:#0f5c50;--teal-soft:#dcece7;--amber:#b86421;--amber-soft:#f7e6d3;--red:#a63a2b;--green:#2f6b47}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:linear-gradient(180deg,#f9f6ef 0,#f2efe6 100%);color:var(--ink);
font:15px/1.65 "Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;min-width:320px}
a{color:var(--teal);text-underline-offset:3px}
a:focus-visible,button:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible{
outline:3px solid #d8893f;outline-offset:2px}
.wrap{width:min(1180px,calc(100% - 40px));margin:0 auto}
header.top{position:sticky;top:0;z-index:10;background:rgba(249,246,239,.94);border-bottom:1px solid var(--line);backdrop-filter:blur(10px)}
.top-inner{display:flex;align-items:center;gap:22px;padding:12px 0;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;letter-spacing:.2px;text-decoration:none;color:var(--ink)}
.brand-mark{width:34px;height:34px;border-radius:10px;background:var(--teal);color:#fff;display:grid;place-items:center;font-size:18px}
nav{display:flex;gap:14px;flex-wrap:wrap;margin-left:auto}
nav a{text-decoration:none;color:var(--muted);font-size:14px}
nav a:hover{color:var(--teal)}
main{padding:30px 0 64px}
.hero{display:grid;grid-template-columns:1.35fr .9fr;gap:34px;align-items:center;padding:46px 0 34px}
.eyebrow{text-transform:uppercase;letter-spacing:.16em;font-size:12px;color:var(--amber);font-weight:800}
h1{font-size: clamp(34px,5vw,60px);line-height:1.08;margin:10px 0 18px;letter-spacing:-.02em}
h2{font-size:28px;line-height:1.2;margin:0 0 12px}
h3{font-size:17px;margin:0 0 8px}
p.lead{font-size:18px;color:var(--muted);max-width:65ch}
.hero-card{background:var(--ink);color:#f9f6ef;border-radius:24px;padding:26px;box-shadow:0 24px 60px rgba(21,37,33,.18)}
.hero-card .metric{display:flex;justify-content:space-between;padding:12px 0;border-bottom:1px solid rgba(255,255,255,.15)}
.hero-card .metric:last-child{border:0}
.hero-card b{font-size:26px}
.grid{display:grid;gap:18px}
.g2{grid-template-columns:repeat(2,minmax(0,1fr))}
.g3{grid-template-columns:repeat(3,minmax(0,1fr))}
.g4{grid-template-columns:repeat(4,minmax(0,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:20px;box-shadow:0 8px 24px rgba(21,37,33,.04)}
.card.flat{box-shadow:none}
.card h2,.card h1{font-size:22px}
.muted{color:var(--muted)}
.small{font-size:13px}
.tiny{font-size:12px}
.mono{font-family:"Cascadia Code","SFMono-Regular",Consolas,monospace}
.chip{display:inline-flex;align-items:center;gap:5px;border:1px solid var(--line);border-radius:999px;padding:3px 10px;font-size:12px;background:#fff;color:var(--muted);white-space:nowrap}
.chip.ok{background:var(--teal-soft);border-color:#b9d6cd;color:var(--teal)}
.chip.warn{background:var(--amber-soft);border-color:#e8c7a8;color:var(--amber)}
.chip.bad{background:#f8dfda;border-color:#e9b8af;color:var(--red)}
.chip.dark{background:var(--ink);border-color:var(--ink);color:#fff}
.actions{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;border:1px solid var(--teal);border-radius:11px;
padding:9px 15px;background:var(--teal);color:#fff;text-decoration:none;font:inherit;font-weight:650;cursor:pointer}
.btn:hover{filter:brightness(1.08)}
.btn.ghost{background:transparent;color:var(--teal)}
.btn.amber{background:var(--amber);border-color:var(--amber)}
.btn.quiet{border-color:var(--line);background:#fff;color:var(--ink)}
.btn.danger{border-color:#dfb1a8;background:#fff;color:var(--red)}
.btn.small{padding:6px 11px;font-size:13px;border-radius:9px}
form{margin:0}
label{display:block;font-weight:650;margin:14px 0 6px}
input,textarea,select{width:100%;border:1px solid #c9c3b4;border-radius:10px;background:#fff;padding:10px 12px;font:inherit;color:var(--ink)}
textarea{resize:vertical;min-height:130px}
.hint{font-size:12px;color:var(--muted);margin-top:4px}
table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:11px 10px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere;word-break:break-word}
th{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);font-weight:750}
tr:last-child td{border-bottom:0}
.table-wrap{width:100%;overflow-x:auto}
.meter{height:12px;border-radius:99px;background:#e7e1d3;overflow:hidden}
.meter>span{display:block;height:100%;background:linear-gradient(90deg,var(--teal),#3a8a74)}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.kpi b{display:block;font-size:30px;line-height:1.1;margin-top:4px}
.section-head{display:flex;align-items:end;justify-content:space-between;gap:14px;margin:26px 0 14px;flex-wrap:wrap}
.section-head h2{margin:0}
.pack-row{display:flex;justify-content:space-between;gap:14px;padding:14px 0;border-bottom:1px solid var(--line);text-decoration:none;color:inherit}
.pack-row:last-child{border:0}
.pack-row:hover{background:#faf8f2}
.pill-row{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
pre{white-space:pre-wrap;word-break:break-word;background:#f0ede4;border:1px solid var(--line);border-radius:10px;padding:12px;font-size:12px;overflow:auto;max-height:360px}
details{border:1px solid var(--line);background:#fff;border-radius:12px;padding:10px 14px;margin:10px 0}
summary{cursor:pointer;font-weight:650}
.notice{border-left:4px solid var(--amber);background:var(--amber-soft);padding:12px 14px;border-radius:0 10px 10px 0;margin:14px 0}
.notice.bad{border-color:var(--red);background:#fbe7e2}
.notice.good{border-color:var(--teal);background:var(--teal-soft)}
.empty{padding:44px 20px;text-align:center;color:var(--muted)}
.split{display:grid;grid-template-columns:1.5fr .8fr;gap:18px;align-items:start}
.sticky{position:sticky;top:86px}
footer{border-top:1px solid var(--line);padding:22px 0;color:var(--muted);font-size:13px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}
.flow{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0}
.flow span{background:#fff;border:1px solid var(--line);border-radius:9px;padding:6px 10px;font-size:12px}
@media(max-width:950px){.hero{grid-template-columns:1fr}.g4,.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
.split{grid-template-columns:1fr}.sticky{position:static}.g3{grid-template-columns:1fr 1fr}}
@media(max-width:680px){.wrap{width:min(100% - 24px,1180px)}.g2,.g3,.g4,.kpis{grid-template-columns:1fr}
h1{font-size:36px}nav{width:100%;gap:10px;margin-left:0}nav a{font-size:13px}
th,td{padding:9px 6px;font-size:13px}.cand-id{white-space:nowrap}.candidate-table th:nth-child(5),.candidate-table td:nth-child(5){display:none}}
@media(max-width:380px){h1{font-size:32px}.card{padding:15px}.btn{padding:8px 11px}}
"""

NAV = [
    ("/app", "工作台"),
    ("/app/packs", "上下文包"),
    ("/app/packs/new", "新建"),
    ("/app/ai", "AI 记录"),
    ("/app/settings/ai", "模型设置"),
    ("/help", "帮助"),
]


def e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "0.0%"


def status_chip(result: dict[str, Any]) -> str:
    status = str(result.get("status", "packed"))
    cls = "warn" if status in {"needs_tuning", "awaiting_model"} else "ok"
    return f'<span class="chip {cls}">{e(domain.STATUS_LABEL.get(status, status))}</span>'


def layout(title: str, body: str, *, active: str = "") -> str:
    links = "".join(
        f'<a href="{href}" {"aria-current=page" if href == active else ""}>{e(label)}</a>' for href, label in NAV
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} · {domain.TITLE}</title><style>{CSS}</style></head>
<body><header class="top"><div class="wrap top-inner">
<a class="brand" href="/"><span class="brand-mark">◫</span><span>{domain.TITLE}</span></a>
<nav aria-label="主导航">{links}</nav>
</div></header><main class="wrap">{body}</main>
<footer><div class="wrap">Context Budget {domain.VERSION} · 模型在预算内装配 · BYOK 逐次确认 · 不保存真实客户数据</div></footer>
</body></html>"""


def page_landing(context: dict[str, Any]) -> str:
    body = f"""
<section class="hero"><div>
<div class="eyebrow">Context engineering workbench</div>
<h1>把上下文装进预算，<br>把取舍留下证据。</h1>
<p class="lead">{e(domain.TAGLINE)} 新建与重装配都必须由 BYOK 模型在预算内给出候选取舍计划，程序校验候选集合、tokens 与舍弃理由后写入正式包；判断、解释、生成、观察再走同一套确认与审计。</p>
<div class="actions"><a class="btn" href="/app/packs/new">新建上下文包</a><a class="btn ghost" href="/app">进入工作台</a></div>
<div class="pill-row"><span class="chip ok">模型计划写入正式包</span><span class="chip">服务端加密 Key</span><span class="chip">可恢复确认</span><span class="chip">版本化迁移</span></div>
</div><aside class="hero-card">
<div class="metric"><span>上下文包</span><b>{context['total']}</b></div>
<div class="metric"><span>平均预算利用率</span><b>{pct(context['average_utilization'])}</b></div>
<div class="metric"><span>四项能力</span><b>4</b></div>
<div class="metric"><span>外发策略</span><b class="small">预览后确认</b></div>
</aside></section>
<section class="grid g4">
<div class="card"><h3>1 · 模型装配</h3><p class="muted small">模型在预算内选择候选、写舍弃理由；程序校验后才形成正式包。</p></div>
<div class="card"><h3>2 · 判断</h3><p class="muted small">模型检查超预算、高优先级遗漏和低密度候选。</p></div>
<div class="card"><h3>3 · 解释 / 生成</h3><p class="muted small">逐条解释依据，生成下一版可编辑方案。</p></div>
<div class="card"><h3>4 · 观察</h3><p class="muted small">按真实工具结果分支，不靠预排脚本假装检查。</p></div>
</section>"""
    return layout("首页", body)


def page_workbench(context: dict[str, Any], runs: list[dict[str, Any]], pending: list[dict[str, Any]]) -> str:
    recent = "".join(
        f'<a class="pack-row" href="/app/packs/{e(item["id"])}"><div><b>{e(item.get("query"))}</b>'
        f'<div class="small muted">{e(item.get("status"))} · {e(item.get("used"))}/{e(item.get("budget"))} tokens</div></div>'
        f'<span class="chip">{e(item["id"])}</span></a>'
        for item in context["recent"]
    ) or '<div class="empty">还没有上下文包。先创建一个。</div>'
    run_rows = "".join(
        f'<tr><td><a href="/app/ai/runs/{e(run["id"])}">{e(run["capability"])}</a></td><td>{e(run["provider"])}</td>'
        f'<td>{e(run["model"])}</td><td class="small muted">{e(run["created_at"])}</td></tr>'
        for run in runs[:8]
    ) or '<tr><td colspan="4" class="empty">还没有模型运行记录</td></tr>'
    pending_block = ""
    if pending:
        pending_block = f'<div class="notice">有 {len(pending)} 个待确认请求。<a href="/app/packs/{e(pending[0]["record_id"])}">回到上下文包确认</a></div>'
    body = f"""
<div class="section-head"><div><div class="eyebrow">Workbench</div><h1>工作台</h1>
<p class="muted">先看预算与风险，再进入具体包的取舍证据。</p></div><a class="btn" href="/app/packs/new">新建上下文包</a></div>
{pending_block}
<section class="kpis">
<div class="kpi"><span class="small muted">上下文包</span><b>{context['total']}</b></div>
<div class="kpi"><span class="small muted">平均利用率</span><b>{pct(context['average_utilization'])}</b></div>
<div class="kpi"><span class="small muted">最近运行</span><b>{len(runs)}</b></div>
<div class="kpi"><span class="small muted">待确认</span><b>{len(pending)}</b></div>
</section>
<div class="split" style="margin-top:22px"><section class="card"><div class="section-head" style="margin-top:0"><h2>最近的包</h2><a href="/app/packs">全部</a></div>{recent}</section>
<aside class="card"><h2>下一步</h2><p class="small muted">新建包时先配置 BYOK；输入候选后由模型装配，确认单通过后正式结果才写入。要调整预算，从详情页发起“模型重装配”，不要直接改正式结果。</p>
<div class="actions"><a class="btn ghost small" href="/app/packs">浏览列表</a><a class="btn quiet small" href="/app/settings/ai">模型设置</a></div></aside></div>
<section class="card" style="margin-top:22px"><div class="section-head" style="margin-top:0"><h2>最近 AI 运行</h2><a href="/app/ai">全部记录</a></div>
<div class="table-wrap"><table><thead><tr><th>能力</th><th>提供方</th><th>模型</th><th>时间</th></tr></thead><tbody>{run_rows}</tbody></table></div></section>"""
    return layout("工作台", body, active="/app")


def page_packs(records: list[dict[str, Any]], query: str = "") -> str:
    rows = "".join(
        f'<tr><td><a href="/app/packs/{e(item["id"])}"><b>{e(item["result"].get("query"))}</b></a>'
        f'<div class="tiny muted mono">{e(item["id"])} · v{item["version"]}</div></td>'
        f'<td>{status_chip(item["result"])}</td><td>{e(item["result"].get("used"))}/{e(item["result"].get("budget"))}</td>'
        f'<td>{pct(item["result"].get("utilization"))}</td><td>{len(item["result"].get("selected", []))} / {len(item["result"].get("excluded", []))}</td>'
        f'<td class="small muted">{e(item["updated_at"] or item["created_at"])}</td></tr>'
        for item in records
    ) or '<tr><td colspan="6" class="empty">没有匹配的上下文包</td></tr>'
    body = f"""
<div class="section-head"><div><div class="eyebrow">Packs</div><h1>上下文包</h1><p class="muted">每个包都保留入选、舍弃、预算与版本。</p></div>
<a class="btn" href="/app/packs/new">新建</a></div>
<form class="card flat" method="get" action="/app/packs" style="display:flex;gap:10px;align-items:end;flex-wrap:wrap">
<div style="flex:1;min-width:220px"><label for="q" style="margin-top:0">按问题搜索</label><input id="q" name="q" value="{e(query)}" placeholder="退款、物流、周报…"></div>
<button class="btn" type="submit">搜索</button></form>
<div class="card" style="margin-top:18px"><div class="table-wrap"><table><thead><tr><th>问题</th><th>状态</th><th>tokens</th><th>利用率</th><th>入选 / 舍弃</th><th>更新</th></tr></thead><tbody>{rows}</tbody></table></div></div>"""
    return layout("上下文包", body, active="/app/packs")


def page_new(error: str = "", form: dict[str, str] | None = None) -> str:
    form = form or {}
    err = f'<div class="notice bad" role="alert">{e(error)}</div>' if error else ""
    body = f"""
<div class="section-head"><div><div class="eyebrow">New pack</div><h1>新建上下文包</h1><p class="muted">每行一个候选，格式固定；先由模型给出取舍计划，再由程序校验预算与候选集合。</p></div></div>
{err}<form class="split" method="post" action="/app/packs/create">
<section class="card"><label for="query">当前问题</label><input id="query" name="query" maxlength="120" required value="{e(form.get('query',''))}" placeholder="总结本周客户投诉">
<label for="budget_tokens">预算 tokens</label><input id="budget_tokens" name="budget_tokens" type="number" min="1" max="1000000" required value="{e(form.get('budget_tokens','80'))}">
<label for="candidates">候选</label><textarea id="candidates" name="candidates" required placeholder="c1 | 投诉集中在退款 | 5 | 40&#10;c2 | 物流延迟 | 3 | 30">{e(form.get('candidates',''))}</textarea>
<div class="hint">id | 文本 | 优先级 1-5 | tokens。模型选出的 tokens 总和不得超过预算，且每个候选都必须有入选或舍弃结论。</div>
<div class="actions" style="margin-top:18px"><button class="btn" type="submit">预览并发送模型装配</button><a class="btn quiet" href="/app/packs">取消</a></div></section>
<aside class="card"><h3>核心路径</h3><ul class="small muted"><li>本地规则只校验 id、优先级、tokens 和预算</li><li>模型给出 selected / excluded 与理由</li><li>程序拒绝超预算、遗漏候选或编造 id</li><li>用户确认发送后才写入正式包</li><li>正式包绑定模型、运行、计划摘要与版本</li></ul>
<div class="notice">新建包需要 BYOK 模型；local 模式会明确失败，不会用规则假装装配完成。</div></aside></form>"""
    return layout("新建上下文包", body, active="/app/packs/new")


def _candidate_table(title: str, rows: list[dict[str, Any]], *, excluded: bool = False) -> str:
    body = "".join(
        f'<tr><td class="mono cand-id">{e(item.get("id"))}</td><td>{e(item.get("text"))}</td><td>{e(item.get("priority"))}</td>'
        f'<td>{e(item.get("tokens"))}</td><td>{e(item.get("density"))}</td>'
        f'<td>{e(item.get("reason", "入选")) if excluded else "入选"}</td></tr>'
        for item in rows
    ) or '<tr><td colspan="6" class="empty">无</td></tr>'
    return f"""<section class="card"><div class="section-head" style="margin-top:0"><h2>{e(title)}</h2><span class="chip">{len(rows)} 条</span></div>
<div class="table-wrap"><table class="candidate-table"><thead><tr><th>ID</th><th>文本</th><th>优先级</th><th>tokens</th><th>密度</th><th>状态 / 原因</th></tr></thead><tbody>{body}</tbody></table></div></section>"""


def page_detail(record: dict[str, Any], runs: list[dict[str, Any]], pendings: list[dict[str, Any]], message: str = "") -> str:
    result = record["result"]
    checks = "".join(f'<span class="chip {"ok" if c.get("ok") else "bad"}">{e(c.get("label"))} · {e(c.get("detail"))}</span>' for c in result.get("checks", []))
    runs_rows = "".join(
        f'<tr><td><a href="/app/ai/runs/{e(run["id"])}">{e(run["capability"])}</a></td><td>{e(run["provider"])}</td>'
        f'<td>{e(run["model"])}</td><td>{e(run["input_tokens"])}/{e(run["output_tokens"])}</td><td class="small muted">{e(run["created_at"])}</td></tr>'
        for run in runs
    ) or '<tr><td colspan="5" class="empty">还没有运行</td></tr>'
    pending_rows = "".join(
        f'<div class="notice"><b>待确认：{e(item["capability"])}</b> · 第 {item["step"] + 1} 步 · '
        f'{e(item["provider"])} / {e(item["model"])} · Key {e(item["config_snapshot"].get("key_fingerprint","-"))}<br>'
        f'<a class="btn small" href="/app/ai/pending/{e(item["id"])}">查看并确认</a></div>'
        for item in pendings
    )
    capabilities = "".join(
        f'<form method="post" action="/app/packs/{e(record["id"])}/ai/{e(cap["key"])}" style="display:inline">'
        f'<button class="btn {"amber" if cap["key"] == "observe" else "ghost"} small" type="submit" title="{e(cap["hint"])}">{e(cap["label"])}</button></form>'
        for cap in domain.CAPABILITIES
    )
    msg = f'<div class="notice good" role="status">{e(message)}</div>' if message else ""
    pack = result.get("model_pack") or {}
    if pack:
        model_block = f"""<section class="card" style="margin-top:18px"><div class="section-head" style="margin-top:0"><h2>正式模型装配</h2><span class="chip ok">{e(pack.get("provider"))} / {e(pack.get("model"))}</span></div>
<table><tbody><tr><th>运行</th><td><a href="/app/ai/runs/{e(pack.get("run_id"))}">{e(pack.get("run_id"))}</a></td></tr>
<tr><th>置信度</th><td>{e(pack.get("confidence"))}</td></tr><tr><th>计划摘要</th><td class="mono tiny">{e(pack.get("plan_digest"))}</td></tr>
<tr><th>模型取舍</th><td>{len(pack.get("plan", {}).get("selected", []))} 条入选 / {len(pack.get("plan", {}).get("excluded", []))} 条舍弃</td></tr></tbody></table>
<p class="small muted">{e(pack.get("plan", {}).get("summary"))}</p></section>"""
    elif result.get("status") == "awaiting_model":
        model_block = '<div class="notice bad">这是等待模型装配的草稿。正式上下文包尚未产生；请确认待处理请求，或重新发起模型装配。</div>'
    else:
        model_block = '<div class="notice">该记录没有模型装配元数据（旧版本数据）；如需正式重装配，请走“模型重装配”并确认发送。</div>'
    body = f"""
<div class="section-head"><div><div class="eyebrow">Pack detail</div><h1>{e(result.get("query"))}</h1>
<div class="pill-row">{status_chip(result)}<span class="chip mono">{e(record["id"])} · v{record["version"]}</span><span class="chip">更新 {e(record["updated_at"])}</span></div>
<p class="muted">预算 {e(result.get("budget"))} tokens · 已用 {e(result.get("used"))} · 剩余 {e(result.get("remaining"))} · 利用率 {pct(result.get("utilization"))}</p></div>
<div class="actions"><a class="btn quiet small" href="/app/packs/{e(record["id"])}/export">导出 JSON</a><a class="btn ghost small" href="/app/packs">返回列表</a></div></div>
{msg}{model_block}<div class="meter" aria-label="预算利用率"><span style="width:{min(100, max(0, float(result.get('utilization',0))*100)):.1f}%"></span></div>
<div class="pill-row" style="margin-top:12px">{checks}</div>
{pending_rows}
<section class="card" style="margin-top:18px"><div class="section-head" style="margin-top:0"><h2>四项复核</h2><span class="small muted">四项能力均由 BYOK 模型执行；local 不会产生正式运行</span></div>
<div class="actions">{capabilities}</div>
<div class="notice">“观察”会按工具实际结果分支：先看舍弃项，有则读取首个候选，再核对规则并收口；没有舍弃则直接收口。</div></section>
<div class="split" style="margin-top:18px">{_candidate_table("入选上下文", result.get("selected", []))}
<aside class="card"><h2>模型重装配</h2><form method="post" action="/app/packs/{e(record["id"])}/act">
<label for="budget_tokens">新预算</label><input id="budget_tokens" name="budget_tokens" type="number" min="1" max="1000000" value="{e(result.get("budget"))}">
<button class="btn" type="submit" style="margin-top:12px">预览并重装配</button></form>
<p class="tiny muted">提交只生成确认单，不直接改正式包；模型输出通过预算和候选校验后才写入。</p>
<h3 style="margin-top:22px">备注</h3><form method="post" action="/app/packs/{e(record["id"])}/memo">
<textarea name="memo" maxlength="500" style="min-height:90px">{e(result.get("memo", ""))}</textarea><button class="btn quiet small" type="submit" style="margin-top:10px">保存备注</button></form>
<p class="tiny muted">保存会提升记录版本；之前的确认单随即失效。</p></aside></div>
{_candidate_table("舍弃上下文", result.get("excluded", []), excluded=True)}
<section class="card" style="margin-top:18px"><div class="section-head" style="margin-top:0"><h2>AI 运行</h2><a href="/app/ai?record_id={e(record["id"])}">全部</a></div>
<div class="table-wrap"><table><thead><tr><th>能力</th><th>提供方</th><th>模型</th><th>tokens</th><th>时间</th></tr></thead><tbody>{runs_rows}</tbody></table></div></section>"""
    return layout(result.get("query", "上下文包"), body, active="/app/packs")


def page_ai(runs: list[dict[str, Any]]) -> str:
    rows = "".join(
        f'<tr><td><a href="/app/ai/runs/{e(run["id"])}">{e(run["capability"])}</a></td><td><a href="/app/packs/{e(run["record_id"])}">{e(run["record_id"])}</a></td>'
        f'<td>{e(run["provider"])}</td><td>{e(run["model"])}</td><td>{e(run["input_tokens"])} / {e(run["output_tokens"])}</td><td>{e(run["latency_ms"])} ms</td><td class="small muted">{e(run["created_at"])}</td></tr>'
        for run in runs
    ) or '<tr><td colspan="7" class="empty">还没有 AI 运行</td></tr>'
    body = f"""<div class="section-head"><div><div class="eyebrow">Audit trail</div><h1>AI 记录</h1><p class="muted">所有运行都来自 BYOK 模型；local 只做输入校验，不产生 AI 运行。确认前的请求在待确认页。</p></div></div>
<div class="card"><div class="table-wrap"><table><thead><tr><th>能力</th><th>上下文包</th><th>提供方</th><th>模型</th><th>输入 / 输出 tokens</th><th>延迟</th><th>时间</th></tr></thead><tbody>{rows}</tbody></table></div></div>"""
    return layout("AI 记录", body, active="/app/ai")


def page_run(run: dict[str, Any]) -> str:
    output = run["output"]
    body_text = ""
    if output.get("body"):
        body_text = f'<h3>正文</h3><pre>{e(output["body"])}</pre>'
    steps = output.get("steps") or []
    step_html = "".join(
        f'<details><summary>{e(step.get("tool"))} · {e(step.get("reason"))}</summary><pre>{e(json.dumps(step.get("result"), ensure_ascii=False, indent=2))}</pre></details>'
        for step in steps
    ) or '<p class="muted small">这一步没有工具步骤。</p>'
    body = f"""<div class="section-head"><div><div class="eyebrow">Run detail</div><h1>{e(run["capability"])} 运行</h1>
<div class="pill-row"><span class="chip dark">{e(run["id"])}</span><span class="chip">{e(run["provider"])}</span><span class="chip">{e(run["model"])}</span><span class="chip">记录 {e(run.get("record_id"))}</span></div></div>
<a class="btn quiet" href="/app/packs/{e(run["record_id"])}">回到上下文包</a></div>
<div class="split"><section class="card"><h2>输出</h2><pre>{e(json.dumps(output, ensure_ascii=False, indent=2))}</pre>{body_text}</section>
<aside class="card"><h2>工具步骤</h2>{step_html}<p class="tiny muted">每一步都由上一条工具结果驱动；工具名不在白名单会直接失败。</p></aside></div>"""
    return layout("AI 运行", body, active="/app/ai")


def page_pending(pending: dict[str, Any], record: dict[str, Any], error: str = "") -> str:
    preview = pending["preview"]
    history = pending.get("tool_history") or []
    step_html = "".join(
        f'<details><summary>{e(step.get("tool"))} · {e(step.get("reason"))}</summary><pre>{e(json.dumps(step.get("result"), ensure_ascii=False, indent=2))}</pre></details>'
        for step in history
    ) or '<p class="muted small">这是第一步，还没有工具结果。</p>'
    err = f'<div class="notice bad" role="alert">{e(error)}</div>' if error else ""
    status = str(pending.get("status", "pending"))
    if status == "done":
        if pending.get("next_pending_id"):
            action_block = f'<div class="notice">该步已完成。下一步已生成，恢复不会重复调用模型。<form method="post" action="/app/ai/pending/{e(pending["id"])}/recover" style="margin-top:10px"><button class="btn" type="submit">恢复下一步</button></form></div>'
        else:
            action_block = '<div class="notice good">该确认单已完成，没有后续步骤。</div>'
    elif status == "running":
        action_block = '<div class="notice bad">模型调用正在进行或上次中断。若长时间无响应，请取消后重新预览；系统不会自动重发结果未知的请求。</div>'
    elif status in {"cancelled", "expired", "error"}:
        action_block = f'<div class="notice bad">该确认单状态为 {e(status)}，不能继续确认。请回到上下文包重新预览。</div>'
    else:
        action_block = f'<form method="post" action="/app/ai/pending/{e(pending["id"])}/confirm"><input type="hidden" name="record_id" value="{e(record["id"])}"><button class="btn amber" type="submit">我确认，发送这一次</button></form>'
    body = f"""<div class="section-head"><div><div class="eyebrow">Explicit confirmation</div><h1>确认这一次外发</h1>
<p class="muted">确认只对下面这一次请求生效；记录、上下文集合或配置变化都会使确认失效。</p></div><a class="btn quiet" href="/app/packs/{e(record["id"])}">取消并返回</a></div>
{err}<div class="split"><section class="card"><h2>发送预览</h2>
<div class="pill-row"><span class="chip dark">{e(preview.get("capability"))}</span><span class="chip">第 {pending["step"] + 1} 步</span><span class="chip">{e(preview.get("provider"))}</span><span class="chip">{e(preview.get("model"))}</span>
<span class="chip">Key {e(preview.get("key_fingerprint") or "-")}</span><span class="chip">配置代际 {e(preview.get("config_generation"))}</span></div>
<table><tbody><tr><th>端点</th><td class="mono">{e(preview.get("base_url"))}</td></tr><tr><th>模型</th><td class="mono">{e(preview.get("model"))}</td></tr><tr><th>输出上限 / 超时</th><td>{e(preview.get("max_tokens"))} tokens / {e(preview.get("timeout_seconds"))}s</td></tr><tr><th>记录版本</th><td>{e(preview.get("record_version"))}</td></tr>
<tr><th>消息数</th><td>{e(preview.get("message_count"))}</td></tr><tr><th>发送摘要</th><td class="mono tiny">{e(pending.get("send_digest",""))}</td></tr></tbody></table>
<details><summary>查看将要发送的 messages（不含 API Key）</summary><pre>{e(json.dumps(preview.get("messages"), ensure_ascii=False, indent=2))}</pre></details>
{action_block}
<form method="post" action="/app/ai/pending/{e(pending["id"])}/cancel" style="margin-top:10px"><button class="btn quiet" type="submit">取消请求</button></form>
</section><aside class="card"><h2>上下文包</h2><p><b>{e(record["result"].get("query"))}</b></p>
<p class="small muted">{e(record["result"].get("used"))}/{e(record["result"].get("budget"))} tokens · 入选 {len(record["result"].get("selected", []))} · 舍弃 {len(record["result"].get("excluded", []))}</p>
<h3 style="margin-top:20px">已执行的工具</h3>{step_html}</aside></div>"""
    return layout("确认请求", body, active="/app")


def page_settings(settings: dict[str, Any], message: str = "", error: str = "") -> str:
    msg = f'<div class="notice good" role="status">{e(message)}</div>' if message else ""
    err = f'<div class="notice bad" role="alert">{e(error)}</div>' if error else ""
    selected_local = "selected" if settings["mode"] == "local" else ""
    selected_byok = "selected" if settings["mode"] == "byok" else ""
    body = f"""<div class="section-head"><div><div class="eyebrow">Model settings</div><h1>模型设置</h1>
<p class="muted">本地模式只校验输入、不联网；核心装配与四项复核都必须使用 BYOK OpenAI 兼容端点，Key 只在服务端加密保存。</p></div></div>{msg}{err}
<form method="post" action="/app/settings/ai" class="split"><section class="card">
<label for="mode">模式</label><select id="mode" name="mode"><option value="local" {selected_local}>本地规则（只做输入校验，核心装配不可用）</option><option value="byok" {selected_byok}>BYOK（核心装配与复核，逐次确认）</option></select>
<label for="base_url">OpenAI 兼容端点</label><input id="base_url" name="base_url" value="{e(settings["base_url"])}" placeholder="https://api.openai.com/v1">
<div class="hint">只允许 http/https；服务端会拒绝重定向，避免 Key 被带到别的地址。</div>
<label for="model_name">模型名</label><input id="model_name" name="model_name" value="{e(settings["model_name"])}">
<div class="grid g2"><div><label for="timeout_seconds">超时（秒）</label><input id="timeout_seconds" name="timeout_seconds" type="number" min="1" max="120" value="{e(settings["timeout_seconds"])}"></div>
<div><label for="max_output_tokens">单次输出上限</label><input id="max_output_tokens" name="max_output_tokens" type="number" min="64" max="4096" value="{e(settings["max_output_tokens"])}"></div></div>
<label for="daily_limit">每日 BYOK 上限</label><input id="daily_limit" name="daily_limit" type="number" min="0" max="10000" value="{e(settings["daily_limit"])}">
<div class="hint">按 UTC 日统计实际领取发送次数；0 表示禁用 BYOK 外发，取消或过期的预览不计数。</div>
<label for="api_key">API Key（留空则保留现有）</label><input id="api_key" name="api_key" type="password" autocomplete="new-password" placeholder="sk-…">
<div class="hint">Key 不会显示在页面或导出中；保存后仅显示指纹。配置变化会使旧确认单失效。</div>
<div class="actions" style="margin-top:18px"><button class="btn" type="submit">保存设置</button><a class="btn quiet" href="/app">返回</a></div></section>
<aside class="card"><h2>当前状态</h2><table><tbody><tr><th>模式</th><td>{e(settings["mode"])}</td></tr><tr><th>Key</th><td>{"已保存 · " + e(settings["key_fingerprint"]) if settings["has_key"] else "未保存"}</td></tr>
<tr><th>配置代际</th><td>{e(settings["generation"])}</td></tr><tr><th>Schema</th><td>v{e(settings["schema_version"])}</td></tr>
<tr><th>今日 BYOK 请求</th><td>{e(settings.get("remote_attempts_today", 0))} / {e(settings["daily_limit"])}</td></tr></tbody></table>
<div class="notice">演示与 CI 只使用合成模型和合成 Key，不发送真实客户数据。</div></aside></form>"""
    return layout("模型设置", body, active="/app/settings/ai")


def page_help() -> str:
    body = """<div class="section-head"><div><div class="eyebrow">Help</div><h1>使用说明</h1><p class="muted">从装配到复核，再到有证据的外发确认。</p></div></div>
<div class="grid g2"><section class="card"><h2>标准流程</h2><ol><li>在模型设置中切到 BYOK，保存端点、模型和 Key。</li><li>新建上下文包，输入候选与预算；本地只校验输入。</li><li>预览模型装配请求并确认；程序检查预算、候选集合与舍弃理由。</li><li>通过后正式包写入入选 / 舍弃、模型运行与计划摘要。</li><li>运行判断、解释、生成；观察会调用真实工具。</li><li>需要调整预算时重新装配，不直接改正式结果。</li><li>从详情页导出 JSON，作为 review 证据。</li></ol></section>
<section class="card"><h2>边界</h2><ul><li>不自动重发结果未知的模型请求。</li><li>确认绑定记录版本、整个上下文集合摘要、配置代际与发送内容摘要。</li><li>导出不包含 API Key。</li><li>本地规则不做完整核心装配，也不写正式 AI 运行。</li></ul></section></div>
<section class="card" style="margin-top:18px"><h2>键盘与移动</h2><p class="small muted">Tab 可到达导航、表单、确认按钮；焦点有 3px 可见轮廓。页面在 1280、768、390、360 宽度下不产生水平滚动。</p>
<div class="flow"><span>新建</span><span>→</span><span>装配</span><span>→</span><span>判断</span><span>→</span><span>预览</span><span>→</span><span>确认</span><span>→</span><span>导出</span></div></section>"""
    return layout("帮助", body, active="/help")


def page_empty(message: str = "页面不存在") -> str:
    body = f'<div class="card empty"><h1>{e(message)}</h1><p>检查地址，或回到工作台。</p><a class="btn" href="/app">回工作台</a></div>'
    return layout(message, body)
