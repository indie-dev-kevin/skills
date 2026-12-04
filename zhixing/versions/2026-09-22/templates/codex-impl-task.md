# 派给 executor 的实现任务书（并行模式）

主会话把 `<...>` 换成实际值，存成 `<ws>/waves/impl/<ticket>.task.md`，再用 tongchou 派出：

```bash
python3 ~/.claude/skills/tongchou/scripts/dispatch.py code \
  --cd <worktree> --prompt <ws>/waves/impl/<ticket>.task.md --task <ticket> --out <ws>/waves/impl/<ticket>.md
```

重试时在末尾附上一次的失败输出（lock-check JSON 或 accept 日志原文），其余不变。
若失败来自调度者的 `accept --replay-related`，根据旧票日志修复本票引入的回归。已确认规格变更导致的旧断言过期交回调度者走 `blueprint_changed`。

---

你在一个 git worktree 里实现一张开发票。只做这张票。

## 位置

- 工作目录（只在这里改）：`<worktree>`，分支 `<branch>`
- 票面：`<worktree>/<ws 相对路径>/tickets/<ticket>/prompt.md`（先读完整）
- 设计（有 UI 时）：`doc/design/DESIGN.md` 里的 <相关小节>，页面参照 `doc/design/pages/<page>.html`
- 需求口径：`doc/prd.md` 里的 <REQ 编号与"当…时，系统应…"句子>
- 验收测试（已锁定，只读）：`<accept_root>/<ticket>/`

## 必须

1. 让 `<accept_root>/<ticket>/` 下的验收测试通过。本地能跑的就在 worktree 里跑：`<本地测试命令>`。
2. 只改票面 `touches` 列出的文件：
   <touches 原样列出>
   确实需要改别的文件时，先停下来，在报告里说明要改哪个文件、为什么改；不要直接改。
3. 构建和单测在 worktree 里通过：`<构建命令>`、`<单测命令>`。新逻辑写单测。
4. 做完后 `git add -A && git commit -m "<ticket>: <一句话>"`，每次重试再提交一次。

## 不许

- 不许修改、删除、跳过 `<accept_root>/`、`<regression_root>/` 下的任何文件；不许为了让测试通过而写死返回值或判断测试环境。
- 不许碰共享测试环境：不启动或重启共享服务，不 reseed，不跑数据库迁移到共享库。
- 不许合并分支、push、改 `doc/waves/` 下的任何东西。
- 需求口径看不懂或互相矛盾时，不要猜：在报告里写明问题，停止。

## 交报告（最后一条消息就是报告，写成下面这个 JSON）

```json
{
  "ticket": "<ticket>",
  "status": "done | blocked | failed",
  "commit": "<最后一次提交的 sha>",
  "changed_files": ["..."],
  "outside_touches": [{"file": "...", "reason": "..."}],
  "local_checks": [{"command": "...", "exit_code": 0}],
  "notes": ["下游需要知道的非显然事项，3–5 条；没有就写空数组"],
  "questions": ["blocked 时要主会话决定的问题"]
}
```
