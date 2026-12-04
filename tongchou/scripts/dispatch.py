#!/usr/bin/env python3
"""派活：按路由表把一个任务交给 Codex、别的 CLI、百炼或 DeepSeek，结果写文件，记账本。

用法：
  dispatch.py <操作或执行者> (--prompt 任务书.md | --text "...") [选项]
  dispatch.py use [池名] [--ws DIR]
  dispatch.py pin [简称或执行者] [--task ID] [--ws DIR]
  dispatch.py unpin [--task ID | --all] [--ws DIR]
  dispatch.py batch 清单.yaml [--ws DIR]      （清单项可写 plan_only: true）
  dispatch.py verdict 任务号 pass|rework|reject [--note "..."] [--ws DIR]
  dispatch.py restore 任务号 [--dry-run] [--ws DIR]
  dispatch.py pending [--ws DIR]
  dispatch.py stats [--ws DIR]

常用选项：
  --out FILE        结果写到哪（默认 .tongchou/runs/<时间>-<操作>.md）
  --input FILE      附在提示词后面的材料，可多次（只对文本模型；Codex 自己会读文件）
  --var k=v         替换提示词里的 {k}，可多次
  --json            要求返回 JSON（文本模型用 response_format；Codex 配 --schema）
  --schema FILE     Codex 的 --output-schema
  --search          Codex 联网（路由里写了 search: true 时自动加）
  --effort LEVEL     Codex 思考强度 low/medium/high（默认按路由表，路由没写就按 Codex 配置）
  --cd DIR          CLI 的工作目录（默认是 .tongchou 所在的项目根）
  --ws DIR          项目根或 .tongchou 目录（默认当前目录）
  --task ID         任务编号，记进账本，方便对照 plan.md
  --of ID           从账本找该任务的作者，供 review 选择不同家的复核者
  --author WORKER   直接指定作者，供 review 选择复核者
  --no-fallback     额度或限流失败时停下
  --no-snapshot     跳过派活前留底快照与备份
  --plan-only       先只交实施方案，不修改任何文件（按只读处理，账本记 phase: plan）
  --timeout 秒      覆盖执行者超时（CLI 默认 10800，文本模型默认 600）

例子：
  dispatch.py code --prompt .tongchou/runs/T1.task.md --task T1
  dispatch.py review --of T1 --prompt 填好的复核模板.md --out qa/T1-review.md
  dispatch.py qwen-plus --text "把下面的会议记录整理成要点" --input notes.txt
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path

import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402
import common  # noqa: E402
import restore  # noqa: E402

PLAN_ONLY_PREFIX = "这一轮只读代码、写实施方案：要改哪些文件、每处怎么改、风险和要统筹定的点。不要改任何文件。"
QUOTA_ERROR = re.compile(
    r"(?<![a-z0-9])(?:rate[ _-]*limits?|usage[ _-]*limits?|quota|429|insufficient|"
    r"exceeded|credits|overloaded|try[ _-]+again[ _-]+later)(?![a-z0-9])|额度|限流",
    re.IGNORECASE,
)
NETWORK_ERROR = re.compile(
    r"^EOF\b|[:：]\s*EOF\b|\b(?:unexpected EOF|desc\s*=\s*EOF|stream disconnected|ECONNRESET|"
    r"connection reset|connection refused|connection aborted|error sending request|network error|"
    r"503 Service Unavailable|502 Bad Gateway|failed to establish a new connection|"
    r"remote end closed connection|broken pipe)\b",
    re.IGNORECASE,
)
ENV_ERROR = re.compile(r"\bcommand not found\b", re.IGNORECASE)


def git_head(cwd: Path) -> str | None:
    p = subprocess.run([restore.real_git(), "-C", str(cwd), "rev-parse", "HEAD"], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None


def git_dirty(cwd: Path) -> bool | None:
    p = subprocess.run([restore.real_git(), "-C", str(cwd), "status", "--porcelain", "--", ".", ":(exclude).tongchou"], capture_output=True, text=True)
    return bool(p.stdout.strip()) if p.returncode == 0 else None


def work_dir(a, ws: Path) -> Path:
    return Path(a.cd).expanduser().resolve() if a.cd else ws.parent


def is_agy_worker(worker: dict) -> bool:
    cmd = worker.get("cmd")
    return worker["kind"] == "cli" and bool(cmd) and Path(cmd[0]).expanduser().name == "agy"


def timeout_seconds(a, worker: dict, default: int) -> int:
    seconds = a.timeout if a.timeout is not None else worker.get("timeout", default)
    if type(seconds) is not int or seconds <= 0:
        raise SystemExit("timeout 必须是正整数秒数")
    return seconds


def run_command(cmd: list[str], *, timeout: int, cd: Path | None = None,
                input_text: str | None = None, prompt: str = "",
                env: dict[str, str] | None = None) -> tuple[dict, str | None, str | None]:
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            cmd, cwd=cd, env=env, start_new_session=True,
            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
        )
    except OSError as error:
        return dict(ok=False, seconds=0, error=f"命令启动失败：{error}"), None, None
    with proc:
        try:
            stdout, stderr = proc.communicate(input=input_text, timeout=timeout)
            result = dict(ok=proc.returncode == 0, exit=proc.returncode)
            if not result["ok"]:
                result["_cli_network_error"] = cli_network_failure(stdout, stderr, prompt)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            # CLI 可能启动 shell 或测试进程。超时时一起结束，避免下一次派活与其重叠。
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = proc.communicate()
            if isinstance(error, KeyboardInterrupt):
                raise
            result = dict(ok=False, exit=proc.returncode, error="超时")
    return dict(seconds=round(time.monotonic() - start, 1), **result), stdout, stderr


def log_path(out: Path) -> Path:
    return out.with_name(out.name + ".log")


def audit_file_path(out: Path) -> Path:
    return out.with_name(out.name + ".audit.md")


def progress_file_path(ws: Path, task: str, out: Path) -> Path:
    name = f"{task}.progress.md" if task else f"{out.stem}.progress.md"
    return (ws / "runs" / name).resolve()


def append_progress_instruction(text: str, progress_path: Path) -> str:
    note = (
        f"每完成一个步骤，往 $TONGCHOU_PROGRESS（{progress_path}）追加一行："
        "时间 + 做了什么。这是你唯一可以写的 .tongchou 下的文件。"
    )
    return f"{text.rstrip()}\n\n{note}"


def audit_attempt(res: dict, attempt_out: Path, cd: Path, trash: str | None, progress: Path) -> None:
    """派活结束后审计事件流日志。审计出错只记一笔，不影响派活结果。"""
    if not res.get("log"):
        return
    try:
        summary = audit.run_audit(
            Path(res["log"]), cd, audit_path=audit_file_path(attempt_out),
            trash_dir=Path(trash) if trash else None, extra_allowed={progress}, quiet=True,
        )
    except Exception as error:  # noqa: BLE001 —— 审计是附加信息，不能让派活失败
        res["audit_error"] = f"{type(error).__name__}: {error}"[:300]
        return
    res.update(audit=summary["audit_path"], audit_deletes=summary["deletes"],
               audit_outside=summary["outside"])


def run_codex(a, text: str, out: Path, opts: dict, cd: Path, worker: dict,
              worker_env: dict[str, str] | None = None) -> dict:
    cmd = ["codex"]
    if a.search or opts.get("search"):
        cmd.append("--search")
    # 模型和权限只由 Codex profile 决定（routing.yaml 的 workers.codex.profile），这里不加 -s / --full-auto / -m
    cmd += ["exec", "--skip-git-repo-check"]
    profile = a.profile or worker.get("profile")
    if profile:
        cmd += ["-p", profile]
    cmd += ["--json", "-o", str(out), "-C", str(cd)]
    effort = a.effort or opts.get("effort")
    if effort:  # 只改思考强度，模型和权限仍按 profile
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    if a.schema:
        cmd += ["--output-schema", a.schema]
    cmd.append(text)
    base = git_head(cd)
    dirty = git_dirty(cd)
    result, stdout, stderr = run_command(cmd, timeout=timeout_seconds(a, worker, 10800), prompt=text, env=worker_env)
    if stdout is not None:
        log = log_path(out)
        log.write_text(stdout + "\n--- stderr ---\n" + stderr, encoding="utf-8")
        result["log"] = str(log)
        result.update(common.stream_metadata(stdout))
    return dict(cd=str(cd), base_commit=base, dirty_before=dirty,
                search=bool(a.search or opts.get("search")), effort=effort or "high", **result)


def run_cli(a, text: str, out: Path, worker: dict, cd: Path,
            worker_env: dict[str, str] | None = None) -> dict:
    """别的能执行命令的 CLI（Claude 无头模式、opencode、agy…）当执行者。
    worker.cmd 是命令列表；提示词按 worker.prompt_via 传：stdin（默认）或 arg（追加在最后）。
    若 stdout 为 stream-json 事件流则抽最终回答写进 out，完整事件流写进 .log；解析失败退回原样 stdout。"""
    cmd = [str(Path(c).expanduser()) if c.startswith("~") else c for c in worker["cmd"]]
    via = worker.get("prompt_via", "stdin")
    if via == "arg":
        cmd = cmd + [text]
    base = git_head(cd)
    dirty = git_dirty(cd)
    result, stdout, stderr = run_command(cmd, cd=cd, timeout=timeout_seconds(a, worker, 10800),
                                         input_text=text if via == "stdin" else None, prompt=text, env=worker_env)
    if stdout is not None:
        out.write_text(common.extract_stream_result(stdout), encoding="utf-8")
        log = log_path(out)
        log_body = stdout + ("\n--- stderr ---\n" + stderr if stderr else "")
        log.write_text(log_body, encoding="utf-8")
        result["log"] = str(log)
        result.update(common.stream_metadata(stdout))
    return dict(cd=str(cd), base_commit=base, dirty_before=dirty, **result)


def with_prefix(text: str, prefix: str | None) -> str:
    """路由里写了 prefix（例如 review 路由带 clean-qa 方法论）时，放在任务书前面。front matter 去掉。"""
    if not prefix:
        return text
    path = Path(prefix).expanduser()
    if not path.is_absolute():  # 相对路径按 skill 目录算，例如 routing.yaml 里写 clean-qa.md
        path = common.SKILL_ROOT / path
    body = path.read_text(encoding="utf-8")
    if body.startswith("---"):
        body = body.split("---", 2)[2].lstrip()
    return body.rstrip() + "\n\n---\n\n" + text


def run_chat(a, text: str, out: Path, worker: dict, routing: dict) -> dict:
    prov = routing["providers"][worker["provider"]]
    key = common.get_key(prov["key"])
    body = {"model": worker["model"], "messages": [{"role": "user", "content": text}],
            "temperature": a.temperature}
    if a.json:
        body["response_format"] = {"type": "json_object"}
    t0 = time.monotonic()
    try:
        r = requests.post(prov["base_url"].rstrip("/") + "/chat/completions", json=body,
                          timeout=a.timeout if a.timeout is not None else 600,
                          headers={"Authorization": f"Bearer {key}"})
    except requests.Timeout:
        return dict(ok=False, seconds=round(time.monotonic() - t0, 1), error="超时")
    except requests.RequestException as e:
        return dict(ok=False, seconds=round(time.monotonic() - t0, 1), error=str(e)[:300])
    dt = round(time.monotonic() - t0, 1)
    if r.status_code >= 400:
        return dict(ok=False, seconds=dt, status=r.status_code, error=r.text[:300])
    data = r.json()
    out.write_text(data["choices"][0]["message"]["content"] or "", encoding="utf-8")
    u = data.get("usage") or {}
    return dict(ok=True, seconds=dt, served_model=data.get("model"),
                prompt_tokens=u.get("prompt_tokens"), completion_tokens=u.get("completion_tokens"))


def dispatch_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt")
    src.add_argument("--text")
    ap.add_argument("--input", action="append", default=[])
    ap.add_argument("--var", action="append", default=[])
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--schema")
    ap.add_argument("--search", action="store_true")
    ap.add_argument("--cd")
    ap.add_argument("--profile", help="Codex profile（~/.codex/<name>.config.toml），默认用 routing.yaml 里 codex 执行者的 profile")
    ap.add_argument("--effort", choices=["low", "medium", "high"], help="Codex 思考强度，默认按路由表或 Codex profile")
    ap.add_argument("--ws")
    ap.add_argument("--task", default="")
    ap.add_argument("--temperature", type=float, default=0.3)
    ap.add_argument("--timeout", type=int)
    ap.add_argument("--of")
    ap.add_argument("--author")
    ap.add_argument("--no-fallback", action="store_true")
    ap.add_argument("--no-snapshot", action="store_true", help="跳过派活前留底快照与备份")
    ap.add_argument("--plan-only", action="store_true", help="先只交实施方案，不修改任何文件")
    ap.set_defaults(readonly=None)
    return ap


def read_prompt(a, kind: str, prefix: str | None, readonly: bool) -> str:
    text = Path(a.prompt).expanduser().read_text(encoding="utf-8") if a.prompt else a.text
    for kv in a.var:
        k, _, v = kv.partition("=")
        text = text.replace("{" + k + "}", v)
    if kind == "chat":
        for f in a.input:
            path = Path(f).expanduser()
            text += f"\n\n===== {path.name} =====\n" + path.read_text(encoding="utf-8")
    elif a.input:
        text += "\n\n相关文件（自己去读）：\n" + "\n".join(f"- {Path(f).expanduser().resolve()}" for f in a.input)
    if getattr(a, "plan_only", False):
        text = f"{PLAN_ONLY_PREFIX}\n\n{text}"
    elif readonly:
        text = f"只读任务：请勿修改项目文件。\n\n{text}"
    return with_prefix(text, prefix)


def output_path(a, ws: Path, *, batch_index: int | None = None) -> Path:
    if a.out:
        return Path(a.out).expanduser().resolve()
    suffix = f"-{batch_index}" if batch_index is not None else ""
    name = f"{time.strftime('%m%d-%H%M%S')}-{a.task or a.target}{suffix}.md"
    return (ws / "runs" / name).resolve()


def is_readonly(a) -> bool:
    if getattr(a, "plan_only", False):
        return True
    return a.readonly if a.readonly is not None else a.target in common.READONLY_ROUTES


def run_worker(a, text: str, out: Path, cd: Path, name: str, opts: dict, routing: dict,
               worker_env: dict[str, str] | None = None) -> dict:
    worker = routing["workers"][name]
    if worker.get("status") == "broken":
        return dict(ok=False, seconds=0, error=f"执行者 {name} 标为 broken，请检查路由表")
    if worker["kind"] == "codex":
        return run_codex(a, text, out, opts, cd, worker, worker_env=worker_env)
    if worker["kind"] == "chat":
        return run_chat(a, text, out, worker, routing)
    if worker["kind"] == "cli":
        return run_cli(a, text, out, worker, cd, worker_env=worker_env)
    raise SystemExit(f"不认识的执行者类型 {worker['kind']}")


def output_stamp(out: Path) -> tuple[int, int, int, int] | None:
    try:
        stat = out.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size


def quota_failure(res: dict, diagnostic: str) -> bool:
    if res["ok"] or res.get("error") == "超时":
        return False
    if res.get("status") == 429:
        return True
    if "status" in res:
        diagnostic = res.get("error", "") + "\n" + diagnostic
    return QUOTA_ERROR.search(diagnostic) is not None


def without_prompt_echo(source: str, text: str) -> str:
    if not text.strip():
        return source
    return f"\n{source}\n".replace(f"\n{text.strip()}\n", "\n")


def failure_sources(res: dict, text: str, output: Path | None) -> tuple[str, str]:
    log_text = ""
    if res.get("log"):
        log_text = Path(res["log"]).read_text(encoding="utf-8", errors="replace")
        log_text = without_prompt_echo(log_text, text)
    answer = output.read_text(encoding="utf-8", errors="replace") if output is not None else ""
    return log_text, answer


def terminal_event_messages(event: dict):
    kind = event.get("type")
    if kind in ("error", "turn.failed"):
        error = event.get("error") or event.get("message")
        yield str(error.get("message", "") if isinstance(error, dict) else error or "")
    elif kind == "result" and event.get("is_error"):
        errors = event.get("errors") or event.get("error") or event.get("result")
        yield from map(str, errors if isinstance(errors, list) else [errors or ""])
    elif event.get("event") == "result" and isinstance(event.get("result"), dict):
        yield str(event["result"].get("error") or "")


def terminal_diagnostics(source: str):
    """只扫描末尾 3000 字符，JSON 事件中只读终止错误。"""
    start = max(0, len(source) - 3000)
    line_start = source.rfind("\n", 0, start) + 1
    if line_start < start and source[line_start:start].lstrip().startswith("{"):
        end = source.find("\n", start)
        start = len(source) if end < 0 else end + 1
    for line in source[start:].splitlines():
        line = line.strip()
        if not line.startswith("{"):
            yield line
            continue
        event = common.stream_event(line)
        if event is not None:
            yield from terminal_event_messages(event)


def cli_network_failure(stdout: str, stderr: str, prompt: str) -> bool:
    # CLI 原样回显的提示词可能就在讨论网络错误。
    if any(NETWORK_ERROR.search(message) for message in terminal_diagnostics(without_prompt_echo(stderr, prompt))):
        return True
    for line in without_prompt_echo(stdout, prompt).splitlines():
        event = common.stream_event(line)
        if event is not None and any(NETWORK_ERROR.search(message) for message in terminal_event_messages(event)):
            return True
    return False


def failure_code(res: dict, text: str, output: Path | None) -> str:
    cli_network_error = res.pop("_cli_network_error", False)
    error = res.get("error") or ""
    if error == "超时":
        return "timeout"
    if error.startswith("命令启动失败：") or res.get("exit") == 127:
        return "env"
    sources = failure_sources(res, text, output)
    if quota_failure(res, "\n".join(source[-3000:] for source in sources)):
        return "quota"
    if cli_network_error or res.get("status") in (502, 503) or NETWORK_ERROR.search(error):
        return "network"
    messages = [error, *(message for source in sources for message in terminal_diagnostics(source))]
    if any(ENV_ERROR.search(message) for message in messages):
        return "env"
    return "worker_error"


def archive_failure(out: Path, name: str, produced: bool, res: dict) -> Path:
    archived = out.with_name(f"{out.name}.{name}.failed")
    index = 1
    while archived.exists() or log_path(archived).exists():
        archived = out.with_name(f"{out.name}.{index}.{name}.failed")
        index += 1
    if produced:
        out.rename(archived)
    if res.get("log"):
        archive_log = log_path(archived)
        Path(res["log"]).rename(archive_log)
        res["log"] = str(archive_log)
    return archived


def report_attempt(wname: str, model: str | None, out: Path, res: dict,
                   *, restore_target: str | None = None) -> None:
    status = "成功" if res["ok"] else "失败"
    label = f"{wname}（{model}）" if model else wname
    print(f"{label} {status} {res['seconds']}s → {out}")
    if res.get("base_commit"):
        print(f"派活前 HEAD={res['base_commit'][:10]}，复核用：git -C {res['cd']} status --short（看新文件）"
              f" 和 git -C {res['cd']} diff {res['base_commit'][:10]}"
              + ("（派活前工作区就有未提交改动，注意区分）" if res.get("dirty_before") else ""))
    marker = res.get("snapshot_ref") or res.get("backup")
    if marker and restore_target:
        print(f"派活前已留底（{marker}），恢复用：python3 {Path(__file__).resolve()} restore {restore_target}")
    if res.get("audit"):
        print(f"审计：删除 {res['audit_deletes']} 条，项目外 {res['audit_outside']} 条 → {res['audit']}")
    elif res.get("audit_error"):
        print(f"审计失败（不影响派活）：{res['audit_error']}", file=sys.stderr)
    if not res["ok"]:
        print("错误：" + str(res.get("error") or f"exit={res.get('exit')}，看 {res.get('log')}"), file=sys.stderr)


def dispatch(a, routing: dict) -> int:
    ws = common.ws_dir(a.ws)
    restore.cleanup_old_trash(ws)
    pool = common.current_pool(routing)
    review_task = a.of if a.target == "review" else None
    pin, pin_task = common.match_pin(ws, a.task or review_task or "")
    pinned = pin["worker"] if pin else None
    author = a.author
    if not author and review_task:
        row = common.latest_dispatch(ws, review_task, author_only=True)
        if not row:
            raise SystemExit(f"任务 {review_task} 没有成功的非 review 派活，请提供 --author <执行者>")
        author = row["worker"]
    route, primary, opts = common.resolve(a.target, routing, author, pool=pool, pinned=pinned)
    worker = routing["workers"][primary]
    readonly = is_readonly(a)
    pin_fields = {}
    if pin:
        pin_fields = {"pinned": pinned, "pin_scope": "task" if pin_task is not None else "project"}
        print(f"点名：{common.pin_label(pin['label'], primary, routing)}", flush=True)
        if route == "review" and worker.get("family") == routing["workers"][author]["family"]:
            print("复核者和作者同一家（点名）", flush=True)
        if worker["kind"] == "chat" and not readonly:
            print("文本模型不会改文件，结果只是一份回答", flush=True)
    text = read_prompt(a, worker["kind"], opts.get("prefix"), readonly)
    out = output_path(a, ws)
    out.parent.mkdir(parents=True, exist_ok=True)
    cd = work_dir(a, ws)
    fallback = [] if a.no_fallback else opts.get("fallback", [])
    candidates = list(dict.fromkeys([primary, *fallback]))
    has_cli_candidate = any(routing["workers"][c]["kind"] in ("codex", "cli") for c in candidates)
    progress = progress_file_path(ws, a.task, out)
    if has_cli_candidate:
        # 留底失败时 create_snapshot 抛 SystemExit（清楚的错误 + --no-snapshot 提示），执行者不会启动
        snap = restore.create_snapshot(ws, cd, a.task or a.target, skip_snapshot=a.no_snapshot)
    else:
        snap = dict(tag=None, snapshot_ref=None, backup=None, trash=None)
    try:
        show_pending_hint(common.read_ledger(ws), file=sys.stderr)
        if a.task and not readonly and route not in common.READONLY_ROUTES:
            task_root = common.base_task(a.task)

            def redispatch_verdict(task, _attempt):
                if task == task_root:
                    return "rework", "同任务号再次派活（自动）"
                return None

            common.append_pending_verdicts(ws, redispatch_verdict)
    except (Exception, SystemExit) as error:  # 待验收提示和自动结论不能阻止派活
        print("待验收账本读取或回写失败（继续派活）：" + " ".join(str(error).splitlines()), file=sys.stderr)
    fallback_from = None
    for index, name in enumerate(candidates):
        worker = routing["workers"][name]
        executes = worker["kind"] in ("codex", "cli")
        w_env = None
        attempt_text = text
        if executes:
            shim_dir = restore.prepare_agy_shims(ws, cd) if is_agy_worker(worker) else None
            w_env = restore.build_worker_env(ws, cd, Path(snap["trash"]), shim_dir=shim_dir)
            w_env["TONGCHOU_PROGRESS"] = str(progress)
            attempt_text = append_progress_instruction(text, progress)
        retry_of_network = False
        while True:
            previous = output_stamp(out)
            started_at = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S.%f%z")
            res = run_worker(a, attempt_text, out, cd, name, opts, routing, worker_env=w_env)
            if executes:
                res.update(
                    snapshot_tag=snap["tag"],
                    snapshot_ref=snap["snapshot_ref"],
                    backup=snap["backup"],
                    trash=snap["trash"],
                )
            else:
                res.update(snapshot_ref=None, backup=None, trash=None)
            current = output_stamp(out)
            produced = current is not None and current != previous
            code = None if res["ok"] else failure_code(res, attempt_text, out if produced else None)
            if code:
                res["failure_code"] = code
            retry_network = code == "network" and not retry_of_network
            switch_worker = code == "quota" and index + 1 < len(candidates)
            more_attempts = retry_network or switch_worker
            attempt_out = archive_failure(out, name, produced, res) if more_attempts else out
            if executes:
                res["progress"] = str(progress)
                audit_attempt(res, attempt_out, cd, snap["trash"], progress)
            if getattr(a, "plan_only", False):
                res["phase"] = "plan"
            if retry_of_network:
                res["retry_of_network"] = True
            model = worker.get("model")
            common.record(
                ws, type="dispatch", started_at=started_at, task=a.task, pool=pool, route=route, worker=name,
                model=model, prompt=a.prompt or "(--text)", out=str(attempt_out), fallback_from=fallback_from,
                fallback_reason="额度/限流" if fallback_from else None, **pin_fields, **res,
            )
            report_attempt(
                name, model, attempt_out, res,
                restore_target=(a.task or snap["tag"]) if not more_attempts else None,
            )
            if not retry_network:
                break
            print("网络错误 → 重试一次", flush=True)
            retry_of_network = True
        if pin and code == "quota":
            unpin = "dispatch.py unpin"
            if pin_task is not None:
                unpin += f" --task {shlex.quote(pin_task)}"
            if a.ws:
                unpin += f" --ws {shlex.quote(a.ws)}"
            print(f"点名的 {pinned} 额度用完；{unpin} 取消点名或换一个", file=sys.stderr)
        if not switch_worker:
            return 0 if res["ok"] else 1
        display_name = "Codex" if name == "codex" else name
        print(f"{display_name} 额度/限流 → 换 {candidates[index + 1]}", flush=True)
        fallback_from = name
    return 1


def batch_jobs(a, ws: Path) -> list[argparse.Namespace]:
    items = yaml.safe_load(Path(a.manifest).expanduser().read_text(encoding="utf-8"))
    if not isinstance(items, list) or not items:
        raise SystemExit("批量清单必须是非空的 YAML 列表")
    parser = dispatch_parser()
    jobs = []
    outputs = set()
    for index, item in enumerate(items, start=1):
        required = ("target", "prompt", "task")
        optional = ("out", "cd", "search", "effort", "of", "author", "readonly", "plan_only")
        if not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k] for k in required):
            raise SystemExit(f"批量清单第 {index} 项需要非空的 target、prompt 和 task 字符串")
        unknown = set(item) - set(required) - set(optional)
        if unknown:
            raise SystemExit(f"批量清单第 {index} 项包含未知字段：{', '.join(map(str, unknown))}")
        args = [item["target"], f"--prompt={item['prompt']}", f"--task={item['task']}", f"--ws={ws}"]
        for key in ("out", "cd", "effort", "of", "author"):
            if key in item:
                if not isinstance(item[key], str) or not item[key]:
                    raise SystemExit(f"批量清单第 {index} 项的 {key} 必须是非空字符串")
                args.append(f"--{key}={item[key]}")
        for key in ("search", "readonly", "plan_only"):
            if key in item and not isinstance(item[key], bool):
                raise SystemExit(f"批量清单第 {index} 项的 {key} 必须是 true 或 false")
        if item.get("search"):
            args.append("--search")
        if item.get("plan_only"):
            args.append("--plan-only")
        job = parser.parse_args(args)
        job.readonly = item.get("readonly")
        job.cd = str(work_dir(job, ws))
        out = output_path(job, ws, batch_index=index)
        artifacts = {out, log_path(out), audit_file_path(out)}
        if outputs.intersection(artifacts):
            raise SystemExit(f"批量清单第 {index} 项与其他任务的结果或日志路径冲突：{out}")
        outputs.update(artifacts)
        job.out = str(out)
        jobs.append(job)
    for first, second in combinations((job for job in jobs if not is_readonly(job)), 2):
        left, right = Path(first.cd), Path(second.cd)
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise SystemExit(
                f"任务 {first.task}（{left}）与 {second.task}（{right}）目录重叠。"
                "同一份产物同一时间只能一个执行者改，改成串行或用 worktree。"
            )
    return jobs


def run_batch(a) -> int:
    routing = common.load_routing()
    common.current_pool(routing)
    jobs = batch_jobs(a, common.ws_dir(a.ws))
    with ThreadPoolExecutor() as pool:
        futures = [pool.submit(dispatch, job, routing) for job in jobs]
    print("批量汇总")
    print("任务\t目标\t结果\t输出")
    failed = False
    for job, future in zip(jobs, futures):
        try:
            status = future.result()
        except (SystemExit, OSError) as error:
            print(f"任务 {job.task} 错误：{error}", file=sys.stderr)
            status = 1
        print(f"{job.task}\t{job.target}\t{'失败' if status else '成功'}\t{job.out}")
        failed |= bool(status)
    return int(failed)


def record_verdict(a) -> int:
    ws = common.ws_dir(a.ws)
    latest = common.latest_dispatch(ws, a.task)
    if latest is None:
        raise SystemExit(f"账本里没有任务 {a.task} 的派活记录")
    route, worker = latest.get("route", ""), latest["worker"]
    common.record(ws, type="verdict", task=a.task, route=route, worker=worker,
                  verdict=a.verdict, note=a.note)
    print(f"{a.task}\t{route or '-'}\t{worker}\t{a.verdict}")
    return 0


POOL_PREVIEW_ROUTES = ("code", "default", "research")


def manage_pin(a) -> int:
    ws = common.ws_dir(a.ws)
    routing = common.load_routing()
    if a.worker is None:
        print(common.pin_status(ws, routing) or "当前点名：无")
    else:
        worker = common.resolve_worker_name(a.worker, routing)
        entry = {"worker": worker, "label": a.worker, "set_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        common.update_pins(ws, a.task, entry)
        print(f"{common.pin_scope_label(a.task)} → {common.pin_label(worker, worker, routing)}")
    return 0


def clear_pin(a) -> int:
    common.update_pins(common.ws_dir(a.ws), a.task, clear_all=a.all)
    if a.all:
        print("已取消全部点名")
    elif a.task is not None:
        print(f"已取消任务 {a.task} 的点名")
    else:
        print("已取消项目级点名")
    return 0


def use_pool(a) -> int:
    routing = common.load_routing()
    pool = common.write_pool(a.pool, routing) if a.pool else common.current_pool(routing)
    routes = common.effective_routes(routing, pool)
    pool_routes = (routing.get("pools") or {}).get(pool) or {}
    shown = [r for r in POOL_PREVIEW_ROUTES if r in routes]
    shown += [r for r in pool_routes if r in routes and r not in shown]
    print(f"当前池：{pool}")
    status = common.pin_status(common.ws_dir(a.ws), routing)
    if status:
        print(status)
    for route in shown:
        primary, fallback = common.route_workers(routes[route])
        fb_text = " → ".join(fallback) if fallback else "无"
        print(f"  {route} → {'/'.join(primary)}（兜底：{fb_text}）")
    return 0


def parse_ledger_time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def attempt_start(attempt: dict) -> datetime | None:
    if attempt.get("started_at") not in (None, ""):
        return parse_ledger_time(attempt["started_at"])
    recorded_at = parse_ledger_time(attempt.get("ts"))
    seconds = attempt.get("seconds")
    if recorded_at is None or type(seconds) not in (int, float) or seconds < 0:
        return None
    try:
        return recorded_at - timedelta(seconds=seconds)
    except (ValueError, OverflowError):
        return None


def ledger_with_zhixing_verdicts(ws: Path, *, persist: bool = False) -> list[dict]:
    root = ws.parent
    states = [root / "doc" / "waves" / "state.json", *sorted(root.glob("doc-*/waves/state.json"))]
    statuses = defaultdict(list)
    for path in states:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tickets = state.get("tickets") if isinstance(state, dict) else None
        if isinstance(tickets, dict):
            for task, ticket in tickets.items():
                if isinstance(ticket, dict) and isinstance(ticket.get("status"), str):
                    statuses[task].append((ticket["status"], parse_ledger_time(ticket.get("updated_at"))))
    verdicts = {"done": "pass", "escalated": "reject", "failed": "rework"}

    def zhixing_verdict(task, attempt):
        updates = statuses.get(task, ())
        values = {status for status, _ in updates}
        if len(values) == 1:
            status, = values
            started_at = attempt_start(attempt)
            if status in verdicts and started_at is not None and any(
                updated_at is not None and updated_at > started_at for _, updated_at in updates
            ):
                return verdicts[status], f"zhixing 票已 {status}（自动）"
        return None

    if persist and statuses:
        return common.append_pending_verdicts(ws, zhixing_verdict)
    rows = common.read_ledger(ws)
    return rows + list(common.pending_verdict_rows(rows, zhixing_verdict))


def show_pending_hint(rows: list[dict], *, file=None) -> None:
    count = len(common.pending_dispatches(rows))
    if count:
        print(f"待验收 {count} 条（dispatch.py pending 看明细）", file=file, flush=True)


def show_pending(a) -> int:
    pending = common.pending_dispatches(ledger_with_zhixing_verdicts(common.ws_dir(a.ws), persist=True))
    print("任务号\t路由\t执行者\t派活时间\t产出文件")
    for task, row in pending.items():
        print("\t".join((task, row.get("route") or "-", row.get("worker") or "-",
                         row.get("started_at") or row.get("ts") or "-", row.get("out") or "-")))
    print(f"待验收 {len(pending)} 条")
    return 0


def show_stats(a) -> int:
    routing = common.load_routing()
    pool = common.current_pool(routing)
    ws = common.ws_dir(a.ws)
    groups = defaultdict(list)
    ledger = ledger_with_zhixing_verdicts(ws)
    for row in ledger:
        if row.get("type") == "restore":
            continue
        groups[row.get("route") or "-", row.get("worker") or "-"].append(row)
    print("route\tworker\t次数\t执行成功\t兜底次数\tpass\trework\treject\t平均耗时(s)\t失败原因\t总 token（输入/输出）")
    print(f"当前池：{pool}")
    status = common.pin_status(ws, routing)
    if status:
        print(status)
    for (route, worker), rows in sorted(groups.items()):
        attempts = [row for row in rows if row.get("type", "dispatch") == "dispatch"]
        durations = [row["seconds"] for row in attempts if type(row.get("seconds")) in (int, float)]
        verdicts = [row.get("verdict") for row in rows if row.get("type") == "verdict"]
        average = f"{sum(durations) / len(durations):.1f}" if durations else "-"
        failures = Counter(row["failure_code"] for row in attempts if not row.get("ok") and row.get("failure_code"))
        reasons = " ".join(f"{code}:{count}" for code, count in sorted(failures.items())) or "-"
        totals = Counter()
        for row in attempts:
            usage = row.get("usage") or {}
            for key in ("input_tokens", "output_tokens"):
                if type(usage.get(key)) is int:
                    totals[key] += usage[key]
        tokens = f"{totals.get('input_tokens', '-')}/{totals.get('output_tokens', '-')}" if totals else "-"
        values = [route, worker, len(attempts), sum(bool(row.get("ok")) for row in attempts),
                  sum(bool(row.get("fallback_from")) and not row.get("retry_of_network") for row in attempts),
                  *(verdicts.count(verdict) for verdict in common.VERDICTS), average, reasons, tokens]
        print("\t".join(map(str, values)))
    show_pending_hint(ledger)
    return 0


def run_restore(a) -> int:
    ws = common.ws_dir(a.ws)
    return restore.restore_task(ws, a.task, dry_run=a.dry_run)


def main() -> int:
    argv = sys.argv[1:]
    if not argv or argv[0] not in common.SUBCOMMANDS:
        parser = dispatch_parser()
        a = parser.parse_args(argv)
        if a.timeout is not None and a.timeout <= 0:
            parser.error("--timeout 必须是正整数秒数")
        return dispatch(a, common.load_routing())

    command, *args = argv
    parser = argparse.ArgumentParser(prog=f"{Path(sys.argv[0]).name} {command}")
    parser.add_argument("--ws")
    if command == "pin":
        parser.add_argument("worker", nargs="?", help="简称或执行者名；不填则列出当前点名")
        parser.add_argument("--task", help="只点名该任务及其后缀任务")
        parsed = parser.parse_args(args)
        if parsed.task is not None and not (parsed.task.strip() and parsed.worker):
            parser.error("--task 需要非空任务号和执行者")
        return manage_pin(parsed)
    if command == "unpin":
        scope = parser.add_mutually_exclusive_group()
        scope.add_argument("--task", help="取消该任务的点名")
        scope.add_argument("--all", action="store_true", help="清除项目级及全部任务级点名")
        parsed = parser.parse_args(args)
        if parsed.task is not None and not parsed.task.strip():
            parser.error("--task 需要非空任务号")
        return clear_pin(parsed)
    if command == "use":
        parser.add_argument("pool", nargs="?", help="要切换到的执行者池名；不填则显示当前池")
        parsed = parser.parse_args(args)
        restore.cleanup_old_trash(common.ws_dir(parsed.ws))
        return use_pool(parsed)
    if command == "batch":
        parser.add_argument("manifest", help="YAML 清单，prompt 是任务书路径，相对路径按当前目录解析")
        parsed = parser.parse_args(args)
        restore.cleanup_old_trash(common.ws_dir(parsed.ws))
        return run_batch(parsed)
    if command == "verdict":
        parser.add_argument("task")
        parser.add_argument("verdict", choices=common.VERDICTS)
        parser.add_argument("--note", default="")
        parsed = parser.parse_args(args)
        restore.cleanup_old_trash(common.ws_dir(parsed.ws))
        return record_verdict(parsed)
    if command == "restore":
        parser.add_argument("task", help="任务号")
        parser.add_argument("--dry-run", action="store_true", help="只列出将要变化的文件，不实际修改")
        parsed = parser.parse_args(args)
        restore.cleanup_old_trash(common.ws_dir(parsed.ws))
        return run_restore(parsed)
    parsed = parser.parse_args(args)
    if command == "pending":
        return show_pending(parsed)
    restore.cleanup_old_trash(common.ws_dir(parsed.ws))
    return show_stats(parsed)


if __name__ == "__main__":
    raise SystemExit(main())
