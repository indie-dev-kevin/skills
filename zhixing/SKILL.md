---
name: zhixing
description: 软件项目执行（接活流程里需求拆解之后）。触发词——用户说"执行 / 代码任务执行 / 开始执行 / 跑任务 / 按 ticket 跑"，或输入 /zhixing（Codex 下 $zhixing）。消费 /xuqiu 产出的 ticket、任务计划和 workflow.json。新项目（release 2026-09-22 + parallel 段）：调度者写验收测试，代码派给执行者（默认 Codex）在独立 worktree 里并行写，调度者串行验证合并，阶段末独立 QA，返工只补测。老项目按原状态继续，不迁移。
---

# 执行 /zhixing

## 定位工作区

- `<ws>` 是 `tickets/`、`waves/` 和 `phase-plan.yaml` 所在的目录。
- 优先用显式 `--ws`，其次用 `$ZHIXING_WORKDIR`。自动探测先看 `cwd/doc`，再看当前目录，最后用 `doc/`。多阶段项目进入对应阶段目录或显式传 `--ws`。
- 默认状态文件是 `<ws>/waves/state.json`。脚本收到 `--state` 时按指定文件读状态。

## 版本路由

- 公开版只带 2026-09-22 这一版。xuqiu 按 `templates/workflow.json` 生成的 `doc/workflow.json` 已经声明了它，新项目不用管路由。
- 已有 state 的 `workflow_version` 缺失或为 1，是更早的旧版项目，公开版不带旧版手册：停下来告诉用户。
- state 声明 `workflow_version: 2`，或无 state 时 `workflow.json` 声明 `schema_version: 2`，且对应文件的 `release` 为 `2026-09-22`，读 [2026-09-22 执行手册](versions/2026-09-22/SKILL.md)。全新项目也用这个版本。在途项目以 `workflow.json` 的 `parallel` 段决定是否启用并行、红灯锁定和返工复测。
- 遇到未知版本或状态无法解析时，停下并报告具体错误。

入口脚本 `~/.claude/skills/zhixing/scripts/task_state.py`、`dag_lint.py` 先按 state、没有 state 时按 `workflow.json` 转到对应版本的脚本。
