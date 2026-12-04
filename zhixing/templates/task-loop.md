# 任务档执行手册 —— 主会话怎么跑（②zhixing 的默认档，替代波次调度器）

> 这份是 `/zhixing` 主会话**照着做**的循环。不是伪代码、不是设计说明——每一步都有确切命令。
> 唯一运行时脚本 `~/.claude/skills/zhixing/scripts/task_state.py`；主会话自己就是调度器。

## 粒度（三层，别混）

| 层 | 是什么 | 完工时跑什么测试 |
|---|---|---|
| **ticket** | 一个功能点 | 自己的 `accept`（2-3 条轻量断言） |
| **任务 daily**（front-matter `phase`） | 多个 ticket 的集合 | ★ **干净 QA subagent 跑完整 L0-L3 + 返工循环** |
| 项目 | 多个任务 | 交付前最终验收演练 |

**完整测试只在任务边界做。** ticket 完工只自证关键链路没断——每个 ticket 都拉一轮完整 L0-L3
是把 QA 成本乘以 ticket 数，且单 ticket 的时间窗根本测不出跨 ticket 的集成问题（那正是任务级
QA 门存在的理由）。

## 为什么主会话能一个会话跑完（不靠 compact）

主会话全程只做三件事：**读 `task_state.py next` 的 JSON → 派 subagent → 记状态**。
所有重活（读代码、写代码、跑测试、看截图）都在**一次性 subagent** 里，它们的上下文
用完即弃，不回流主会话。所以主会话上下文增长极慢，D1 跑到 Dn 不炸。

compact 是**有损**的，只当极端兜底。真出意外（断线/超 token）也不怕：`state.json` 是权威，
新会话跑 `task_state.py next` 就从断点续，不用重放历史。

---

## 循环（照做）

### 0. 一次性：开工前

```bash
# 先 cd 到工作区根 <ws>（多阶段项目就 cd 进 doc-phase2/），路径全部自动探测
cd <ws>

# ① 结构体检（C1-C8）——不过不许开跑
python3 ~/.claude/skills/zhixing/scripts/dag_lint.py

# ② 需求覆盖体检——漏拆/镀金/priority 未填不许开跑
python3 ~/.claude/skills/xuqiu/scripts/coverage_lint.py --write-back

# ③ 权威锚点体检 + 基线快照——蓝图翻案的 impact 反查全靠它，缺基线 init 会拒绝
python3 ~/.claude/skills/xuqiu/scripts/authority_lint.py check
test -f authority/_snapshot.json -o -f doc/authority/_snapshot.json \
  || python3 ~/.claude/skills/xuqiu/scripts/authority_lint.py snapshot

# ④ 三个都绿才初始化状态（--state 写在子命令**之前**；init 会把基线摘要存进 state）
python3 ~/.claude/skills/zhixing/scripts/task_state.py init
```

> 上面都**不带路径参数**是有意的：脚本自己认两种布局（`<ws>/doc/…` 与 `<ws>/…`）。
> 只有在自动探测不到、或要跨目录操作时才显式传 `--ws <root>`。

任一红 → **STOP 回 ①xuqiu 修 ticket**，别在这层将就。lint 红了硬跑，就是把需求层的
问题带进实现层，改起来贵一个数量级。（③ 的例外：只是**缺快照**不算红，按上面命令
补打即可——但 `check` 报悬空锚必须回 ①修。）

> **可选：`doc/lint-profile.yaml`** —— 多系统项目（两个后端 / 官网独立栈）在这里按
> `system` 配各自的公共字段集，C5 的 DDL 检查才判得准。不配就全用默认集。

### 0.5 并发度：能并发就并发

目标是**工程执行完整**，不是压工期。所以：

- **任务内**：`next` 会把 touches 不冲突的 ticket 放同一批派出去，能并行的自动并行。
- **`touches` 写精确前缀**（`src/locales/**`），别写 `**/i18n/**` —— 以通配符开头的 glob
  定位不到子树，调度器只能悲观判「与一切冲突」，该 ticket 被迫全局串行。dag_lint C6 会提示。
