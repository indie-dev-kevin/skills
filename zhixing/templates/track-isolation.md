# 轨隔离四件套 checklist（W0 必做）

> **worktree 只隔源码，隔不了运行时。** 四轨并行会死在共享资源上——不是「可能」，红队 15 条里 #1/#2/#9/#12 是同一张补丁：不在 W0 建轨隔离，四轨第一波就以「boot fail / 加载对方半成品产物 / 断言踩空」当场教做人。
>
> 本文件逐项给隔离方案（占位命令，Maven/docker-compose 只作示例，**按栈替换**）。**做不到全隔离，就诚实把「验证栈」建成容量 1 的资源锁，串行发放，别吹假并发**（见文末「退路」）。

---

## 为什么 worktree 不够（一句话）

`git worktree` 给每轨一份独立源码目录，subagent cwd 固定在自己轨，物理上碰不到别轨的**文件**。但编译产物、DB、缓存、端口、迁移历史表、真机设备——这些运行时状态是**全机共享**的。一轨 install / migrate / flush / 挂设备，别轨当场受影响。隔离必须补到运行时。

---

## 四件套逐项

> checklist 勾选口径：每项三段——**为什么会撞**（红队实证）→ **隔离方案**（占位命令）→ **验证命令**（退出码 0 = 隔离到位）。五项全绿才可开四轨。

### ① 包仓库隔离

**为什么会撞**
worktree 隔了源码，隔不了本地包仓库。若运行时加载的是「本地包仓库里的已发布产物」而非「当前 worktree 的编译输出」，那么 **A 轨 `<install 命令>` 装进共享仓库的半成品产物，会被 B 轨在起服务时加载**——B 轨明明没动 A 轨的代码，却跑着 A 轨没写完的版本。这是「共享包仓库互相投毒」，红队 #1 实证：某栈 `run` 命令加载的是本地仓库里的 jar 而非 `target/classes`，一轨 install 后别轨 boot 就吃到半成品 jar。

**隔离方案**（占位）
每轨独立本地包仓库目录：
```bash
# 示例（Maven，按栈替换 npm/pnpm store、pip、go mod cache 等）：
#   -Dmaven.repo.local=code/wt/<TRACK>/.m2
# spawn 每轨 subagent 时把「独立仓库路径」注入构建/运行命令，绝不让两轨共用一个 <包仓库根>
export TRACK_REPO="code/wt/<TRACK>/<包仓库目录>"     # 每轨一份，terminal 全生命周期带着
mkdir -p "$TRACK_REPO"
# 所有 install / build / run 命令统一加「指向本轨仓库」的参数
<install 命令> --<仓库路径参数>="$TRACK_REPO"
<run 命令>     --<仓库路径参数>="$TRACK_REPO"
```

**验证命令**
```bash
# 断言：两轨仓库路径不同、且当前进程用的是本轨那份
test "$(realpath code/wt/TRACKA/<包仓库目录>)" != "$(realpath code/wt/TRACKB/<包仓库目录>)" \
  && echo OK-REPO-DISTINCT || { echo FAIL-REPO-SHARED; exit 1; }
# 可选强证：本轨 install 后，别轨仓库里那个产物的 mtime 不变（没被投毒）
```

---

### ② DB / 缓存隔离

**为什么会撞**
四轨共用一套 DB + 缓存实例时：
- 一轨跑迁移写进共享历史表 → 别轨 boot 时 validate 报「applied-but-not-resolved」直接失败（见 ④）。
- 一轨跑「清缓存 / reseed 全库清灌」脚本，别轨正在跑的集成断言当场踩空（红队 #12：reseed 是全库清灌，任一轨 reseed，别轨 L1 断言当场变盘）。
- seed 数据互踩：A 轨造的测试数据被 B 轨的 reseed 冲掉。

**隔离方案**（占位）
每轨独立容器 + 独立端口 + 独立 schema + 缓存独立 db index / namespace：
```bash
# 示例（docker-compose，按栈替换）：用 project 名隔离整套容器
export COMPOSE_PROJECT_NAME=track_<x>                 # 独立容器组，端口在 compose 里按轨错开
<容器编排工具> -p "$COMPOSE_PROJECT_NAME" up -d
# DB：每轨独立 schema/database（名字带轨号），迁移各自建各自的历史表
#   <DB_NAME>=app_track_<x>   <DB_PORT>=33<xx>
# 缓存：每轨独立 db index 或 key 前缀
#   <CACHE_DB_INDEX>=<x>      或   <CACHE_KEY_PREFIX>=track_<x>:
# 把上述四个值注入本轨 subagent 的运行配置（数据源 URL / 缓存连接）
```

