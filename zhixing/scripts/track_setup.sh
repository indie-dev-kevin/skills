#!/usr/bin/env bash
# track_setup.sh — 轨隔离运行时 setup（stub · 按栈实例化）
# =============================================================================
# 三件套之②zhixing 的 W0 一次性工件。worktree 只隔源码，隔不了运行时；
# 四轨并行会死在共享资源上（共享包仓库互相投毒 / 单 schema_history validate
# boot fail / 端口撞 / reseed 清库踩空别轨 L1）。本脚本为「一个 track」起一套
# 物理隔离的运行时，让该轨的 subagent 能独立 build / 起服务 / 迁移 / 跑 accept，
# 物理上碰不到别轨。四轨 = 对四个 TRACK 各跑一次本脚本。
#
# 对齐：SKILL.md §2「轨隔离四件套」+ templates/track-isolation.md +
#       红队补丁 #1（包仓库/端口/DB/缓存隔离）· #2（迁移独立 schema + 时间戳
#       spawn 时发死）· #12（reseed 清库互踩 → 每轨独立库）。
#
# -----------------------------------------------------------------------------
# 契约（调度器与本脚本之间，别改语义）
# -----------------------------------------------------------------------------
# 输入：
#   $1 = TRACK   轨/域 id（如 SYS/BRD/WMS/PLT/STR）。大小写规范由调度器保证。
#   环境变量（调度器注入，全部有默认，standalone 也能手跑）：
#     REPO_ROOT        项目根（默认：脚本上溯到的 git 顶层）
#     TRACK_BASE       各轨隔离根（默认：$REPO_ROOT/<代码目录>/wt）
#     BASE_APP_PORT    应用端口基线（默认 8081；8080 永远留给人，不发放）
#     PORT_STRIDE      每轨端口跨度（默认 10，容纳 app+db+cache+额外服务）
#     DRY_RUN          =1 只打印计划不落地（调度器 lint / 幂等自检用）
#
# 输出（供调度器 + subagent 消费）：
#   1) 落盘 $TRACK_DIR/.track-env —— 该轨全部运行时坐标（KEY=VAL，可被 subagent
#      `source` 或调度器解析）：TRACK / WORKTREE_ROOT / PKG_REPO / APP_PORT /
#      DB_PORT / CACHE_PORT / CACHE_DB_INDEX / COMPOSE_PROJECT / DB_SCHEMA /
#      MIGRATION_TS_SLOT_BASE。
#   2) stdout 末行打印一行 JSON 摘要（调度器/弱模型管家稳定解析）：
#        {"track":"WMS","app_port":8083,"db_port":13083,"compose_project":
#         "track_wms","schema":"track_wms","status":"ready|dry_run|error"}
#   3) 退出码：0=就绪 / 2=参数错 / 3=资源冲突（端口占用等，别静默覆盖）。
#
# 幂等：重跑同一 TRACK 必须收敛到同一套坐标、不重复建仓、不换端口。W0 一次建齐，
# 之后每次 cron 唤醒可空跑校验。STR/TRC 后入轨复用退役轨目录（补丁 #12）。
#
# 纯 bash + 通用 CLI（git / docker）。具体栈命令下沉到下面 TODO，别写进本骨架。
# =============================================================================

set -euo pipefail

# --- 0. 入参 + 端口分配（stack-agnostic，可直接用） -------------------------
TRACK="${1:-}"
if [[ -z "$TRACK" ]]; then
  echo "usage: track_setup.sh <TRACK>   (如 SYS/BRD/WMS/PLT/STR)" >&2
  exit 2
fi
TRACK_LC="$(echo "$TRACK" | tr '[:upper:]' '[:lower:]')"

REPO_ROOT="${REPO_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
# TODO[栈]: 若代码不在 repo 根（如 实战项目三仓库在 code/main/ 下），
#           把 TRACK_BASE 指到实际代码目录。
TRACK_BASE="${TRACK_BASE:-$REPO_ROOT/wt}"
TRACK_DIR="$TRACK_BASE/$TRACK"

BASE_APP_PORT="${BASE_APP_PORT:-8081}"   # 8080 留人，从 8081 起
PORT_STRIDE="${PORT_STRIDE:-10}"
# 轨序号 → 端口偏移。TODO[栈]: 用调度器发的稳定轨序号，别用哈希（哈希会撞）。
#   下面是占位映射；实例化时替换成「调度器分配的 track index」。
#   用 case 而非 associative array，兼容 macOS 自带 bash 3.2（无 declare -A）。
case "$TRACK" in           # TODO[栈]: 换成真实域 + 调度器分配的稳定序号
  SYS) IDX=0 ;;
  BRD) IDX=1 ;;
  WMS) IDX=2 ;;
  PLT) IDX=3 ;;
  STR) IDX=4 ;;
  *)
    echo "error: 未知 TRACK=${TRACK}，请在 case 里登记稳定轨序号" >&2
    exit 2 ;;