- **任务之间必须串行**：那是 QA 门的边界，不是速度问题。
- **任务大小按「可独立验收的完整链路」切**，不按天数/工期切。

### 0.9 连续执行契约（★ 主会话的行为边界）

- 处理完一个 action **立即重跑 `task_state.py next`**，循环直到 exit 2（all_done）。
- **自愈型 action**（`out_of_sync` / `baseline_missing` / `phase_partial_done`）按 hint
  跑完命令就续跑，**不叫人**；**停机型**（`exception` / `blocked` / `inconsistent` /
  `blueprint_changed`）才中断向用户报。
- **唯一允许中断并向用户输出的**：停机型 action，以及 qa_gate / all_done payload
  集中带出的未决项（`pending_issues` 的 S0/S1、escalated、待抽验清单）。
- 非阻塞问题**不是**中断理由：`issue add` 记下继续跑（S0/S1 会在 qa_gate 被拦，
  S2/S3 推到 all_done——这就是「非阻塞问题最后一起抛」的机制）。
- **明令禁止**：「要我继续吗」「阶段性总结一下」这类输出——任务之间不停、不请示、
  不汇报。进度都在 state.json，用户要看会自己跑 `report`。

### 1. 主循环

```bash
python3 ~/.claude/skills/zhixing/scripts/task_state.py next
```

按返回的 `action` 分支：

#### `action: impl` —— 派实现

`spawn` 数组里每个 ticket 派**一个全新上下文的 subagent**（同批的可并发，已按 touches
去过冲突；`deferred` 的下一批再派）。**prompt 照 [templates/impl-subagent-prompt.md](impl-subagent-prompt.md)
拼**（PASS/WARN/STOP 三级自检 + ticket 正文全文）——WARN 不停机，落点是 `issue add`。

subagent 回来后：

```bash
# accept 全绿：--note 填 subagent 报的「坑与解法 3-5 行」（build-log/自媒体母稿的唯一来源）
python3 task_state.py set --ticket <T> --status done --note "<坑与解法>"
# subagent 报的 WARN 逐条落台账（不改 ticket 状态）
python3 task_state.py issue add --ticket <T> --severity <S0-S3> --type <类型> --title "…" --detail "…"
# accept 挂了 → 让同一 subagent 带失败输出自修，重跑；仍挂：
python3 task_state.py set --ticket <T> --status failed --note "<失败摘要>"
```

**自修上限 2 次**：第 2 次失败时脚本**自动把 ticket 转成 `escalated`** 并挂起
（同时自动记一条 S1 issue）——连撞 2 次说明是需求/口径问题不是实现问题，再修也是白修。

`escalated` 的语义：**挂起，不阻塞与之无依赖关系的 ticket**（依赖它的会被拦在 blocked/
phase_partial_done），QA 门会显式标注它未实现。
人决策后 `set --status pending` 重新入队（对应 issue 自动关闭），或改需求/删 ticket 后跑 `sync`。

#### `action: qa_gate` —— 任务完整测试（关键的一步）

本任务全部 ticket 落定。按 payload 的 `shards` 派**多个干净 QA subagent，按级分片**
（默认两片：`L0+L1` / `L2+L3`），prompt 照
[templates/qa-subagent-prompt.md](qa-subagent-prompt.md) 拼：

> **干净 = 全新上下文 + 不读实现方的 report / 解释 / 自评**。只给它：ticket 清单、
> 蓝图锚、**payload 里的 `qa_scope`**（来自 phase-plan.yaml——每轮 QA 拿同一份、
> 可 diff，「连红 2 轮」的信号才可比；没配则用模板里的通用 L0-L3 范围）。
> 理由：读了实现方的解释就会被它的思路带着走，同一个误读双双放行——L3 同源盲区。

