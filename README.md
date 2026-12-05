# Context Budget

80 tokens 预算下的投诉摘要上下文

## 当前切片

- 业务对象：80 tokens 预算下的投诉摘要上下文
- 主流程：输入候选与预算 → 按优先级/密度装配 → 查看入选与舍弃依据，并可重装配
- 运行入口：`python -m app.cli demo` 与 `python -m app.cli serve --port 8080`
- 存储：SQLite，默认 `data/app.db`，可用 `--db` 或 `APP_DB` 指定

## 本地运行

```bash
python -m app.cli demo
python -m app.cli serve --port 8080
```

## 测试

```bash
python -m unittest discover -s tests -v
```

## 边界

当前是快速可运行雏形，只覆盖上述主流程与真实持久化；完整多页工作台、四项模型能力、权限/恢复/并发等按后续规划补齐。不得把当前切片当作正式验收通过。

作者：大钊 · GitHub @wushiyi105-jpg · 17382987315