esac
OFFSET=$(( IDX * PORT_STRIDE ))
APP_PORT=$(( BASE_APP_PORT + OFFSET ))        # 应用端口，按轨错开
DB_PORT=$(( 13000 + BASE_APP_PORT + OFFSET )) # DB 端口，占位基线 13081...
CACHE_PORT=$(( 16000 + BASE_APP_PORT + OFFSET ))
CACHE_DB_INDEX="$IDX"                          # 缓存 db index 按轨错开（同实例也隔离）
COMPOSE_PROJECT="track_${TRACK_LC}"            # COMPOSE_PROJECT_NAME，隔离容器网络/卷
DB_SCHEMA="track_${TRACK_LC}"                  # 每轨独立 schema —— 补丁 #2 核心

# 迁移时间戳槽基线：spawn 时由调度器发放、终身不改（合流改文件名 = 改已应用迁移
# = checksum 血案）。这里只给「轨内起始槽」，调度器在此基础上 10 分钟自增发给
# 每个 ticket。TODO[栈]: 对齐迁移工具的版本号格式（时间戳 / 序号）。
MIGRATION_TS_SLOT_BASE="<迁移工具版本号基线-按栈填>"

# 端口占用预检：撞了别静默覆盖，退 3 让调度器降档或换槽。
for p in "$APP_PORT" "$DB_PORT" "$CACHE_PORT"; do
  if command -v lsof >/dev/null 2>&1 && lsof -i ":$p" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "error: 端口 ${p} 已被占用（TRACK=${TRACK}）；别覆盖，先查是谁在用" >&2
    [[ "${DRY_RUN:-0}" == "1" ]] || exit 3
  fi
done

echo "[track_setup] TRACK=$TRACK idx=$IDX app=$APP_PORT db=$DB_PORT cache=$CACHE_PORT schema=$DB_SCHEMA"
if [[ "${DRY_RUN:-0}" == "1" ]]; then
  echo "[track_setup] DRY_RUN=1，只打印计划不落地"
fi

# =============================================================================
# 隔离件 1/4：包仓库（补丁 #1）
#   否则 A 轨 install 的半成品被 B 轨加载（CLAUDE.md 实测：起服务加载的是
#   包仓库里的 jar 而非 target/classes）。每轨一份本地包仓库。
# =============================================================================
PKG_REPO="$TRACK_DIR/.pkgrepo"
echo "[1/4] 包仓库 → $PKG_REPO"
if [[ "${DRY_RUN:-0}" != "1" ]]; then
  mkdir -p "$PKG_REPO"
  # TODO[栈]: 让本轨所有构建命令都指向这个私有仓库，例如：
  #   maven :  build 时加 -Dmaven.repo.local="$PKG_REPO"
  #   node  :  独立 store —— pnpm config set store-dir "$PKG_REPO"（或每轨独立 node_modules）
  #   其他  :  对应包管理器的「本地仓库/缓存目录」参数
  # 关键：install/publish 也必须落到 $PKG_REPO，不能污染全局 ~/.<pkgtool>。
  :  # TODO 删除此行，填入实际写入 .track-env 供构建命令读取的逻辑
fi

# =============================================================================
# 隔离件 2/4：worktree（源码隔离，git 层）
#   每轨一套 worktree（多仓库项目 = 每仓库各一套），subagent cwd 固定在此，
#   物理上碰不到别轨文件。轨分支 track/<TRACK> 从 integration 切，不从上一日切。
# =============================================================================
WORKTREE_ROOT="$TRACK_DIR/src"
echo "[2/4] worktree → $WORKTREE_ROOT  (branch: track/$TRACK)"
if [[ "${DRY_RUN:-0}" != "1" ]]; then
  mkdir -p "$WORKTREE_ROOT"
  # TODO[栈]: 对项目每个 git 仓库建 worktree（单仓库项目就一次）：
  #   git -C <仓库> worktree add "$WORKTREE_ROOT/<仓库名>" -b "track/$TRACK" integration
  #   已存在则跳过（幂等）；integration 分支不存在时先 STOP 报调度器（别自建）。
  # 多仓库同构项目（如后端/前端/移动端三仓）循环建，保持目录同名。
  :  # TODO 删除此行，填入 worktree add 循环