> **为什么分片**：一个 agent 扛完 L0-L3，上下文能涨到几十万 token，中途一断整轮报废。
> 实测（2026-08-19 D1 第 2 轮）：单 agent 连撞三次 529，烧掉 3 小时零产出；换成两片
> 各自从零起，45 分钟跑完。**分片不是为了快，是为了跑得完。**
>
> 代价是运行时会互相污染，所以派单时**必须给每片发独占端口与独占运行根**，破坏性
> 场景（kill -9 / 断网 / chmod，通常在 L3）尤其。隔不开就改成串行分片——两片仍是
> 两个全新上下文，token 收益不变，只是不并行。同一轮 D1 有一条断言
> 「07:02 在 8791 上绿、07:12 在 8765 上红」，就是分片共用产出目录，伪装成 bug
> 骗走了一整轮返工。

每片把自己那几级的 audit JSON 落 `shards[].audit_path`
（`doc/waves/qa/<phase>-r<round>-L01.json` / `-L23.json`），**分片不写 verdict**。
跑完由程序合并——verdict 是算出来的，不是谁写出来的：

```bash
# 合并分片 → 规范 audit（缺级 / 重复认领 / 缺 evidence / auditor 非 independent 一律拒绝）
python3 task_state.py qa merge --phase <D>
```

合并结果里的 `verdict` 就是 set 的依据。**判红的开关只有严重度**：

> `verdict = PASS ⟺ 没有 S0/S1`。级的红绿也是**算**出来的——一级红当且仅当它名下
> 有标了 `"level"` 的 S0/S1；分片自己写的 `status` 只留作 `reported` 参考。
>
> 为什么改成这样：原先 verdict = 全级 status==pass **∧** 无 S0/S1，两套口径 AND
> 在一起，而松的那套（level status）是 agent 自由心证。实测 D1 第 2 轮，L0+L1 片
> 判了 `fail`，它报的 11 条**全是 S2/S3**——按台账口径这些本该推到 all_done，
> 却硬把整个任务拉回一轮返工。（拿真实的 D1-r2 两份分片重放新逻辑：verdict 由
> FAIL 变 PASS，16 条发现一条不少地进台账。）
>
> `type=harness`（长在检查工具上而非产品上）的 S0/S1 会被**自动压回 S2**，
> 原判级留在 `severity_reported`，merge 会把压了哪几条打印出来。

不分片的单 agent 模式仍然可用：它自己写 `<phase>-r<round>.json` 并填 verdict，
跳过 merge 直接 set。

```bash
# 全绿
python3 task_state.py set --phase <D> --status qa_passed
# 有问题：先把 QA 报的 issues 逐条 issue add，再
python3 task_state.py set --phase <D> --status qa_failed
```

payload 带 `pending_issues`（S0/S1 未决）时，这是**触点 b**——唯一允许在任务边界
中断向用户集中上报的时点。S2/S3 不拦，推到 all_done。

#### `action: qa_rework` —— QA 门没过

把 QA 报告的问题**派回 impl subagent** 修（每个问题给一个，或合并给一个，看关联度）。
修完**重跑整个 QA 门**（不是只验修的那几条——回归才是重跑的意义）。

⚠️ **只修 S0/S1。** S2/S3 和 `type=harness` 的一律留在台账等 all_done——顺手修它们
就是把「非阻塞」四个字作废，而返工的成本是**整轮 QA**，不是那一处改动。

⚠️ **轮数是有硬顶的**（`MAX_QA_SEQ`，默认 4，`rearm` 也突破不了），而且
**按磁盘上的 audit 文件数，不看 `qa_rounds`** —— 后者只在有人跑 `set --status
qa_failed` 时才 +1，派了 QA 却没跑 set 的那些轮对它不存在（T006 的 D1 磁盘七轮、
state 记 4 轮、rearms 0 次，`MAX_QA_ROUNDS` 一次都没响过）。撞顶只有两条出口：

```bash
# a) 人记名认下残留往前走（**不是** QA 通过，state 里记 human_override，永不混淆）
python3 task_state.py set --phase <D> --status qa_passed \
  --override-by 用户 --note "接受了哪些残留、为什么可以接受（≥30 字）"
# b) 回 ①xuqiu 改蓝图口径 / 重切任务
```

