---
name: yanshou
description: 软件项目验收（接活流程里执行之后）。触发词——用户说"验收 / 处理验收问题 / 甲方提的问题 / 看看表里的新问题 / 写回表格"，或输入 /yanshou（Codex 下 $yanshou）。甲方在一张在线表格（默认飞书电子表格）里提问题和调整，AI 拉取、复述、分类、批量修复、独立复核、部署，再在表格里写三种结论之一：已处理 / 待您确认 / 未解决。逻辑全局，平台按项目配置 doc/yanshou.json。老项目已有自己的验收流程的，继续用原来的。
---

# 验收 yanshou（release 2026-11-24）

读者是执行这个 skill 的模型（Claude、Codex 或其他）。照 `next` 返回的 `action` 找到第 4 节对应的一节，按顺序执行。

## 1. 术语（全文只用这些词，意思固定）

| 键 | 定义 |
|---|---|
| `root` | 项目根。命令一律 `--root <root>` |
| `表格` | 甲方提问题的那张在线表格，一行一个问题。`doc/yanshou.json` 的 `url` + `sheet` |
| `ai_write` | 表格里 AI 唯一可写的列（"处理情况"）。别的列一律不写 |
| `条目` | 台账里的一条，`key` = 行内容指纹；一行拆成多条时为 `<指纹>.2`、`.3` |
| `台账` | `qa/yanshou/ledger.jsonl`。只能通过 `yanshou.py` 写，不手改 |
| `class` | 条目的类：`bug` 功能缺陷、`ui` 体验/UI、`tweak` 需求调整、`clarify` 口径待定、`not_a_bug` 现状正确、`device` 只能真机 |
| `stage` | 条目的状态，只能取：`new` `triaged` `fixing` `fixed` `verified` `deployed` `written_back` `confirmed` `clarify` `wont_do` `not_a_bug` `reopened` `risk_accepted` |
| `复述卡` | JSON 文件 `{"text": 用自己的话复述问题, "shot_details": 截图里有、描述里没写的内容}` |
| `独立复核` | 每条派一个全新上下文的复核者，默认怀疑，用 `templates/clean-qa-item.md`。Claude Code 里把 `tongchou/clean-qa.md` 复制到 `~/.claude/agents/` 当子 agent 用，其他环境用 tongchou 的 `dispatch.py review` |
| `结论` | 写进 `ai_write` 的三种之一：`已处理：` / `待您确认：` / `未解决：` |
| `executor` | 写代码的一方，同 zhixing：Codex 在独立 worktree 里改 |

## 2. 命令

```bash
Y="python3 $HOME/.claude/skills/yanshou/scripts/yanshou.py --root <root>"
$Y init [--title <标题>]       # 按配置建表（已有 url 则跳过）
$Y check                       # 校验配置
$Y pull                        # 拉取表格：新行建条目、取截图、读"复测"和"甲方答复"
$Y next                        # 下一步做什么
$Y show --row <N> | --key <K>
$Y ledger set --key <K> [--class C] [--restate-file F] [--stage S] [--evidence F]... [--regression F]
              [--ticket T] [--req R] [--cr CR] [--decision D] [--question Q] [--blocked-reason B]
              [--audit PASS|FAIL|PARTIAL|NEEDS_VISUAL|NEEDS_CLARIFY --audit-report F] [--deploy-log F]
              [--note N] [--reply-seen] [--changed-seen]
$Y ledger split --key <K>      # 一行里有多个问题时拆出一条
$Y writeback --row <N> --kind 已处理|待您确认|未解决 --text '<结论>'
$Y accept-risk --key <K> --by <授权人> --note '<≥30 字>'
$Y report [--period acceptance|maintenance]
```

所有命令输出 JSON。判断只看 JSON 字段。退出码：0 成功；1 被拒绝（读 stderr 的 `[error]`，按提示补齐再试）；3 需要处理的停止点。

## 3. 启动（每个项目一次）

1. 复制 `templates/yanshou.json` 到 `<root>/doc/yanshou.json`，填 `platform`、`sheet`、`verify_channels`、`device_only`、`deploy`。已有甲方表格就填 `url` 和 `columns`；没有就留空 `url`。
2. 没有表格：`$Y init`。返回的 `url` 交给用户发给甲方（共享权限由用户在飞书里设）。
3. `$Y check` 通过。
4. 确认 `.gitignore` 含 `qa/yanshou/shots/` 和 `qa/yanshou/work/`（截图可能含甲方数据）。
5. 循环：`$Y next` → 按 `action` 处理 → 再 `next`。直到 `wait_client` 或 `acceptance_complete`。

