# Context Budget

在明确 token 预算内挑选上下文，并留下为什么选它、为什么舍弃它的依据。

当前版本 `0.2.1` 是完整业务切片，不是审核通过结论。已实现多页工作台、四项模型能力、BYOK 预览与逐次确认、版本化持久化、恢复入口、测试与远端 CI/UI 证据。

## 业务对象

一个上下文包包含：

- 当前问题、预算、候选（id、文本、优先级 1–5、tokens）
- 入选 / 舍弃清单，舍弃原因、优先级与 token 密度
- 已用 / 剩余 tokens、预算利用率、装配检查
- 备注、记录版本（每次重装配、改备注都会提升版本）

装配规则：先按优先级，再按“优先级/token”密度排序；预算内入选，超出预算进入舍弃列表，并记录原因。重装配保留同一批候选，不静默增删。

## 主流程

1. 新建上下文包，查看入选、舍弃和预算利用率。
2. 运行判断、解释、生成；观察按真实工具结果分支。
3. 如需外发，在模型设置中切换到 BYOK，保存 OpenAI 兼容端点与 Key。
4. 每次请求先进入待确认页：核对发送 messages、配置代际、Key 指纹、记录版本与发送摘要。
5. 确认后调用模型；观察每一步都写入确认单，下一步只能基于上一条工具结果生成。
6. 从详情页导出 JSON 作为证据；导出不包含 API Key。

## 四项能力

- `judge`：判断是否可用、风险等级、高优先级舍弃与预算过紧。
- `explain`：解释入选/舍弃、优先级和密度。
- `generate`：生成可编辑的下一版装配方案。
- `observe`：工具白名单 `list_excluded / candidate_detail / budget_policy / finish`；有舍弃时读取首个舍弃候选，没有舍弃时直接核对规则并收口。

本地模式四项能力都由规则执行，零外发。BYOK 模式四项能力都走用户端点，并逐次确认。

## 安全与恢复

- API Key 由服务端 AES-GCM 加密保存；AAD 为 `context-budget/byok/v1`。
- 密钥优先读 `CONTEXT_BUDGET_SECRET_KEY`，否则在数据库旁生成权限尽量收紧的密钥文件。
- Key 不进入页面、确认单预览、导出或 URL；页面只显示指纹。
- 模型端点禁止跟随重定向；响应上限 1 MiB；有超时。
- 确认单绑定记录版本、记录内容摘要、整个上下文集合摘要、模型配置代际、发送内容摘要、端点、模型、输出上限、超时与 Key 指纹。
- 记录、配置或上下文集合发生变化，旧确认单失效并要求重新预览；实际发送只使用领取时冻结的配置与 Key。
- 已完成的观察步骤可恢复下一步，不会重复调用模型；结果未知的中断请求不会自动重发。
- 每日额度按 UTC 日实际领取发送次数计数；取消或过期预览不计数；`0` 表示禁用 BYOK 外发。模型结果与确认终态在同一 SQLite 事务写入，配置或记录变化时不留下孤儿运行。

## 运行

```bash
python -m pip install -e ".[dev]"
python -m app.cli demo
python -m app.cli serve --port 8080
```

默认数据库 `data/context-budget.db`，也可用 `--db` 或 `CONTEXT_BUDGET_DB` 指定。健康检查：`GET /api/health`。

主要页面：

- `/` 落地页
- `/app` 工作台
- `/app/packs` 上下文包列表
- `/app/packs/new` 新建
- `/app/packs/<id>` 详情、重装配、四项能力
- `/app/ai` AI 记录
- `/app/settings/ai` 模型设置
- `/help` 帮助

## 测试与证据

```bash
python -m ruff check app tests scripts
python -m pytest tests -q
python scripts/ui_evidence.py --out ui-evidence
```

CI 在 Python 3.10 / 3.12 上跑 lint、测试、demo、wheel 和 Playwright UI 证据。UI 证据只使用临时 SQLite、合成模型端点与合成 Key；不发送真实客户数据，不使用真实 Key。

## 边界

- 不做多人权限、登录与租户隔离。
- 不做自动抓取来源；候选文本与 tokens 由使用者输入。
- 不做真实模型的在线质量评估；CI 证据只证明交互、持久化、确认与工具分支，不证明模型输出质量。
- 本次交付等待独立审核；在审核通过前不得标记为正式验收通过。

作者：大钊 · GitHub @wushiyi105-jpg · 17382987315
