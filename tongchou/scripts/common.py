"""统筹 skill 的公共部分：读路由表、管理执行者池和点名、读密钥、找工作目录、记账本。

密钥：先看环境变量，再看 ~/.config/tongchou/keys.env（KEY=VALUE 一行一个，chmod 600）。
执行者池：先看 TONGCHOU_POOL，再看 ~/.config/tongchou/pool（不存在则默认 codex；可用 TONGCHOU_POOL_FILE 换路径）。
可用 TONGCHOU_KEYS_FILE 换密钥文件、TONGCHOU_ROUTING 换路由表。任何脚本都不打印密钥值。
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import yaml

SKILL_ROOT = Path(__file__).resolve().parents[1]
SHIMS_DIR = SKILL_ROOT / "shims"
ROUTING_FILE = SKILL_ROOT / "routing.yaml"
KEYS_FILE = Path(os.environ.get("TONGCHOU_KEYS_FILE", Path.home() / ".config" / "tongchou" / "keys.env"))
DEFAULT_POOL = "codex"
DEFAULT_POOL_FILE = Path.home() / ".config" / "tongchou" / "pool"
WS_DIRNAME = ".tongchou"
SUBCOMMANDS = {"batch", "verdict", "pending", "stats", "use", "restore", "pin", "unpin"}
READONLY_ROUTES = {"look", "read-long", "research", "review"}
PIN_FILENAME = "pin.json"
VERDICTS = ("pass", "rework", "reject")


def load_routing() -> dict:
    path = Path(os.environ.get("TONGCHOU_ROUTING", ROUTING_FILE)).expanduser()
    routing = yaml.safe_load(path.read_text(encoding="utf-8"))
    route_names = set(routing.get("routes", {}))
    for pool_routes in (routing.get("pools") or {}).values():
        if isinstance(pool_routes, dict):
            route_names.update(pool_routes)
    reserved = SUBCOMMANDS.intersection(route_names)
    if reserved:
        raise SystemExit(f"路由不能使用保留命令名：{', '.join(sorted(reserved))}")
    return routing


def pool_file() -> Path:
    return Path(os.environ.get("TONGCHOU_POOL_FILE", DEFAULT_POOL_FILE)).expanduser()


def read_pool_name() -> str:
    env = os.environ.get("TONGCHOU_POOL")
    if env is not None and env.strip():
        return env.strip()
    path = pool_file()
    if path.exists():
        val = path.read_text(encoding="utf-8").strip()
        if val:
            return val.splitlines()[0].strip()
    return DEFAULT_POOL


def validate_pool(pool: str, routing: dict) -> str:
    pools = routing.get("pools")
    if pools is not None:
        if not isinstance(pools, dict) or not pools:
            raise SystemExit("routing.yaml 的 pools 必须是非空字典")
        if pool not in pools:
            raise SystemExit(f"未知执行者池“{pool}”。可选：{', '.join(pools)}")
    elif pool != DEFAULT_POOL:
        raise SystemExit(f"未知执行者池“{pool}”（routing.yaml 未配置 pools）")
    return pool


def current_pool(routing: dict | None = None) -> str:
    pool = read_pool_name()
    return validate_pool(pool, routing) if routing is not None else pool


def write_pool(pool: str, routing: dict) -> str:
    validate_pool(pool, routing)
    path = pool_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pool}\n", encoding="utf-8")
    return pool


def effective_routes(routing: dict, pool: str | None = None) -> dict:
    active = validate_pool(pool if pool is not None else read_pool_name(), routing)
    routes = dict(routing.get("routes", {}))
    pool_routes = (routing.get("pools") or {}).get(active) or {}
    if not isinstance(pool_routes, dict):
        raise SystemExit(f"执行者池 {active} 的配置必须是路由字典")
    routes.update(pool_routes)
    return routes


def find_key(name: str) -> str | None:
    val = os.environ.get(name)
    if val:
        return val
    if KEYS_FILE.exists():
        for line in KEYS_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip().removeprefix("export ").strip() == name:
                return v.strip().strip('"').strip("'") or None
    return None


def get_key(name: str) -> str:
    val = find_key(name)
    if not val:
        raise SystemExit(f"缺少 {name}：export {name}=... 或写进 {KEYS_FILE}（chmod 600）。")
    return val


def route_workers(spec: str | dict) -> tuple[list[str], list[str]]:
    """返回路由的首选名单和额度兜底名单。"""
    if isinstance(spec, str):
        return [spec], []
    return spec.get("workers", [spec.get("worker")]), spec.get("fallback", [])


def resolve_worker_name(name: str, routing: dict) -> str:
    """点名时优先匹配简称，简称不区分大小写。"""
    aliases = routing.get("aliases") or {}
    workers = routing.get("workers", {})
    by_alias = {alias.casefold(): worker for alias, worker in aliases.items()}
    worker = by_alias.get(name.casefold(), name)
    if worker not in workers:
        raise SystemExit(f"未知执行者或简称“{name}”。简称：{', '.join(aliases) or '无'}；"
                         f"执行者：{', '.join(workers) or '无'}")
    return worker


def resolve(target: str, routing: dict, author: str | None = None, *,
            pool: str | None = None, pinned: str | None = None) -> tuple[str, str, dict]:
    """操作名或执行者名 → (route 名, worker 名, 路由选项)。"""
    routes = effective_routes(routing, pool)
    workers = routing.get("workers", {})
    if pinned is not None and pinned not in workers:
        raise SystemExit(f"点名的执行者 {pinned} 已不在路由表，请用 dispatch.py unpin 取消点名或换一个")
    if target not in routes:
        if target in workers:
            if pinned is None and workers[target].get("route_only"):
                raise SystemExit(f"执行者 {target} 仅通过兜底或 review 路由使用")
            return "", pinned if pinned is not None else target, {}
        raise SystemExit(f"路由表里没有“{target}”。操作：{', '.join(routes)}；执行者：{', '.join(workers)}")

    spec = routes[target]
    family = None
    if target == "review":
        if not author:
            raise SystemExit("交叉复核需要 --of <任务号> 或 --author <执行者>")
        family = workers.get(author, {}).get("family")
        if not family:
            raise SystemExit(f"无法确定作者 {author} 的 family，请检查路由表和 --author")
    opts = {} if isinstance(spec, str) else {
        key: value for key, value in spec.items() if key not in {"worker", "workers", "fallback"}
    }
    if pinned is not None:
        return target, pinned, opts

    primary, fallback = route_workers(spec)
    if not primary:
        raise SystemExit(f"路由 {target} 没有配置首选执行者")
    for name in (*primary, *fallback):
        if name not in workers:
            raise SystemExit(f"路由 {target} 指向不存在的执行者 {name}")
    if target == "review":
        primary = [name for name in primary if workers[name].get("family") not in (None, family)]
        fallback = [name for name in fallback if workers[name].get("family") not in (None, family)]
        if not primary:
            raise SystemExit(f"没有与作者 {author} 不同家的复核执行者")

    if fallback:
        opts["fallback"] = fallback
    if target != "review" and workers[primary[0]].get("route_only"):
        raise SystemExit(f"执行者 {primary[0]} 仅通过兜底或 review 路由使用")
    return target, primary[0], opts


def ws_dir(ws: str | None) -> Path:
    """统筹工作目录：<项目>/.tongchou。默认当前目录。"""
    root = Path(ws).expanduser().resolve() if ws else Path.cwd()
    return root if root.name == WS_DIRNAME else root / WS_DIRNAME


def read_pins(ws: Path) -> dict:
    path = ws / PIN_FILENAME
    hint = "请检查或用 dispatch.py unpin --all 清除"
    try:
        pins = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"project": None, "tasks": {}}
    except ValueError as error:
        raise SystemExit(f"无法读取点名文件 {path}：{error}。{hint}") from error
    if not isinstance(pins, dict) or not isinstance(pins.get("tasks"), dict):
        raise SystemExit(f"点名文件 {path} 格式有误，{hint}")
    entries = list(pins["tasks"].values())
    if pins.get("project") is not None:
        entries.append(pins["project"])
    for entry in entries:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(key), str) and entry[key] for key in ("worker", "label", "set_at")
        ):
            raise SystemExit(f"点名文件 {path} 格式有误，{hint}")
    return pins


def update_pins(ws: Path, task: str | None = None, entry: dict | None = None, *,
                clear_all: bool = False) -> None:
    path = ws / PIN_FILENAME
    if entry is None and not path.exists():
        return
    ws.mkdir(parents=True, exist_ok=True)
    # 锁住目录，避免两个命令各自读到旧值，也避免锁随原子替换换掉 inode。
    fd = os.open(ws, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        pins = {"project": None, "tasks": {}} if clear_all else read_pins(ws)
        if task is None:
            pins["project"] = entry
        elif entry is None:
            pins["tasks"].pop(task, None)
        else:
            pins["tasks"][task] = entry
        temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=ws, prefix=".pin-", delete=False)
        tmp_path = Path(temp.name)
        try:
            with temp:
                json.dump(pins, temp, ensure_ascii=False, indent=2)
                temp.write("\n")
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)
    finally:
        os.close(fd)


def match_pin(ws: Path, task: str) -> tuple[dict | None, str | None]:
    pins = read_pins(ws)
    # 先查完整任务号，再逐段去掉后缀，较具体的任务点名优先。
    while task:
        if task in pins["tasks"]:
            return pins["tasks"][task], task
        task = task.rpartition("-")[0]
    return pins.get("project"), None


def pin_label(name: str, worker: str, routing: dict) -> str:
    model = routing["workers"].get(worker, {}).get("model")
    return f"{name}（{model or '模型未配置'}）"


def pin_scope_label(task: str | None) -> str:
    return task if task is not None else "本项目全部任务"


def pin_status(ws: Path, routing: dict) -> str | None:
    pins = read_pins(ws)
    entries = []
    if pins.get("project") is not None:
        entries.append((None, pins["project"]))
    entries.extend(sorted(pins["tasks"].items()))
    if entries:
        return "当前点名：" + "；".join(
            f"{pin_scope_label(task)} → {pin_label(entry['worker'], entry['worker'], routing)}"
            for task, entry in entries
        )
    return None


def _append_ledger(file, **fields) -> dict:
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}
    file.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def record(ws: Path, **fields) -> dict:
    ws.mkdir(parents=True, exist_ok=True)
    with (ws / "ledger.jsonl").open("a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        return _append_ledger(f, **fields)


def _read_ledger(file, path: Path) -> list[dict]:
    rows = []
    for number, line in enumerate(file, start=1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise SystemExit(f"账本 {path} 第 {number} 行不是有效的 JSON：{error.msg}") from error
    return rows


def read_ledger(ws: Path) -> list[dict]:
    path = ws / "ledger.jsonl"
    try:
        f = path.open(encoding="utf-8")
    except FileNotFoundError:
        return []
    with f:
        fcntl.flock(f, fcntl.LOCK_SH)
        return _read_ledger(f, path)


def base_task(task: str) -> str:
    return re.sub(r"-r[0-9]+$", "", task)


def pending_dispatches(rows: list[dict]) -> dict[str, dict]:
    pending = {}
    for row in rows:
        task = row.get("task")
        if not task:
            continue
        kind = row.get("type", "dispatch")
        if kind == "verdict":
            pending.pop(task, None)
        elif (kind == "dispatch" and row.get("ok") and row.get("phase") != "plan"
              and row.get("route") not in READONLY_ROUTES):
            pending.pop(task, None)
            pending[task] = row
    return pending


def pending_verdict_rows(
    rows: list[dict], decide: Callable[[str, dict], tuple[str, str] | None],
) -> Iterator[dict]:
    for task, attempt in pending_dispatches(rows).items():
        decision = decide(base_task(task), attempt)
        if decision is not None:
            verdict, note = decision
            yield dict(type="verdict", task=task, route=attempt.get("route", ""), worker=attempt["worker"],
                       verdict=verdict, note=note, auto=True)


def append_pending_verdicts(ws: Path, decide: Callable[[str, dict], tuple[str, str] | None]) -> list[dict]:
    """对当前待验收派活追加结论，读和写在同一把账本锁内。"""
    path = ws / "ledger.jsonl"
    try:
        f = path.open("r+", encoding="utf-8")
    except FileNotFoundError:
        return []
    with f:
        fcntl.flock(f, fcntl.LOCK_EX)
        rows = _read_ledger(f, path)
        f.seek(0, os.SEEK_END)
        for fields in pending_verdict_rows(rows, decide):
            rows.append(_append_ledger(f, **fields))
        return rows


def latest_dispatch(ws: Path, task: str, *, author_only: bool = False) -> dict | None:
    for row in reversed(read_ledger(ws)):
        if row.get("type", "dispatch") != "dispatch" or row.get("task") != task:
            continue
        if not author_only or (row.get("ok") and row.get("route") != "review"):
            return row
    return None


def _stream_final_text(obj: dict) -> str | None:
    """一行事件若是"最终结果"，返回它的回答文本（出错时返回错误说明）；否则 None。
    Claude：{"type":"result","result":"...","is_error":false}
    agy：{"event":"result","result":{"status":"SUCCESS","response":"...","error":"..."}}"""
    if obj.get("type") != "result" and obj.get("event") != "result":
        return None
    value = obj.get("result")
    if isinstance(value, dict):
        response = value.get("response")
        error = value.get("error")
        failed = str(value.get("status") or "").upper() not in ("", "SUCCESS", "OK")
        if isinstance(response, str) and response and not failed:
            return response
        if error:
            return f"执行者报错：{error}" + (f"\n\n{response}" if response else "")
        return response if isinstance(response, str) else None
    if isinstance(value, str):
        if obj.get("is_error") and not value:
            errors = obj.get("errors") or obj.get("subtype") or "未知错误"
            return f"执行者报错：{errors}"
        return value
    if isinstance(obj.get("response"), str):
        return obj["response"]
    return None


def stream_event(line: str) -> dict | None:
    if not line.lstrip().startswith("{"):
        return None
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        return None


def extract_stream_result(stdout: str) -> str:
    """从 Claude / agy 的 stream-json 事件流取最终回答文本；认不出时退回原样 stdout。"""
    try:
        final = None
        for line in stdout.splitlines():
            obj = stream_event(line)
            if obj is not None:
                text = _stream_final_text(obj)
                if text is not None:
                    final = text
        return stdout if final is None else final
    except Exception:  # noqa: BLE001 —— 解析失败不能让派活失败
        return stdout


def stream_metadata(stdout: str) -> dict:
    """读取各 CLI 自报的模型和用量。每个 Codex turn 单独计用量。"""
    metadata = {}
    usage = {}
    for line in stdout.splitlines():
        event = stream_event(line)
        if event is None:
            continue
        kind = event.get("type")
        reported = None
        model = None
        cache_key = "cached_input_tokens"
        if kind in ("thread.started", "turn.started", "turn.completed"):
            model = event.get("model")
            if kind == "turn.completed":
                reported = event.get("usage")
        elif kind == "system" and event.get("subtype") == "init":
            model = event.get("model")
        elif kind == "result":
            reported = event.get("usage")
            cache_key = "cache_read_input_tokens"
        elif event.get("event") == "init" and isinstance(event.get("init"), dict):
            model = event["init"].get("model")
        elif event.get("event") == "result" and isinstance(event.get("result"), dict):
            reported = event["result"].get("usage")
            cache_key = "cache_read_tokens"
        if isinstance(model, str) and model.strip():
            metadata["model_actual"] = model
        if isinstance(reported, dict):
            for key, source in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                                ("cached_input_tokens", cache_key)):
                value = reported.get(source)
                if type(value) is int and value >= 0:
                    usage[key] = usage.get(key, 0) + value if kind == "turn.completed" else value
    if usage:
        metadata["usage"] = usage
    return metadata