fi

# =============================================================================
# 隔离件 3/4：DB + 缓存 独立容器（补丁 #1 #12）
#   每轨独立 compose project + 独立端口。否则：一轨 reseed 清库 → 别轨正跑的
#   L1 断言当场踩空；一轨 flush 缓存 → 别轨 L2 断言当场变盘。
# =============================================================================
echo "[3/4] DB/缓存容器 → project=$COMPOSE_PROJECT db_port=$DB_PORT cache_port=$CACHE_PORT"
if [[ "${DRY_RUN:-0}" != "1" ]]; then
  # TODO[栈]: 用项目的 compose 文件起该轨专属 DB/缓存，端口/schema 用上面算好的值。
  #   典型：
  #     COMPOSE_PROJECT_NAME="$COMPOSE_PROJECT" \
  #     DB_PORT="$DB_PORT" CACHE_PORT="$CACHE_PORT" \
  #     docker compose -f <compose文件> up -d <db服务> <cache服务>
  #   compose 文件里把端口写成 ${DB_PORT}:<容器内端口>，靠 env 注入错开。
  #   容量 1 的资源（真机/模拟器设备槽）不在这里起 —— 那是调度器的资源锁，
  #   命中真机高危 pattern 的 ticket 由调度器打散到不同波（SKILL.md §2 设备槽）。
  :  # TODO 删除此行，填入 docker compose up -d
fi

# =============================================================================
# 隔离件 4/4：迁移独立 schema（补丁 #2）
#   同一张 schema_history 上并行迁移 → validate-on-migrate 报
#   applied-but-not-resolved，boot 直接失败。每轨迁到自己的 schema。
#   时间戳 spawn 时发死、终身不改；顺序对不对由 integration reseed 快照
#   从零重放全部迁移验（不是靠开发库累积态）。
# =============================================================================
echo "[4/4] 迁移 schema → $DB_SCHEMA  (ts_slot_base: $MIGRATION_TS_SLOT_BASE)"
if [[ "${DRY_RUN:-0}" != "1" ]]; then
  # TODO[栈]: 在该轨 DB 里建独立 schema/database，并把迁移工具指向它：
  #   建库：  docker exec <该轨db容器> <db-cli> -e "CREATE DATABASE IF NOT EXISTS $DB_SCHEMA"
  #   迁移：  <迁移工具> 的连接串指向 $DB_PORT / $DB_SCHEMA（不共用全局库）
  # 不在此处跑迁移本身 —— 迁移随 ticket subagent 在自己轨内跑；这里只备好隔离容器。
  :  # TODO 删除此行，填入建 schema 逻辑
fi

# =============================================================================
# 落 .track-env + stdout JSON 摘要
# =============================================================================
ENV_FILE="$TRACK_DIR/.track-env"
if [[ "${DRY_RUN:-0}" != "1" ]]; then
  mkdir -p "$TRACK_DIR"
  cat > "$ENV_FILE" <<EOF
# 自动生成 by track_setup.sh —— 该轨全部运行时坐标。subagent source 本文件后
# 所有 build/起服务/迁移/accept 命令都用这些值，物理隔离别轨。别手改。
TRACK=$TRACK
WORKTREE_ROOT=$WORKTREE_ROOT
PKG_REPO=$PKG_REPO
APP_PORT=$APP_PORT
DB_PORT=$DB_PORT
CACHE_PORT=$CACHE_PORT
CACHE_DB_INDEX=$CACHE_DB_INDEX
COMPOSE_PROJECT=$COMPOSE_PROJECT
DB_SCHEMA=$DB_SCHEMA
MIGRATION_TS_SLOT_BASE=$MIGRATION_TS_SLOT_BASE
EOF
  echo "[track_setup] wrote $ENV_FILE"
fi

STATUS="ready"
[[ "${DRY_RUN:-0}" == "1" ]] && STATUS="dry_run"
# 末行 JSON 摘要（调度器/管家解析这一行，别读上面的日志）
printf '{"track":"%s","app_port":%d,"db_port":%d,"cache_port":%d,"compose_project":"%s","schema":"%s","status":"%s"}\n' \
  "$TRACK" "$APP_PORT" "$DB_PORT" "$CACHE_PORT" "$COMPOSE_PROJECT" "$DB_SCHEMA" "$STATUS"