## 4. 每个 action 怎么做

### `init_required`
执行第 3 节第 2 步。

### `pull`
`$Y pull`，然后 `next`。

### `triage`（`items`：新条目、重开条目、甲方改过描述的条目）
对每一条：
1. `show --key`，打开 `shots` 里的每张截图。**有截图必须看过才继续**。
2. 一行里有几个独立问题，就 `ledger split` 几次，每条各自处理。
3. 按 `templates/restate-card.md` 写复述卡。
4. 定 `class`（判断规则见 `templates/restate-card.md`）。不判断合同内外，不因为"不在合同里"拒绝。
5. `ledger set --key K --class C --restate-file <卡> --stage triaged`。被拒就按 `[error]` 改。
6. 有 `--req`、`--ticket` 能对上的就一起填（`bug` 必填 `--ticket`，供漏网统计）。

### `answer`（甲方在"甲方答复"列答了）
1. 读 `reply`，按答复更新 `doc/decisions.yaml` 里对应 `decision` 的决定字段（`decided_*` 由人填的规则不变：甲方的答复原文即人的决定，记 `decided_by: 甲方`）。
2. 按答复定新的 `--class`（`bug` / `ui` / `tweak` / `device`；答复说明现状就对 → `not_a_bug`），`ledger set --key K --reply-seen --class <C> --stage fixing`（`not_a_bug` 则 `--stage not_a_bug --evidence …`）。答复看不懂 → 重新 `--question` 再问一次（`--stage clarify`）。

### `writeback`（`items[].kind` 给出这一行现在能写的结论）
按 `kind` 写一句，`$Y writeback --row N --kind <kind> --text '<结论>'`：

| kind | 写法 |
|---|---|
| `已处理` | `已处理：<改了什么，一句>；请在 <页面> <复测什么>`。`not_a_bug` 写清现状为什么是对的、请用什么账号或数据看。`device` 写明"请在真机上测 <哪种硬件、测什么>" |
| `待您确认` | `待您确认：<问题>？<做法 A 的结果>，<做法 B 的结果>；目前先按 <X> 做` |
| `未解决` | `未解决：<为什么没解决>；<接下来怎么办或需要什么>` |

- 一格不超过 300 字，不换行（用分号连接），不写"已收到""处理中"。
- 脚本会检查条件、写入、换一条路径回读。回读不一致退出 1：去表格看那一格，重写。

### `fix`（`by_class`：按类列出待修条目）
- **`bug`**：
  1. 在 `<regression_root>/` 写一条能复现问题的回归测试，在当前测试环境跑，确认是红的。
  2. 按 zhixing 的 `templates/codex-impl-task.md` 写任务书（验收测试和回归测试列为只读），派 executor 在 `fix/yanshou-<key>` worktree 里修。`touches` 不冲突的条目同时派，上限 3。
  3. 一次一条：rebase → 确认没改测试文件 → `merge --no-ff` → 构建 → 回归测试和相关验收测试全绿。
  4. `ledger set --key K --stage fixing`（派出时）→ `--stage fixed --evidence <合并与测试输出>` → `--stage verified --evidence <测试输出> --regression <回归测试>`。
- **`ui`**：同 `bug` 的 2–3 步，不要求回归测试。截修复后的图，与甲方截图放一起作为 `--evidence`。
- **`device`**：能自动化的部分（H5、开发者工具 automator）照 `ui` 做；做完 `verified`。
- **`tweak`**：
  1. 按 xuqiu §6.1 分：**小调整**（绝大多数）在决策账记一条（`decisions.py decide/supersede`，甲方在表里说的就是 `--by 甲方`），同一批里直接改 PRD / 蓝图正文；**范围级变更**另在 `doc/change-log.md` 记 `CR-YYYYMMDD-NN`。不出商务变更单，不判断合同内外。
  2. 出 ticket，交给 zhixing 执行（并行、红灯锁定的验收测试照旧）。
  3. `ledger set --key K --decision <D>`（或 `--cr <CR>`）`--stage fixing`；ticket done 后 `--ticket <T> --stage fixed --evidence <accept 输出>` → `--stage verified`。
