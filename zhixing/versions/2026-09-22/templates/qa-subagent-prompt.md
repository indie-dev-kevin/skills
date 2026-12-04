# 新版独立 QA 复核任务书

输入：ticket 清单、权威锚、phase-plan 范围、本片负责的级、qa start 返回的原样 binding、分片输出路径、open S0/S1 的复现事实、本阶段 done 票的 `fixes` 指向的台账问题。新上下文，不读实施方解释/自评或同伴结论。

只验不修；共享运行栈串行，命令用 workflow.py run 的独占锁。各片独立检查运行实例版本。按 binding.required_checks 对自己负责的级逐条运行；可以增加相关探索，但不能遗漏范围。L0 编译/单测，L1 真实数据独立对账，L2 真实 UI 操作，L3 权限/非法状态/边界/并发。平台专属场景不能用 H5 冒充真机。

每级执行状态独立于问题严重度：completed / error / blocked。失败启动、错误环境、零测试、缺覆盖是 error/blocked，不写 completed。S0/S1 产品问题拦门；工具改进建议 S2，不拉产品返工。失败检查必须通过 issues.checks 关联到问题。

只写自己负责的级，不填 verdict。示例结构（binding 原样复制实际 start 输出，不能使用此处占位值）：

```json
{
  "binding": {},
  "auditor": "independent",
  "levels": {
    "L2": {
      "execution": "completed",
      "checks": [{"id": "L2-001", "status": "pass", "assertions": 4}],
      "evidence": [{"path": "/本轮真实日志", "sha256": "实际摘要"}]
    }
  },
  "issues": [],
  "retests": [],
  "counterfeit_runs": []
}
```

问题结构：`root_cause`（稳定语义指纹，如 sample.verify.request-order）、severity、level、type、ticket、title、detail、checks（关联失败检查 id 或仍绿的 counterfeit 断言）。同一根因不同页面/分片沿用同一指纹，标题变化不生成新根因。不同根因不可为躲停机而合并或拆分。

对本范围 open S0/S1：每条给 retests `{root_cause, status: pass|fail, evidence:[{path,sha256}]}`，或作为当前仍存在的问题列出。没有亲自复验不关闭；失败复验仍须列出 issue。程序会合并同根问题并关闭通过复验的台账。

对本阶段 done 票 `fixes` 指向的问题，在 full 和 recheck 报告里都给出复验结论及证据。仍存在时用原 `root_cause` 写入 `issues`，复验通过时写入 `retests`。

每轮 `full` 按主会话分配的名单抽查高风险断言，各分片合计 2–3 条不同的 `accept`，若 `counterfeit_min` 更高则按该下限抽查。优先持久化、重复提交 / 幂等、权限和状态机非法转移。用 `git worktree add --detach <临时目录> <被验版本>` 或复制被验产物，在独立副本里按该条 `counterfeit` 真改坏实现，再用对应的测试命令验证。先确认原实现上该测试跑绿。改坏后测试必须因目标断言失败而变红，启动失败或环境错误须排除后重跑。测试仍绿就报 S1（`type: test`），`issues.checks` 填 `counterfeit:<ticket>:<accept>`，其中 `accept` 是票面 `accept[].name`，`root_cause` 按问题事实填写。

在分片顶层加 `counterfeit_runs: [{ticket, accept, mutation, test, result: red|green, evidence}]`。只登记本片实际运行的条目，`mutation` 写实际修改，`test` 写实际命令，`evidence` 是非空的 `[{path, sha256}]`，保留能核对变更和测试结果的日志。将这些证据保存到临时副本外，用完移除临时 worktree 或产物副本。严禁修改 integration，正式 QA 用真实版本并单独记录证据。配置 `counterfeit_min` 时，full 分片合计至少覆盖该数量的不同断言。

完成规定范围后停止；范围外建议记账，不继续追挖。被打断先保存已完成的工作，未完成级标 error/blocked；同一 run 可补完分片，但提交 merge 后不要再改证据。主会话负责 merge 与状态更新。

## recheck 模式（binding.mode = "recheck"）

用于返工轮和符合条件的修补阶段首轮。只有一个分片，两级：

- `REPLAY`：在锁内按 `binding.required_checks.REPLAY` 执行。并行项目重放所有阶段的 `<accept_root>/` 和 `<regression_root>/`，逐测试文件记录结果。串行项目原样重放本阶段 L0、本阶段和波及票的去重验收命令，以及已配置的回归目录。写实际断言数，失败的检查需关联 issue。
- `IMPACT`：`binding.recheck_scope.tickets` 列出的票（改动波及的票），按 `required_checks.IMPACT` 逐条亲自复查：从真实入口操作，对照 PRD 验收句。`changed_files` 是本次改动的全部文件。

open S0/S1 的复验规则和 full 一样：每条给 retests，或者作为仍存在的问题列出。recheck 无需运行 counterfeit，也不替代交付前的完整独立验收。