> 为什么要封顶（T006 D1 的实测账）：`MAX_QA_ROUNDS` 只管「连红」，`rearm` 把它归零
> 又不设累计上限，于是 D1 一路跑到**第 7 轮**。7 轮共报 **75 条**问题，其中
> **S0/S1 只有 3 条**，第 2、4、6、7 四轮一条都没有。轮数不封顶的时候，
> 「再验一轮」永远显得比「就此收手」更负责，而它是纯亏的。

#### `action: blocked` —— 本任务开不了工

返回的 `detail` 里每个 ticket 都带 `unmet_depends_on`（依赖是谁、它现在什么状态）。三种情况：
① 依赖在后面的任务 → **任务划分错了**，回 ①xuqiu 改任务计划（`dag_lint` C8 本该拦住）；
② 依赖是 `escalated`/`blocked` → 那条得先转人解决；
③ 依赖不存在 → `depends_on` 写错了 ticket id。
不要靠手工挪 ticket 绕过去——那是把计划的错藏进执行层。

#### `action: phase_partial_done` —— 自愈型：escalated 连坐收敛

剩余 pending ticket 的依赖**全部**是 escalated（骨架 ticket 挂了拖住一串）。按 hint
逐个 `set --ticket <T> --status escalated --note '依赖 <D> escalated 连坐'`（自动各记
一条 S1 issue），重跑 `next` 自然进 qa_gate——QA 报告显式标注全部未实现项。**不叫人**
（那一刻 qa_gate 的 S0/S1 上报本来就会把这批挂起集中抛出来）。

#### `action: out_of_sync` / `action: baseline_missing` —— 自愈型，处理完续跑

- `out_of_sync`：磁盘上有 ticket 未入 state（补拆后忘了 sync，历史事故：9 个 ticket
  永不派单且完工报告撒谎）→ 跑 `task_state.py sync` 并入，重跑 `next`。**不叫人。**
- `baseline_missing`：state 缺权威基线（存量项目升级后的预期状态，不是事故）→
  按 hint 跑 `authority_lint.py impact` 消化积压（有受影响 ticket 走 blueprint_changed
  流程）→ `sync` 重对基线 → 重跑 `next`。**不叫人。**

#### `action: blueprint_changed` —— 停机型（触点 c）

权威快照与开工基线不一致 = 蓝图/需求在执行期被改了。四步解除：
`authority_lint.py diff / impact` 看改了什么、波及谁 → **等用户确认权威版本** →
受影响 ticket 逐个 `set --status stale` → `sync` 重对基线 → 续跑。
（改完权威后要先 `authority_lint.py snapshot` 打新快照，sync 才有东西可对。）

#### `action: exception` —— 停手叫人

`kind=gate_red_2x`：任务 QA 门连红 2 轮。连红说明问题不在单个 ticket 的实现，
而在蓝图/口径/任务划分，继续自动返工是浪费。

**人拍板之后**（改了蓝图口径 / 重写了断言 / 认了某几条是已知边界），用记名命令
重新武装闸门，然后照常续跑：

```bash
python3 task_state.py rearm --phase <D> --reason "<用户拍板的原话>"
```

- ★ **主会话不许在自动循环里自己调这条** —— 那等于把「连红 2 轮就停手」这个闸门
  拆了，`MAX_QA_ROUNDS` 形同虚设。它只在用户明确拍板后由人触发。
- 它做三件事：`qa_rounds` 归零（`next` 随即变回 `qa_rework`）、把理由和次数写进
  state 留痕（`report` 和后续 payload 都看得见）、**audit 文件名继续往前排**
  （`qa_seq` 单调递增），所以第 1、2 轮的原始证据不会被第 3 轮覆盖——
  「两轮红的是不是同一类东西」这个判断以后还查得回来。
- 同一个任务重新武装到第 2 次，脚本会警告：这时候基本不是实现问题了，
  回 ①xuqiu 看蓝图口径和任务划分。

#### `action: all_done` —— 固定收尾清单（五步，按序一次做完）

payload 已同屏带出全部未决：`escalated` / `pending_issues`（各级）/
`pending_acceptance`（qa_passed 但未人工抽验的任务）/ `rehearsal`（演练剧本）。