- **`clarify`**：在 `doc/decisions.yaml` 登记问题和默认做法 → `ledger set --key K --decision <D> --question '<有哪几种做法、各自结果、先按哪种做>' --stage clarify`。然后按默认做法继续：之后改 `--class` 再走对应流程。
- **`not_a_bug`**：用真实接口、数据库或真机复现，证明现状符合 PRD 或决策账（读代码不算）→ `ledger set --key K --stage not_a_bug --evidence <复现输出>`。
- **做不了 / 做不好**：`ledger set --key K --stage wont_do --blocked-reason '<原因>'`。

### `audit`（`items`：`fixed`/`verified` 未复核、`not_a_bug` 未复核）
每条派一个独立复核（`templates/clean-qa-item.md`），把它的原始输出存成文件：
`ledger set --key K --audit <verdict> --audit-report <文件>`。
- `PASS` 才算过。`fixed` 的条目复核 PASS 后先 `--stage verified`。
- `FAIL` / `PARTIAL` → `--stage fixing`，把复核输出原样交回 executor。
- `NEEDS_VISUAL` → 主会话自己用浏览器或开发者工具看清它要求看的东西，补证据后重新复核。
- `NEEDS_CLARIFY` → 按 `clarify` 处理。

### `deploy`（`items`：已复核 PASS 的 `verified`）
用 `doc/yanshou.json` 的 `deploy.command` 部署到测试环境，跑 smoke。成功后每条：
`ledger set --key K --stage deployed --deploy-log <部署输出>`。

### `root_cause`（同一条被甲方打回两次）
1. 读该条所有 `notes`、两次的 `audit` 报告和证据，找出上一轮为什么判断错了。
2. 写根因说明（`qa/yanshou/work/rootcause-<key>.md`），对相关 ticket 跑一次完整的验收测试。
3. 修复后的独立复核要派**两个**独立复核，都 PASS 才 `--audit PASS`（两份报告合成一个文件）。
4. `ledger set --key K --stage triaged --note '<根因一句>'`，再走正常流程。

### `wait_client`
表格里每一行都在等甲方复测或答复。停下，告诉用户 `waiting` 里的行数。下次被叫起时先 `pull`。

### `acceptance_complete`
全部条目 `confirmed` 或 `risk_accepted`。跑 `$Y report`，把 `escapes_by_ticket`（漏网统计）写进 `doc/retro.md` 的"执行漏掉的问题"一节，然后进入交付结款。维护期（`period: maintenance`）只报告本批关闭。

## 5. 规则

- 表格只写 `ai_write` 这一列，只写三种结论。处理中的条目不写任何东西。
- 写 `已处理` 的前提只有机器条件：已部署到测试环境 + 独立复核 PASS（`not_a_bug` 为复现证据 + 复核 PASS）。不需要用户逐条或逐批批准。
- 不判断合同内外，不以"合同没写"为由拒绝或拖延。甲方要的调整都按 `tweak` 做；要不要额外收费由用户自己决定。
- 改了口径或行为的条目（`tweak`、`clarify` 答复后、`bug` 发现文档写错），同一批里改 PRD / 蓝图**正文**并 `decisions.py closing --mark`；不叠补丁。每批写回后跑 `~/.claude/skills/xuqiu/scripts/doc_lint.py --root <root>`，有错误先修（xuqiu §6）。
- 有截图没看过，不许定类；没有复述卡，不许动代码。
- 主会话不写业务代码；executor 不改验收测试、回归测试和台账。
- 共享测试环境上的命令通过 zhixing 的 `workflow.py run/stamp/accept` 执行；部署只用 `deploy.command`。
- `accept-risk` 只在用户明确说"这条接受"时调用，`--by` 写授权人。
- 停止点只有：`wait_client`、`acceptance_complete`、需要甲方材料或账号、不可逆操作超出授权。

## 6. 平台

| `platform` | 状态 | 说明 |
|---|---|---|
| `feishu_sheet` | 可用 | lark-cli，默认用用户本人身份（`identity: user`）；只支持电子表格，不支持多维表格 |
| `kdocs` | 计划中 | 金山文档 |
| `google_sheet` | 计划中 | 第一个谷歌项目时实现 |

新增平台：在 `scripts/adapters/` 加一个模块，实现 `read_rows / write_cell / read_cell / create`（`read_cell` 必须和 `write_cell` 走不同接口），在 `adapters/__init__.py` 登记。

## 7. 测试和改进

- 自测：`python3 ~/.claude/skills/yanshou/scripts/test_yanshou.py -q`（只用临时目录和 fake 适配器）。
- 事件记录在 `qa/yanshou/events.jsonl`。项目结束统计：每类条数、重开率、首次写回到甲方确认的时长、漏网统计，结论写进项目复盘。