**验证命令**
```bash
# 断言：两轨 DB 端口不同（各自容器起来了）
test "$(<查本轨DB端口>)" != "$(<查别轨DB端口>)" && echo OK-DB-ISOLATED || { echo FAIL-DB-SHARED; exit 1; }
# 断言：本轨 reseed 不影响别轨——本轨清灌后，别轨一行标记数据仍在
<在别轨DB插一行哨兵> ; <本轨跑reseed> ; <查别轨哨兵是否还在> || { echo FAIL-RESEED-CROSS-WIPE; exit 1; }
```

---

### ③ 应用端口隔离

**为什么会撞**
每轨跑 L1/L2 都要起一个应用实例验证。四轨都绑同一个默认端口 → 第二轨起服务 `address already in use` 直接挂；或更隐蔽——绑上了但连到的是别轨那个实例，断言测的是别人的进程。

**隔离方案**（占位）
应用端口按轨错开，**默认端口永远留给用户**：
```bash
# 约定：<默认端口>（如 8080）绝不占——那是用户本地手动起服务用的
# 每轨 server.port 错开：TRACKA=<默认端口+1>  TRACKB=<默认端口+2> ...
export TRACK_APP_PORT=<默认端口+轨号偏移>
<run 命令> --<端口参数>="$TRACK_APP_PORT"
```

**验证命令**
```bash
# 起服务前先查本轨端口没被占（被占 → 不是撞车就是残留进程，先查清再起）
lsof -i :"$TRACK_APP_PORT" >/dev/null && { echo FAIL-PORT-BUSY; exit 1; } || echo OK-PORT-FREE
# 断言：默认端口没被任何轨占用（守住用户的位）
lsof -i :<默认端口> >/dev/null && { echo FAIL-OWNER-PORT-STOLEN; exit 1; } || echo OK-OWNER-PORT-SAFE
```
> 长进程跑完主动关**自己起的那个**端口，别关基础设施容器（那是长期跑的）。

---

### ④ 迁移时间戳隔离

**为什么会撞**
数据库迁移工具普遍「按版本顺序应用未跑过的迁移 + 校验已应用迁移的 checksum」。共享一张迁移历史表时有两个血案：
- **并行 boot 必炸**：A 轨先起、其迁移写进共享历史表；B 轨随后起，B 的 classpath 里没有 A 的迁移文件 → validate 报「applied-but-not-resolved」→ **boot 直接失败**。反过来 B 时间戳小于库内最大版本 → 严格顺序模式拒跑。**撞号从来不是核心问题，同一张历史表的 validate/顺序才是**——所以隔离 schema（见 ②）是根治。
- **合流改文件名 = 改已应用迁移 = checksum 血案**：开发期迁移已在本轨库 apply 过；若合流时再改文件名/版本号「统一取合流当天时间戳」，就是改已应用迁移，checksum mismatch，下次 boot 失败。

**隔离方案**（占位）
- **时间戳 spawn 时发放、终身不改**：调度器在 spawn 每个 ticket 时发一个迁移版本槽（写进 prompt 动态参数），ticket 不自己猜段位、合流也不回改。并行轨间因**模块段互斥**永不撞号，同轨串行因**调度器发槽**永不撞号。
```bash
# spawn 时注入（占位）：调度器查本轨/本模块已用最大版本 → 发下一个槽
export MIGRATION_VERSION="<yyyyMMddHHmm 或本栈版本格式>"   # 发死，subagent 不许改
# 迁移文件名固定用这个版本，一旦写入本轨库、终身不再改名/改内容
```
- **integration 合流库用 reseed 快照从零重放全部迁移**验全局顺序——这才是「顺序对不对」的真检法，不是靠改文件名对齐。

**验证命令**
```bash
# 断言 1：本轨迁移文件已 commit（未 commit 的迁移会在从干净源码重建时丢失）
git status --porcelain -- <迁移目录> | grep -q . && { echo FAIL-MIGRATION-UNCOMMITTED; exit 1; } || echo OK-COMMITTED
# 断言 2（合流库）：reseed 快照从零重放全部迁移无报错、全局顺序通过
<在合流库跑：清库 → 重放全部迁移> && echo OK-MIGRATION-REPLAY || { echo FAIL-MIGRATION-ORDER; exit 1; }
# 断言 3：已应用迁移文件内容未被改动（checksum 一致，无「改已应用迁移」）
<校验历史表 checksum vs 文件> || { echo FAIL-CHECKSUM-MISMATCH; exit 1; }
```