1. **清未决**：escalated 逐条决策；`issue list --undecided` 过一遍让用户逐条
   `issue decide`；`pending_acceptance` 批式真机抽验（30min-2h 一次做完，验完逐个
   `set --phase <D> --status accepted`）——抽验是异步旁路攒到这里，不在每任务后停。
2. **合分支 + push**：integration → staging（首个交付前先跑一次 aliyun-deploy 建管道）。
3. **部署 smoke**：跑 `ops/status.sh <env>`（aliyun-deploy 按项目产出的 runbook）。
4. **最终验收演练**：按 payload 的 `rehearsal` 剧本，照 qa-subagent-prompt.md 再派一个
   干净 QA subagent 跑全链路业务剧本。`rehearsal_missing` 时先补 phase-plan.yaml。
5. **client 模式**：把实耗一次性汇总回 ⓪/fangan 的 00-brief.md 估算表旁（估 vs 实）。

### 2. 中途变更

```bash
# 蓝图翻案 → 受影响的 ticket 置 stale（会自动把它所在的任务拉回来重跑 QA 门）
python3 ~/.claude/skills/zhixing/scripts/task_state.py set --ticket <T> --status stale --note "蓝图 §5.2 改了字段"

# 补了新 ticket / 删了 ticket → 增量并入，**保留已有进度**
# （sync 末尾会自动重算权威基线并留痕「基线已更新 xxxx→yyyy」——它是基线 re-arm 的唯一出口）
python3 ~/.claude/skills/zhixing/scripts/task_state.py sync

# 看进度（QA 轮次列会标出重新武装过几次）
python3 ~/.claude/skills/zhixing/scripts/task_state.py report
```

⚠️ **补了 ticket 一定要 `sync`**：`next` 只认 state 里的 ticket，新增的不 sync 就永远不会被派单
（漏了也有兜底：`next` 会报 `out_of_sync` 拒绝 all_done，但别依赖兜底）。
⚠️ **不要重跑 `init`**（会重置全部进度**和 open_issues 台账**，脚本已加 `--force` 保护）。

---

## 人在哪进场（收缩到 3 个）

> 依据：每日三人测被一期证据证明是 0.4% 留痕的形式闸门。真实拦截力来自
> 批式客户真机轮 + AI 的 live E2E/DB 对账。

| 触点 | 节拍 | 进场判据 |
|---|---|---|
| a) 批式抽验 | **异步旁路**：qa_passed 不等抽验即续跑下一任务；用户攒到方便时批测（30min-2h），验完逐个 `set --phase <D> --status accepted`；all_done 列出全部待抽验，交付前清零 | qa_passed + AI 已出抽验菜单（含 20% 随机页） |
| b) 决策点 | qa_gate / all_done payload 的 `pending_issues` 有 **S0/S1** 未决（escalated 自动并轨成 S1） | 事件触发，集中上报 |
| c) 蓝图变更确认 | `next` 返回 `blueprint_changed`（权威基线比对命中） | 该域 STOP，等人确认权威版本再继续 |

**仍拦不住的（诚实）**：蓝图和实现一起错、审美体感、真机硬件长尾。这三样是模型天花板，
靠触点 a/c + 客户批式真机轮兜，别假装能自动化掉。

---

## 什么时候不用任务档

任务档是**串行**的，适合绝大多数中小项目（也是 `/zhixing` 的默认）。只有同时满足下面
三条才考虑多轨并行档（见 `track-isolation.md`）：

1. ticket 数 > 60 **且** 交付期真的压不下来
2. 域之间跨域依赖边稀疏（< 15 条）
3. **愿意先付轨隔离四件套的工程成本**（独立包仓库 / 独立 DB 容器 / 端口错开 / 迁移独立 schema）

第 3 条是硬的：worktree 只隔源码隔不了运行时，不隔就开并行，第一波就会以
「boot fail / 加载对方半成品 / 断言踩空」收场。**做不到就老实串行，别吹假并发。**
