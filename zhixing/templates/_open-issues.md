# open_issues —— 非阻塞问题台账（格式规范）

> **载体是 `state.json` 的 `open_issues[]`，唯一写入口是 `task_state.py issue`。**
> 本文件是格式与分级的规范（沿用 实战项目一期实战验证过的 7 字段 + S0-S3），
> 不是台账本体——不要另建 md 文件记 issue，两套载体必然漂移。
>
> **闭环：AI raise → 用户原地拍板 → AI 批量执行**
> - impl / QA subagent 撞上**非阻塞**问题 → 主会话 `issue add` 记下，**继续跑不停机**
> - 阻塞问题（本 ticket 实现不下去）→ 当场 STOP 报用户，**不进台账**
> - `qa_gate` payload 自动带出 S0/S1 未决（触点 b，此时才允许集中上报）；
>   S2/S3 一律推到 `all_done` 的收尾清单一起抛
> - 用户看 `issue list --undecided` → 逐条 `issue decide --id N --decision a|b|c|拒绝|推V2`
> - AI 检测到决策已填 → 批量执行修改（doc / prompt / 蓝图 / 下游 ticket）
> - ticket 被 escalated 时自动记一条 S1（type=escalated）；set pending 重新入队时自动关闭
> - **`type=clarify` 的决策一旦 `issue decide`，同时登记/更新项目级 `doc/decisions.yaml`**（验收/维护期的现行口径唯一机器权威，③验收层的 restate-check 会自动查它）——state.json 的 open_issues 随任务结束而失效，口径不能跟着失效。执行期只在 state.json 记、验收期只在 decisions.yaml 记，**同一条口径不准两处都改**（以 decided_at 新者为准）

## 命令

```bash
# 记一条（不改 ticket 状态、不计 fix_attempts）
python3 ~/.claude/skills/zhixing/scripts/task_state.py issue add \
  --ticket WMS-SHIP-001 --severity S1 --type doc-drift \
  --title "prompt 写 t_farm_info 但蓝图 FIELD 锚是 sys_farm" \
  --detail "影响范围: WMS-SHIP-002/003 的表名引用；建议 a) 以蓝图为准改 prompt（推荐） b) 改蓝图"

python3 ~/.claude/skills/zhixing/scripts/task_state.py issue list --undecided
python3 ~/.claude/skills/zhixing/scripts/task_state.py issue decide --id 3 --decision a --note "以蓝图为准"
```

## 严重程度（S0-S3，判据来自一期 D1-D5 实际分布）

| 级 | 判据（满足任一） | 处理时点 |
|---|---|---|
| **S0** | 用户照说明书走主流程**卡死 / 拿不到东西 / 拿到错东西**；或本 ticket 让**下游 ticket 跑不通**（表名/字段名/API 路径不对） | qa_gate 拦住，必决 |
| **S1** | 影响**另一个 ticket** 的实现路径（字典 key 争议、escalated 挂起）；或主流程走得通但产出明显是坏的 | qa_gate 拦住，必决 |
| **S2** | 仅本 ticket 内 cosmetic / 命名 / 注释 | 推到 all_done |
| **S3** | 长尾优化 / V2 想法 | 推到 all_done，一般「推 V2」 |

> ⚠️ 原表只写了「跨 ticket 影响」，于是**用户那头真坏了**反而没有归宿，常被判成
> S2「本 ticket 内」。S0/S1 现在是两个维度的并集：**用户用不了** ∪ **下游跑不通**。
>
> ⚠️ **S2/S3 = 推到 all_done 一起清，不等于「再来一轮 QA」。** 判红的开关只有
> S0/S1；拿一堆 S2 把任务拉回重跑，是 D1 烧掉 7 轮的直接原因。

## 类型（--type）

| 类型 | 含义 | 一期典型例子 |
|---|---|---|
| `arch` | 跨 ticket 重复出现的架构问题（本该早期拍板） | 业务基类没抽 / 字典命名不一致 |
| `ux` | 按 prompt 字面实现但与原型/业务常识不符 | 4-tab 实际是合表 |
| `debt` | 单 ticket 范围内的代码细节 / 风格 | mapper 写法不一致 |
| `clarify` | 业务规则不明，需用户（或甲方）定口径 | 默认值是否甲方认可 |
| `doc-drift` | prompt / 蓝图 / DB 之间不一致 | prompt 表名与权威表不符 |
| `escalated` | ticket 连撞 2 次自动挂起（cmd_set 自动记，勿手填） | — |
| `harness` | **长在检查工具上、不长在产品上**：断言不够狠 / 闸门有洞 / 脚手架依赖执行顺序 | 「这条 accept 把实现改坏也照样绿」 |

> **`harness` 自动封顶 S2**（`issue add` 与 `qa merge` 两条路都压，原始判级留在
> `severity_reported`）。它们是真的，但拦不住用户用、也拖不垮下游 ticket。
> 由来：T006 的 D1 QA 门跑了 7 轮，第 6、7 两轮**一条 S0/S1 都没有**——找到的
> 全长在检查工具自己身上，而且一层比一层深（判据 → 自检 → 自检的测试 →
> 换台机器还灵不灵）。**一轮找到的东西全长在检查工具上，是收工信号不是深挖信号。**
>
> 代价说清楚：把一条真产品缺陷误标成 `harness` 就能绕过门。所以封顶时会**打印出来**、
> 原判级**留在台账里**。这是拿「误标可见」换「不再无限返工」，不是把洞盖上。

## 写 title/detail 的要求

- **title**：一句话说清「什么和什么对不上」，不写「有点问题」。
- **detail**：影响范围（file:line 或下游 ticket id）+ 建议方案 a/b/c + AI 推荐哪个。
  给用户的是选择题不是问答题——他只填一个字母。