---

### ⑤ 设备槽隔离

**为什么会撞**
真机 / 模拟器 / 开发者工具是**单例设备**，容量 1：
- 两个 worktree 的构建产物不能同时挂同一个开发者工具实例。
- 移动端 automator 本身脆（console 挂死 / 孤儿进程 / 构建重置应用 id）。
- 设备被并发挤压 → 移动端 L2 退回 H5 替身，而 H5 正是 D 类假绿的原产地（真机差异高危 pattern：静态 prop 丢失、动态 key 绑定、barrel import 漏注册等——H5 绿真机死）。红队 #9 实证。

**隔离方案**（占位）
把真机/设备建成**容量 1 的资源边**，命中真机高危 pattern 的 ticket 排波时自动打散：
```bash
# 设备槽 = 一把全局锁（占位；lockfile / 目录锁 / flock 均可）
DEVICE_LOCK="<锁路径，如 doc/waves/.device-slot.lock>"
# 取槽：拿不到就等下一波，绝不两个 ticket 同挂一台设备
<acquire-lock "$DEVICE_LOCK"> || { echo DEVICE-BUSY-DEFER-NEXT-WAVE; exit 2; }
#   ...跑本 ticket 的真机 L2...
<release-lock "$DEVICE_LOCK">
# 调度器侧：命中「真机高危 pattern」的 ticket 视为占设备槽 → 同波不并发，打散到不同波
# 接受「移动端轨 L2 串行化」并把它计入波长估算，别假设移动端也能四路并发验
```

**验证命令**
```bash
# 断言：同一时刻设备槽最多一个持有者
test "$(<统计设备锁持有数>)" -le 1 && echo OK-DEVICE-EXCLUSIVE || { echo FAIL-DEVICE-CONTENTION; exit 1; }
```

---

## 五项汇总 checklist

| # | 隔离项 | 隔离手段（占位） | 验证退出码 0 |
|---|---|---|---|
| ① | 包仓库 | 每轨独立本地仓库路径，注入所有 install/build/run | 两轨仓库路径不同 + 别轨产物未被投毒 |
| ② | DB/缓存 | 每轨独立容器 project + 端口 + schema + 缓存 index/前缀 | 端口不同 + 本轨 reseed 不冲别轨哨兵 |
| ③ | 应用端口 | 按轨错开，默认端口留给用户 | 本轨端口空闲 + 默认端口无人占 |
| ④ | 迁移时间戳 | spawn 发死终身不改；合流库 reseed 从零重放验顺序 | 迁移已 commit + 重放顺序过 + checksum 一致 |
| ⑤ | 设备槽 | 容量 1 资源锁；高危 pattern ticket 打散到不同波 | 同时刻持有者 ≤ 1 |

**五项全绿 = 可开四轨。任一项做不到 → 走下面的退路，别开四轨。**

---

## 退路：做不到全隔离，就诚实建成容量 1 的资源锁

隔离要真金白银的工程投入（独立容器、独立仓库、独立 schema）。**如果某一项这一轮建不起来，不要假装四轨并行**——那只会在第一波用 boot fail / 投毒 / 踩空的方式暴露。诚实做法：

- 把「验证栈」（DB + 缓存 + 应用实例 + 设备）整体建成**容量 1 的一等资源锁**：同一时刻只有一个 ticket 能进「起服务跑 L1/L2」这一段，其余就绪 ticket 排队等锁。
- 调度器如实按「验证栈容量 = 1」建模真实并发上限——代码可以四路并写，但**验证串行**，波长按串行验证估算，别把纸面波数写成真实吞吐。
- 这样至少不会假绿、不会互相投毒；等 W0 把某一项隔离真正补上，再把该资源的容量从 1 提到 4。

> 一句话：**能隔就隔到四；隔不动就诚实锁到一。最忌讳的是不隔又吹四轨。**

---

## 项目实例

具体隔离配置（本地仓库路径 / compose project 命名 / schema 命名 / 端口段 / 迁移版本格式 / 移动端设备槽）按项目写。可执行脚手架见 `~/.claude/skills/zhixing/scripts/track_setup.sh`（stub，按栈实例化）。
