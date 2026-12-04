#!/usr/bin/env python3
"""Versioned task scheduler: completed execution + current evidence + resolved issues."""
from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import uuid

import _legacy_state as base
import parallel as par
import workflow_contract as c

# Scheduling primitives are reused from the frozen baseline. QA policy is owned below.
base.MAX_QA_ROUNDS = 10**9
base.MAX_QA_SEQ = 10**9
MAX_ROUNDS = 4
MAX_SAME_ROOT_REPAIRS = 2


def load(a):
    state = c.read(a.state)
    c.require(state.get("workflow_version") == 2 and state.get("release") == c.RELEASE,
              "新版不接管无版本的既有状态；请从共享入口继续原工作流")
    c.require(Path(state["workspace"]).resolve() == Path(a.ws).resolve(), "--ws 与状态中的工作区不一致")
    c.config(a.ws)
    return state


def phase(state, pid):
    value = next((p for p in state["phases"] if p["id"] == pid), None)
    c.require(value is not None, f"未知阶段: {pid}")
    return value


def unresolved(state, pid):
    return [i for i in state.get("open_issues", []) if i.get("status") == "open"
            and i.get("severity") in ("S0", "S1")
            and (not i.get("phase") or i.get("phase") == pid)]


def required_checks(state, pid, levels=c.LEVELS):
    scope = state.get("phase_plan", {}).get("qa_scope", {}).get(pid, {})
    result = {}
    for lv in levels:
        rows = scope.get(lv)
        c.require(isinstance(rows, list) and rows, f"phase-plan 缺 {lv} 的具体范围")
        result[lv] = {f"{lv}-{i+1:03d}": value for i, value in enumerate(rows)}
    return result


def output(payload, rc=0):
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return rc


def init(a):
    c.require(not Path(a.state).exists(), "状态已存在；新版 init 不覆盖历史，不自动迁移")
    c.preflight_valid(a.ws, "tools")
    cfg, _ = c.config(a.ws)
    meta, errors = base.load_tickets(a.tickets)
    c.require(meta and not errors, f"ticket 读取失败: {errors}")
    for t in meta.values():
        errors += c.ticket_errors(c.ticket_fm(t["path"]))
    c.require(not errors, f"ticket 新版契约未通过: {errors}")
    c.require(set(cfg.get("integration_after", [])) <= set(meta), "integration_after 引用不存在的 ticket")
    # Run the same four lints as the user-facing check command before creating state.
    import workflow
    c.require(workflow.check(a) == 0, "四项静态检查未通过")
    with base.StateLock(a.state):
        c.require(not Path(a.state).exists(), "另一个执行器已经初始化状态")
        with tempfile.TemporaryDirectory() as temporary:
            shadow = argparse.Namespace(state=str(Path(temporary) / "state.json"), force=False, tickets=a.tickets)
            with contextlib.redirect_stdout(io.StringIO()):
                rc = base.cmd_init(shadow)
            c.require(rc == 0, "基线/任务计划初始化失败")
            state = c.read(shadow.state)
        state.update(workflow_version=2, release=c.RELEASE, workspace=a.ws,
                     spec_hash=c.hashes(a.ws)["spec_hash"], created_at=c.now())
        base.save_state(a.state, state)
    c.event(a.ws, "initialized", tickets=len(meta), release=c.RELEASE)
    return output({"status": "initialized", "workflow_version": 2, "release": c.RELEASE, "tickets": len(meta)})


def sync(a):
    # This is explicit scope revision, never an automatic way to dismiss a change warning.
    c.require(a.reason and len(a.reason.strip()) >= 10, "sync 需 --reason 记录已确认的规格变更与影响处置")
    with base.StateLock(a.state):
        state = load(a)
        c.require(not any(p.get("active_run") for p in state["phases"]), "QA 正在运行，先完成/中止本轮再同步规格")
        import workflow
        c.require(workflow.check(a) == 0, "规格检查未通过")
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            c.write(path, state)
            args = argparse.Namespace(state=str(path), tickets=a.tickets)
            rc = base.cmd_sync(args)
            c.require(rc == 0, "sync 失败")
            new = c.read(path)
        if state["spec_hash"] != c.hashes(a.ws)["spec_hash"]:
            completed = [t for t, value in new["tickets"].items() if value["status"] == "done"]
            c.require(not completed or a.impact_json, "有已完成 ticket 的规格变更必须提供 authority impact 处置清单 --impact-json")
            if a.impact_json:
                impact = c.read(a.impact_json)
                c.require(impact.get("from_spec_hash") == state["spec_hash"] and impact.get("to_spec_hash") == c.hashes(a.ws)["spec_hash"], "impact 清单基线不匹配")
                affected = impact.get("tickets")
                c.require(isinstance(affected, list) and affected and set(affected) <= set(new["tickets"]), "impact.tickets 必须列出受影响 ticket")
                for tid in affected:
                    new["tickets"][tid]["status"] = "stale"
                    new["tickets"][tid]["fix_attempts"] = 0
                    new["tickets"][tid]["stage"] = None      # parallel mode: tests rewritten and re-locked
                    new["tickets"][tid].pop("tests_hash", None)
                    phase(new, new["tickets"][tid]["phase"])["status"] = "pending"
        new["spec_hash"] = c.hashes(a.ws)["spec_hash"]
        new.setdefault("scope_changes", []).append({"at": c.now(), "reason": a.reason, "spec_hash": new["spec_hash"]})
        base.save_state(a.state, new)
    c.event(a.ws, "spec_synced", reason=a.reason)
    return 0


def append_touches(original, additions):
    """Insert YAML list items while leaving the other front-matter and body bytes alone."""
    import yaml

    lines = original.decode("utf-8").splitlines(keepends=True)
    end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    block = "".join(lines[1:end])
    before = yaml.safe_load(block)
    mapping = yaml.compose(block)
    fields = [(key, value) for key, value in mapping.value if key.value == "touches"]
    c.require(len(fields) == 1, "票面没有唯一的 touches 字段")
    key, sequence = fields[0]
    c.require(isinstance(sequence, yaml.SequenceNode), "touches 必须是 YAML 列表")
    tokens = list(yaml.scan(block))
    # Quote special glob characters without introducing an embedded front-matter delimiter.
    items = [json.dumps(glob, ensure_ascii=False).replace("---", "--\\u002d") for glob in additions]
    if sequence.start_mark.index < key.end_mark.index:
        # The touches field references an anchored list elsewhere in the front-matter.
        value = next(t for t in tokens if t.start_mark.index >= key.end_mark.index
                     and isinstance(t, yaml.ValueToken))
        alias = tokens[tokens.index(value) + 1]
        c.require(isinstance(alias, yaml.AliasToken), "无法定位 touches 的 YAML 引用")
        start, stop = alias.start_mark.index, alias.end_mark.index
        insert = "[" + ", ".join([*(json.dumps(g) for g in before["touches"]), *items]) + "]"
    else:
        tokens = [t for t in tokens if sequence.start_mark.index <= t.start_mark.index < sequence.end_mark.index]
        if sequence.flow_style:
            start = stop = tokens[-1].start_mark.index
            separator = " " if isinstance(tokens[-2], yaml.FlowEntryToken) else ", "
            insert = separator + ", ".join(items)
        else:
            entry = next(t for t in tokens if isinstance(t, yaml.BlockEntryToken))
            last = tokens[-1].end_mark
            start = stop = last.index if last.column == 0 else block.index("\n", last.index) + 1
            newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
            indent = " " * entry.start_mark.column
            insert = "".join(f"{indent}- {item}{newline}" for item in items)
    updated = block[:start] + insert + block[stop:]
    updated_fm = yaml.safe_load(updated)
    c.require(updated_fm == {**before, "touches": before["touches"] + additions},
              "追加 touches 会改变票面其他字段")
    return (lines[0] + updated + "".join(lines[end:])).encode("utf-8"), updated_fm


def replace_ticket(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".widen-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), path.stat().st_mode & 0o777)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def widen(a):
    import yaml

    reason = a.reason.strip()
    try:
        c.require(len(reason) >= 10, "widen 需 --reason 记录至少 10 字调整依据")
        with base.StateLock(a.state):
            state = load(a)
            c.require(not any(p.get("active_run") for p in state["phases"]), "QA 正在运行，请先完成或中止本轮")
            c.require(state["spec_hash"] == c.hashes(a.ws)["spec_hash"], "已有未同步的规格变更")
            meta, errors = base.load_tickets(state["tickets_dir"])
            c.require(not errors, f"ticket 读取失败: {errors}")
            c.require(a.ticket in state["tickets"] and a.ticket in meta, f"未知 ticket: {a.ticket}")
            item = state["tickets"][a.ticket]
            status = item["status"]
            parallel_on = par.settings(c.config(a.ws)[0])
            live_stage = parallel_on and item.get("stage") in ("tests_locked", "impl_running", "impl_ready")
            c.require(status not in ("done", "escalated") and (status in ("pending", "failed", "stale") or live_stage),
                      f"ticket {a.ticket} 的状态 {status} 不允许 widen")
            touches = meta[a.ticket]["touches"]
            additions = list(dict.fromkeys(par.relative_glob(glob) for glob in a.add))
            c.require(isinstance(touches, list) and all(isinstance(glob, str) for glob in touches), "touches 必须是字符串列表")
            for glob in additions:
                prefix = par.module_prefix(glob)
                c.require(prefix and not glob.startswith("/") and ".." not in glob.split("/")
                          and par.same_module(prefix, touches), f"{glob!r} 不在票面 touches 的同模块内")
            existing = set(map(par.relative_glob, touches))
            additions = [glob for glob in additions if glob not in existing]
            if not additions:
                return output({"ticket": a.ticket, "added": []})
            for tid, ticket in meta.items():
                if tid == a.ticket or state["tickets"].get(tid, {}).get("status") == "done":
                    continue
                for glob in additions:
                    conflict = next((other for other in ticket["touches"] if par.touches_overlap(glob, other)), None)
                    c.require(conflict is None, f"{glob!r} 和未完成票 {tid} 的 touches {conflict!r} 冲突")
            path = Path(meta[a.ticket]["path"])
            original = path.read_bytes()
            updated, updated_fm = append_touches(original, additions)
            ticket_errors = c.ticket_errors(updated_fm)
            c.require(not ticket_errors, "; ".join(ticket_errors))
            c.require(state["spec_hash"] == c.hashes(a.ws)["spec_hash"], "已有未同步的规格变更")
            replace_ticket(path, updated)
            try:
                workflow = Path(__file__).resolve().with_name("workflow.py")
                checked = subprocess.run([sys.executable, str(workflow), "--ws", a.ws, "check"],
                                         capture_output=True, text=True)
                c.require(checked.returncode == 0, "workflow.py check 未通过:\n" + (checked.stdout + checked.stderr).strip())
                new_hash = c.hashes(a.ws)["spec_hash"]
                c.require(new_hash != state["spec_hash"], "票面未纳入 spec_hash")
                state["spec_hash"] = new_hash
                change = {"kind": "touches_widened", "ticket": a.ticket, "added": additions,
                          "reason": reason, "spec_hash": new_hash}
                state.setdefault("scope_changes", []).append({"at": c.now(), **change})
                base.save_state(a.state, state)
            except (Exception, KeyboardInterrupt):
                replace_ticket(path, original)
                raise
    except (OSError, ValueError, TypeError, KeyError, StopIteration, yaml.YAMLError) as exc:
        raise c.ContractError(f"widen 拒绝: {exc}。请按原流程处理后使用 sync") from exc
    c.event(a.ws, "touches_widened", ticket=a.ticket, added=additions, reason=reason, spec_hash=new_hash)
    return output({"ticket": a.ticket, "added": additions, "spec_hash": new_hash})


def budget_reason(ph):
    if ph.get("qa_rounds", 0) >= MAX_ROUNDS:
        return "qa_budget_exhausted"
    if max(ph.get("repair_failures", {}).values(), default=0) >= MAX_SAME_ROOT_REPAIRS:
        return "same_root_repair_failed"
    return None


def next_action(a):
    state = load(a)
    current = c.hashes(a.ws)
    if current["spec_hash"] != state["spec_hash"]:
        return output({"action": "blueprint_changed", "hint": "规格/accept/QA 范围发生变化；先 impact、确认口径并 sync，不在旧证据上续跑"}, 3)
    try:
        c.preflight_valid(a.ws, "tools")
        cfg, _ = c.config(a.ws)
        foundation = cfg.get("integration_after", [])
        if all(state["tickets"][tid]["status"] == "done" for tid in foundation):
            c.preflight_valid(a.ws, "integration")
    except c.ContractError as exc:
        return output({"action": "preflight_required", "hint": str(exc)}, 3)
    for ph in state["phases"]:
        if ph.get("active_run"):
            if ph.get("execution_errors", 0) >= 2:
                return output({"action": "exception", "kind": "harness_unavailable", "phase": ph["id"],
                               "hint": "执行器连续两次不能完成必需检查；保留当前 run，诊断环境后再续跑，不计产品失败轮"}, 3)
            return output({"action": "qa_resume", "phase": ph["id"], "run": ph["active_run"],
                           "hint": "续跑同一 run 未完成分片，完成后 merge；不要创建新一轮"})
        if ph["status"] not in ("qa_passed", "accepted", "risk_accepted"):
            reason = budget_reason(ph)
            if reason:
                return output({"action": "exception", "kind": reason, "phase": ph["id"],
                               "hint": "需要具体诊断/决策；预算耗尽不代表必然是需求错误，不自动放行"}, 3)
            break
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        rc = base.cmd_next(a)
    data = json.loads(buffer.getvalue())
    cfg, _ = c.config(a.ws)
    parallel_on = bool(par.settings(cfg))
    qa = cfg.get("qa", {})
    if parallel_on:
        data, rc = parallel_next(a, state, cfg, data, rc)
    elif data.get("action") == "impl":
        batch = data["spawn"]
        data["spawn"] = batch[:1]
        data["deferred"] = [x["ticket"] for x in batch[1:]] + data.get("deferred", [])
        data["hint"] = "共享验证栈容量 1：本批只派一票。按新版 impl 模板运行 accept，带 --accept-json 设置 done。"
    if not parallel_on and data.get("action") in ("qa_gate", "qa_rework"):
        data["pending_issues"] = unresolved(state, data["phase"])
        data["hint"] = "先逐问题修复并复验，可用 workflow.py run 执行较小回归集；放行须 qa start → 完整独立 L0–L3 → qa merge → set。新问题不触发两轮停机，同根两次修复失败或总计四轮才停。"
        data["requires_qa_start"] = True
        if qa.get("recheck"):
            data["hint"] = data["hint"].replace("完整独立 L0–L3", "独立 QA")
            data["hint"] += " recheck_allowed 为 true 时可用 --mode recheck，重放 L0 和相关验收，再复查改动波及范围。"
            show_recheck_availability(state, a.ws, data, serial=True)
    if qa.get("replay_related", 0) > 0 and data.get("action") in ("impl", "parallel"):
        data["hint"] += " 票验收时带 --replay-related。"
    if qa.get("s2_triage") and data.get("action") == "all_done":
        data["untriaged_s2"] = untriaged_s2(state)
        if data["untriaged_s2"]:
            data["hint"] += " 核对 untriaged_s2，逐条挂修复票、记名接受或记录暂不处理的理由。"
    return output(data, rc)


PARALLEL_HINT = ("并行模式。按顺序处理：1) dispatch 里每张票：git worktree add <worktree> -b <branch> <integration HEAD>，"
                 "task_state.py claim，再后台派执行者（templates/codex-impl-task.md）；2) write_tests 里每张票：Claude 写 <accept_dir> 下的验收测试，"
                 "workflow.py accept --expect-red 必须全红，task_state.py tests lock；3) verify 里的票：workflow.py lock-check → 合并分支 → 构建 → stamp → "
                 "workflow.py accept → set done；4) 三个列表都空而 running 非空：等执行者报告，收到后 task_state.py impl-report。做完任何一步立即重跑 next。")


def parallel_next(a, state, cfg, data, rc):
    plan = par.schedule(state, a.ws, cfg)
    if plan is None:
        return data, rc
    work = {k: plan[k] for k in ("verify", "dispatch", "write_tests", "running", "waiting_verify", "deferred", "free_slots")}
    if data.get("action") in ("impl", "blocked"):
        if not (plan["verify"] or plan["dispatch"] or plan["write_tests"] or plan["running"]):
            if data.get("action") == "blocked":
                return data, rc
            return {"action": "blocked", "phase": plan["current_phase"], "deferred": plan["deferred"],
                    "waiting_verify": plan["waiting_verify"],
                    "hint": "可开工的票全部和等待验证的票冲突或没有空位；先处理 waiting_verify，仍卡住就检查 touches/exclusive 是否写得过宽"}, 3
        return {"action": "parallel", "phase": plan["current_phase"], "writable_phases": plan["writable_phases"],
                **work, "hint": PARALLEL_HINT}, 0
    if data.get("action") in ("qa_gate", "qa_rework") and (plan["dispatch"] or plan["write_tests"] or plan["running"]):
        # Look-ahead: next phase marked start_after=merged may write code while this phase is in QA.
        data["lookahead"] = {k: work[k] for k in ("dispatch", "write_tests", "running", "deferred", "free_slots")}
        data["hint"] += " 并行模式：lookahead 里的下一阶段票可同时写测试、派执行者；它们在本阶段 QA 通过前不进验证、不合并。"
    if data.get("action") in ("qa_gate", "qa_rework"):
        show_recheck_availability(state, a.ws, data)
    return data, rc


class InvalidPhaseKind(c.ContractError):
    pass


def show_recheck_availability(state, ws, data, *, serial=False):
    try:
        baseline, _ = recheck_baseline(state, data["phase"], ws, serial=serial)
    except InvalidPhaseKind as exc:
        baseline = None
        data["hint"] += f" {exc}；本阶段须跑 full。"
    data["recheck_allowed"] = bool(baseline)


def phase_kind(ws, pid):
    import yaml

    path = Path(ws) / "phase-plan.yaml"
    try:
        plan = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return None
    except yaml.YAMLError as exc:
        raise c.ContractError(f"phase-plan.yaml 解析失败: {exc}") from exc
    for row in plan.get("phases") or []:
        if str(row["id"]).strip() == pid and "kind" in row:
            if row["kind"] != "fix":
                raise InvalidPhaseKind(f"phase {pid} 的 kind 非法，只能是 fix")
            return row["kind"]
    return None


def completed_full(ph):
    return ph.get("qa_rounds", 0) >= 1 and ph.get("full_git_head")


def recheck_baseline(state, pid, ws, *, serial=False):
    ph = phase(state, pid)
    kind = phase_kind(ws, pid)
    baseline = ph
    if not completed_full(ph):
        if kind != "fix":
            return None, "本阶段还没有完成过一轮 full QA；第一轮必须 full"
        meta, errors = base.load_tickets(state["tickets_dir"])
        c.require(not errors, f"ticket 读取失败: {errors}")
        issues = {item["id"]: item for item in state.get("open_issues", [])}
        for tid, item in state["tickets"].items():
            if item["phase"] != pid:
                continue
            c.require(tid in meta, f"ticket {tid} 找不到票面")
            fixes = c.ticket_fm(meta[tid]["path"]).get("fixes")
            if not c.valid_fixes(fixes) or not fixes:
                return None, f"修补阶段 {pid} 的 {tid} 必须填写非空正整数列表 fixes；先跑 full 或补齐票面"
            invalid = sorted({i for i in fixes if not c.fix_issue_exists(item, issues.get(i))})
            if invalid:
                return None, f"修补阶段 {pid} 的 {tid}.fixes 在完工前无对应的 open_issues 记录: {invalid}；先跑 full 或修正票面"
        earlier = state["phases"][:state["phases"].index(ph)]
        baseline = next((candidate for candidate in reversed(earlier) if completed_full(candidate)), None)
        if baseline is None:
            return None, f"修补阶段 {pid} 之前没有更早阶段已完成的 full QA 记录 full_git_head；必须跑 full"
    if serial and "full_dirty_sources" not in baseline:
        return None, "串行基线未记录 full 轮的 dirty_sources；必须跑 full"
    return baseline, None


def tests_lock(a):
    with base.StateLock(a.state):
        state = load(a)
        cfg, root = c.config(a.ws)
        s = par.settings(cfg)
        c.require(s, "tests lock 只用于并行模式（workflow.json 有 parallel 段）")
        item = state["tickets"].get(a.ticket)
        c.require(item, "未知 ticket")
        if a.relock:
            # Claude corrected a wrong test after locking. Recorded, never silent.
            c.require(item.get("stage") in ("tests_locked", "impl_running", "impl_ready"), "只有已锁定、未完成的票能 relock")
            c.require(a.note and len(a.note.strip()) >= 20, "relock 需 --note 写明测试哪里与 PRD 不符（至少 20 字）")
            new_hash = par.tests_hash(root, s, a.ticket)
            item.setdefault("relocks", []).append({"at": c.now(), "from": item.get("tests_hash"), "to": new_hash, "note": a.note})
            item.update(tests_hash=new_hash, updated_at=c.now())
            base.save_state(a.state, state)
            c.event(a.ws, "tests_relocked", ticket=a.ticket, note=a.note)
            return output({"ticket": a.ticket, "stage": item["stage"], "relocked": True})
        c.require(a.red_json, "首次锁定需要 --red-json")
        c.require(item.get("stage") is None and item["status"] in ("pending", "stale", "failed"), "这张票的测试已锁定或已完成")
        report = c.read(a.red_json)
        binding = report.get("binding", {})
        c.require(report.get("mode") == "red" and binding.get("ticket") == a.ticket, "需要 workflow.py accept --expect-red 的报告")
        c.require(report.get("status") == "red", "验收测试在功能实现前必须全部失败；有一条是绿的，说明它测不出东西，重写")
        c.require(binding.get("tests_hash") == par.tests_hash(root, s, a.ticket), "红灯报告之后测试文件又改过，重跑 --expect-red")
        meta, _ = base.load_tickets(state["tickets_dir"])
        c.require(binding.get("ticket_hash") == c.file_hash(meta[a.ticket]["path"]), "票面已变化，重跑 --expect-red")
        item.update(stage="tests_locked", tests_hash=binding["tests_hash"], red_evidence=c.asset(a.red_json), updated_at=c.now())
        base.save_state(a.state, state)
    c.event(a.ws, "tests_locked", ticket=a.ticket)
    return output({"ticket": a.ticket, "stage": "tests_locked"})


def claim(a):
    with base.StateLock(a.state):
        state = load(a)
        cfg, root = c.config(a.ws)
        plan = par.schedule(state, a.ws, cfg)
        c.require(plan and a.ticket in {x["ticket"] for x in plan["dispatch"]},
                  "这张票现在不能派：不在 next 的 dispatch 列表（依赖未合并 / 冲突 / 没有空位 / 测试未锁定）")
        wt = Path(a.worktree).resolve() if Path(a.worktree).is_absolute() else (root / a.worktree).resolve()
        c.require(wt.is_dir(), f"worktree 不存在，先 git worktree add: {wt}")
        c.require(par.git(wt, "rev-parse", "--abbrev-ref", "HEAD") == a.branch, "worktree 当前分支与 --branch 不一致")
        item = state["tickets"][a.ticket]
        item.update(stage="impl_running", worktree=str(wt), branch=a.branch,
                    base_sha=par.git(root, "rev-parse", "HEAD"), impl_attempts=item.get("impl_attempts", 0) + 1,
                    executor=par.settings(cfg)["executor"], claimed_at=c.now())
        base.save_state(a.state, state)
    c.event(a.ws, "impl_claimed", ticket=a.ticket, branch=a.branch)
    return output({"ticket": a.ticket, "stage": "impl_running", "worktree": str(wt), "branch": a.branch})


def impl_report(a):
    with base.StateLock(a.state):
        state = load(a)
        item = state["tickets"].get(a.ticket)
        c.require(item and item.get("stage") == "impl_running", "只有 impl_running 的票能交实现报告")
        item.update(stage="impl_ready", impl_report=c.asset(a.report), reported_at=c.now())
        base.save_state(a.state, state)
    c.event(a.ws, "impl_reported", ticket=a.ticket)
    return output({"ticket": a.ticket, "stage": "impl_ready"})


def validate_parallel_done(a, state, cfg, root, item):
    s = par.settings(cfg)
    c.require(item.get("stage") == "impl_ready", "并行模式下 done 只能来自 impl_ready（执行者已交报告）")
    c.require(a.lock_check_json, "并行模式下 done 需要 workflow.py lock-check 的报告 --lock-check-json")
    report = c.read(a.lock_check_json)
    c.require(report.get("ticket") == a.ticket and report.get("status") == "pass", "lock-check 未通过或不是这张票")
    c.require(report.get("branch_head") == par.git(root, "rev-parse", item["branch"]), "lock-check 之后分支又有新提交，重跑 lock-check")
    merged = subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", item["branch"], "HEAD"])
    c.require(merged.returncode == 0, "分支还没合并进 integration（当前检出），先合并再跑 accept")
    c.require(par.tests_hash(root, s, a.ticket) == item.get("tests_hash"), "验收测试与锁定时不一致")
    return c.asset(a.lock_check_json)


def start(a):
    with base.StateLock(a.state):
        state = load(a)
        ph = phase(state, a.phase)
        c.require(not ph.get("active_run"), "已有 active run；使用 next 续跑或 qa abort，不能覆盖")
        c.require(ph["status"] not in ("qa_passed", "accepted", "risk_accepted"), "已通过阶段不重复启动 QA；规格变更先 stale/sync")
        c.require(not budget_reason(ph), "QA 预算已达上限或同根修复反复失败，需要人决策")
        c.require(all(v["status"] in ("done", "escalated") for v in state["tickets"].values() if v["phase"] == a.phase), "本阶段 ticket 尚未落定")
        if ph.get("qa_rounds", 0):
            for item in unresolved(state, a.phase):
                repair = item.get("repair", {})
                c.require(repair.get("id") and repair["id"] != item.get("consumed_repair"),
                          f"issue #{item['id']} 尚无本次修复/局部复验记录；先 issue repair 再启动下一轮")
                c.validate_assets([repair.get("evidence", {})])
        c.preflight_valid(a.ws, "tools")
        c.preflight_valid(a.ws, "integration")
        cfg, root = c.config(a.ws)
        git_head = par.head(root)
        if a.mode == "recheck":
            checks, scope = recheck_checks(state, cfg, root, a.ws, a.phase)
        else:
            checks, scope = required_checks(state, a.phase), None
        binding = {**c.identity(a.ws, a.environment, a.artifact_manifest), "run_id": uuid.uuid4().hex,
                   "phase": a.phase, "round": ph.get("qa_seq", 0) + 1, "mode": a.mode,
                   "git_head": git_head, "required_checks": checks}
        if scope:
            binding["recheck_scope"] = scope
        elif git_head and cfg.get("qa", {}).get("recheck") and not par.settings(cfg):
            binding["dirty_sources"] = par.dirty_sources(root, cfg["source_paths"])
        c.require(binding["spec_hash"] == state["spec_hash"], "规格已改变，先 impact/sync")
        ph["active_run"] = binding
        ph["execution_errors"] = 0
        ph["status"] = "qa_running"
        base.save_state(a.state, state)
    c.event(a.ws, "qa_start", **binding)
    qa_dir = Path(a.state).parent / "qa"
    if a.mode == "recheck":
        shards = [{"levels": list(RECHECK_LEVELS), "path": str(qa_dir / f"{a.phase}-r{binding['round']}-RECHECK.json")}]
    else:
        shards = [{"levels": ["L0", "L1"], "path": str(qa_dir / f"{a.phase}-r{binding['round']}-L01.json")},
                  {"levels": ["L2", "L3"], "path": str(qa_dir / f"{a.phase}-r{binding['round']}-L23.json")}]
    return output({"binding": binding, "pending_issues": unresolved(state, a.phase),
                   "shards": shards, "resource_capacity": 1})


RECHECK_LEVELS = ("REPLAY", "IMPACT")


def serial_replay(state, cfg, pid, hit, meta):
    replay = list(required_checks(state, pid, ("L0",))["L0"].values())
    current = [t for t, item in state["tickets"].items() if item["phase"] == pid]
    seen = set()
    for t in dict.fromkeys([*current, *hit]):
        for accept in meta[t]["accept"]:
            run = accept["run"]
            if run not in seen:
                seen.add(run)
                replay.append(f"{t}: {accept.get('name')}（run: {run}）")
    regression = (cfg.get("tests") or {}).get("regression_root")
    if regression:
        replay.append(f"重放回归测试目录 {regression}/，逐条记录结果")
    return {f"REPLAY-{i:03d}": value for i, value in enumerate(replay, 1)}


def recheck_checks(state, cfg, root, ws, pid):
    """Build the machine replay and independent impact checks for a recheck."""
    s = par.settings(cfg)
    if not s and not cfg.get("qa", {}).get("recheck"):
        message = "recheck 只用于并行模式（需要锁定的验收测试和回归测试可以重放）"
        if "qa" in cfg or phase_kind(ws, pid) == "fix":
            message = "recheck 需要并行模式或 workflow.json 的 qa.recheck: true"
        raise c.ContractError(message)
    baseline, reason = recheck_baseline(state, pid, ws, serial=not s)
    c.require(baseline, reason)
    since = baseline["full_git_head"]
    files, hit, meta = par.recheck_scope(state, root, s["source_paths"] if s else cfg["source_paths"],
                                        since, include_worktree=not s, full_dirty_sources=baseline.get("full_dirty_sources", ()))
    if s:
        replay = {"REPLAY-001": f"重放 {s['accept_root']}/ 与 {s['regression_root']}/ 下全部测试（所有阶段），逐条记录结果"}
    else:
        replay = serial_replay(state, cfg, pid, hit, meta)
    checks = {"REPLAY": replay, "IMPACT": {}}
    n = 0
    for t in hit:
        for acc in meta[t]["accept"] or [{"name": "票面验收"}]:
            n += 1
            checks["IMPACT"][f"IMPACT-{n:03d}"] = f"{t}: {acc.get('name')}（改动波及，亲自复查）"
    if not n:
        checks["IMPACT"]["IMPACT-001"] = "改动未命中任何 ticket 的 touches：确认只改了测试，复查台账问题"
    return checks, {"since": since, "changed_files": files, "tickets": hit}


def validate_level(value):
    c.require(isinstance(value, dict), "level 必须是 object")
    c.require(value.get("execution") in ("completed", "error", "blocked"), "缺 execution: completed/error/blocked")
    c.validate_assets(value.get("evidence"))
    checks = value.get("checks")
    c.require(isinstance(checks, list) and checks, "每级需逐项检查结果；不能只写一段自评")
    ids = [i.get("id") for i in checks if isinstance(i, dict)]
    c.require(len(ids) == len(checks) and all(ids) and len(set(ids)) == len(ids), "检查 id 缺失/重复")
    for item in checks:
        c.require(item.get("status") in ("pass", "fail", "error", "blocked"), "检查状态无效")
        c.require(type(item.get("assertions")) is int and item["assertions"] >= 0, "需填写实际 assertions 数")
        if item["status"] in ("pass", "fail"):
            c.require(item["assertions"] > 0, "零断言不能算执行完成")
    if value["execution"] == "completed":
        c.require(all(i["status"] in ("pass", "fail") for i in checks), "含 error/blocked 不能声明 completed")


def normalize_issue(item, pid, levels=None):
    c.require(isinstance(item, dict), "issue 必须是 object")
    c.require(item.get("severity") in ("S0", "S1", "S2", "S3"), "issue 缺有效严重度")
    allowed = set(levels or ()) | set(c.LEVELS)
    c.require(item.get("level") in allowed and item.get("title") and item.get("root_cause"), "issue 需 level/title/root_cause 稳定指纹")
    result = dict(item, phase=pid)
    if result.get("type") == "harness" and result["severity"] in ("S0", "S1"):
        result["severity_reported"] = result["severity"]
        result["severity"] = "S2"
    return result


def counterfeit_minimum(ws, pid):
    import yaml

    try:
        plan = yaml.safe_load((Path(ws) / "phase-plan.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        # An optional merge check must not introduce a phase-plan parse gate.
        return 0
    rows = plan.get("phases") if isinstance(plan, dict) else None
    if not isinstance(rows, list):
        return 0
    for row in rows:
        if isinstance(row, dict) and str(row.get("id")).strip() == pid and "counterfeit_min" in row:
            minimum = row["counterfeit_min"]
            c.require(type(minimum) is int and minimum > 0, f"phase {pid} 的 counterfeit_min 必须是正整数")
            return minimum
    return 0


def validate_counterfeit_runs(runs, minimum, issues):
    linked = {check for issue in issues.values() for observation in issue["observations"]
              for check in observation["checks"]}
    assertions = set()
    for run in runs:
        c.require(isinstance(run, dict) and all(isinstance(run.get(key), str) and run[key].strip()
                  for key in ("ticket", "accept", "mutation", "test")),
                  "counterfeit_runs 条目需含 ticket/accept/mutation/test")
        c.require(run.get("result") in ("red", "green"), "counterfeit_runs.result 必须是 red 或 green")
        c.validate_assets(run.get("evidence"))
        ticket, accept = run["ticket"], run["accept"]
        assertions.add((ticket, accept))
        if run["result"] == "green":
            check = f"counterfeit:{ticket}:{accept}"
            c.require(check in linked, f"green 结果须在 issues.checks 引用 {check}")
    c.require(len(assertions) >= minimum,
              f"counterfeit_min 要求至少 {minimum} 条不同断言，实收 {len(assertions)} 条")


def merge(a):
    with base.StateLock(a.state):
        state = load(a)
        ph = phase(state, a.phase)
        binding = ph.get("active_run")
        c.require(binding, "先 qa start 绑定本轮版本与环境")
        c.validate_binding(a.ws, binding, binding)
        directory = Path(a.state).parent / "qa"
        paths = sorted(directory.glob(f"{a.phase}-r{binding['round']}-*.json"))
        c.require(paths, "没有分片报告")
        levels, issues, retests = {}, {}, {}
        minimum = counterfeit_minimum(a.ws, a.phase) if binding.get("mode") == "full" else 0
        counterfeit_runs = []
        for path in paths:
            data = c.read(path)
            c.validate_binding(a.ws, data.get("binding"), binding)
            c.require(data.get("auditor") == "independent", "分片不是独立 QA")
            for lv, value in data.get("levels", {}).items():
                c.require(lv in binding["required_checks"] and lv not in levels, f"未知或重复认领的级: {lv}")
                validate_level(value)
                c.require(set(binding["required_checks"][lv]) <= {x["id"] for x in value["checks"]},
                          f"{lv} 尚未覆盖 phase-plan 要求的全部检查")
                levels[lv] = value
            for issue in data.get("issues", []):
                item = normalize_issue(issue, a.phase, binding["required_checks"])
                key = item["root_cause"]
                observations = issues.get(key, {}).get("observations", []) + [{"level": item["level"], "checks": item.get("checks", [])}]
                if key not in issues or item["severity"] < issues[key]["severity"]:
                    issues[key] = item
                issues[key]["observations"] = observations
            for retest in data.get("retests", []):
                c.require(retest.get("status") in ("pass", "fail") and retest.get("root_cause"), "复验需 root_cause/status")
                c.validate_assets(retest.get("evidence"))
                key = retest["root_cause"]
                c.require(key not in retests or retests[key]["status"] == retest["status"], "分片复验结论冲突")
                retests[key] = retest
            if minimum:
                runs = data.get("counterfeit_runs", [])
                c.require(isinstance(runs, list), "counterfeit_runs 必须是列表")
                counterfeit_runs.extend(runs)
        c.require(set(levels) == set(binding["required_checks"]), "缺少本轮要求的分片级，不合并")
        if minimum:
            validate_counterfeit_runs(counterfeit_runs, minimum, issues)
        # Every failed check must be explicitly associated with a finding; no silent fail->pass.
        for lv, value in levels.items():
            failed = {x["id"] for x in value["checks"] if x["status"] == "fail"}
            linked = {check for i in issues.values() for o in i.get("observations", []) if o["level"] == lv for check in o["checks"]}
            c.require(failed <= linked, f"{lv} 的失败检查缺问题关联: {sorted(failed-linked)}")
        for item in unresolved(state, a.phase):
            key = item.get("root_cause")
            c.require(key in retests or key in issues, f"未复验台账阻塞项 #{item['id']}: {item['title']}")
            if key in retests and retests[key]["status"] == "fail" and key not in issues:
                issues[key] = normalize_issue(item, a.phase)
        failed_retests = {k for k, v in retests.items() if v["status"] == "fail"}
        c.require(failed_retests <= set(issues), "失败复验必须列出对应问题")
        for key, item in issues.items():
            c.require(not (key in retests and retests[key]["status"] == "pass"), "同一根因同时报已修与仍有问题")
        complete = all(v["execution"] == "completed" for v in levels.values())
        blocking = [i for i in issues.values() if i["severity"] in ("S0", "S1")]
        verdict = "ERROR" if not complete else "FAIL" if blocking else "PASS"
        report = {"binding": binding, "auditor": "independent", "verdict": verdict,
                  "levels": levels, "issues": list(issues.values()), "retests": list(retests.values()),
                  "merged_from": [c.asset(p) for p in paths]}
        if minimum:
            report["counterfeit_runs"] = counterfeit_runs
        canonical = directory / f"{a.phase}-r{binding['round']}.json"
        c.write(canonical, report)
        ph["merged_audit"] = c.asset(canonical)
        if verdict == "ERROR":
            ph["execution_errors"] = ph.get("execution_errors", 0) + 1
        else:
            ph["execution_errors"] = 0
        base.save_state(a.state, state)
    return output({"verdict": verdict, "audit": str(canonical), "hint": "ERROR: 修复执行器后续跑本 run；PASS/FAIL: set --phase --status qa_passed/qa_failed"})


def validate_accept(a, state, replay_cap):
    c.require(a.accept_json, "done 必须提供 workflow.py accept 产出的 --accept-json")
    report = c.read(a.accept_json)
    binding = report.get("binding", {})
    meta, errors = base.load_tickets(state["tickets_dir"])
    c.require(not errors and a.ticket in meta, "ticket 读取失败")
    fm = c.ticket_fm(meta[a.ticket]["path"])
    c.require(report.get("status") == "pass" and binding.get("ticket") == a.ticket, "accept 未通过或归属错误")
    c.require(binding.get("ticket_hash") == c.file_hash(meta[a.ticket]["path"]), "票面已变化")
    current = c.identity(a.ws, binding.get("environment"), binding.get("artifact_manifest", {}).get("path", ""))
    c.require(current["spec_hash"] == state["spec_hash"], "规格已改变，先确认并 sync，再记录 ticket 完工")
    c.require(all(binding.get(k) == v for k, v in current.items()), "accept 证据已过期")
    checks = report.get("checks", [])
    c.require([x.get("index") for x in checks] == list(range(len(fm["accept"]))), "accept 未全部执行")
    for item in checks:
        c.require(item.get("status") == "pass" and item.get("exit_code") == 0, "accept 不全绿")
        c.validate_assets(item.get("evidence"))
    if replay_cap:
        related = report.get("related_replay")
        c.require(isinstance(related, dict), "缺 related_replay；重新运行 workflow.py accept --replay-related")
        selected, _ = c.related_selection(state, meta, a.ticket, replay_cap)
        c.require(related.get("selected") == selected, "related_replay.selected 与当前 state 不符；重新运行 accept --replay-related")
        checks = related.get("checks")
        expected = c.related_commands(meta, selected)
        c.require(isinstance(checks, list) and len(checks) == len(expected), "相关旧票 accept 未全部执行")
        for item, (command, accepts) in zip(checks, expected):
            c.require(isinstance(item, dict) and all(item.get(k) == v for k, v in command.items()),
                      "相关旧票 accept 未全部执行或命令已变化")
            c.require(item.get("status") == "pass" and item.get("exit_code") == 0, "相关旧票 accept 不全绿")
            evidence = item.get("evidence")
            c.validate_assets(evidence)
            if any(accept.get("form") == "E2E" for accept in accepts):
                c.require(len(evidence) >= 3, "相关旧票缺 E2E 结果或归档证据；重新运行 accept --replay-related")
    return fm


def fix_links(state, candidates, *, done_phase=None):
    """Return a stable issue-to-ticket mapping for the candidate issues."""
    if not candidates:
        return {}
    meta, _ = base.load_tickets(state["tickets_dir"])
    links = {}
    for tid, item in sorted(state["tickets"].items()):
        if tid not in meta or (done_phase is not None and (item["phase"], item["status"]) != (done_phase, "done")):
            continue
        fm, error = base._read_fm(meta[tid]["path"])
        fixes = fm.get("fixes") if not error else None
        if c.valid_fixes(fixes):
            for issue_id in set(fixes).intersection(candidates):
                if c.fix_issue_exists(item, candidates[issue_id]):
                    links.setdefault(issue_id, tid)
    return links


def untriaged_s2(state, pid=None):
    candidates = {i["id"]: i for i in state.get("open_issues", [])
                  if i.get("status") == "open" and i.get("severity") == "S2"
                  and (pid is None or i.get("phase") == pid)}
    return sorted(candidates.keys() - fix_links(state, candidates).keys())


def resolve_ticket_fixes(state, pid, report, audit):
    seen = {i["root_cause"] for i in report["issues"]}
    candidates = {i["id"]: i for i in state.get("open_issues", [])
                  if i.get("status") == "open" and i.get("severity") in ("S2", "S3")
                  and i.get("root_cause") and i["root_cause"] not in seen}
    for issue_id, ticket in fix_links(state, candidates, done_phase=pid).items():
        candidates[issue_id].update(status="resolved", resolved_at=c.now(),
                                    resolution={"by_ticket": ticket, "phase": pid, "audit": audit})


def set_status(a):
    with base.StateLock(a.state):
        state = load(a)
        if a.ticket:
            c.require(a.ticket in state["tickets"], "未知 ticket")
            c.require(a.status in base.TICKET_STATUSES, "ticket 状态无效")
            item = state["tickets"][a.ticket]
            c.require(not phase(state, item["phase"]).get("active_run"), "QA 运行中不改变 ticket 状态")
            cfg, root = c.config(a.ws)
            parallel_on = bool(par.settings(cfg))
            if a.status == "done":
                if parallel_on:
                    item["lock_check"] = validate_parallel_done(a, state, cfg, root, item)
                fm = validate_accept(a, state, cfg.get("qa", {}).get("replay_related", 0))
                c.require(a.note.strip(), "done 需记录非显然项/下游注意事项")
                item["accept_evidence"] = c.asset(a.accept_json)
                if parallel_on:
                    item["stage"] = "merged"
            if a.status == "failed" and parallel_on:
                c.require(item.get("stage") in ("impl_ready", "impl_running"), "并行模式下 failed 用于验证失败或执行者失败")
                item["stage"] = "tests_locked"   # same worktree, re-dispatched with the failure output
            if a.status == "failed":
                item["fix_attempts"] += 1
                if item["fix_attempts"] >= 2:
                    a.status = "escalated"
                    upsert_issue(state, {"phase": item["phase"], "ticket": a.ticket, "severity": "S1", "type": "escalated",
                                        "level": "L1", "root_cause": "escalated:" + a.ticket, "title": "ticket 两次自修失败，需要诊断", "detail": a.note})
            if a.status in ("stale", "pending"):
                if parallel_on:
                    item["stage"] = None      # spec changed: tests must be rewritten and re-locked
                    item.pop("tests_hash", None)
                item["fix_attempts"] = 0
                phase(state, item["phase"])["status"] = "pending"
            now = c.now()
            if a.status == "done" and fm.get("fixes"):
                if item["status"] == "done":
                    item.setdefault("done_at", item.get("updated_at"))
                else:
                    item["done_at"] = now
            item.update(status=a.status, note=a.note or item.get("note", ""), updated_at=now)
        else:
            ph = phase(state, a.phase)
            c.require(a.status in ("accepted", "qa_passed", "qa_failed", "risk_accepted"), "QA 只能由 qa start 启动；阶段状态无效")
            if a.status == "accepted":
                c.require(ph["status"] in ("qa_passed", "risk_accepted"), "须先完成 QA/记名风险接受，再记录人工抽验")
                ph["status"] = "accepted"
            elif a.status == "risk_accepted":
                c.require(not ph.get("active_run") and ph.get("last_audit"), "先完整 QA 并记录 qa_failed，再决定接受哪些残留")
                c.require(a.by and len(a.note.strip()) >= 30, "记名风险接受需 --by 与至少 30 字具体残留说明；不能自动调用")
                c.validate_assets([ph["last_audit"]])
                report = c.read(ph["last_audit"]["path"])
                c.validate_binding(a.ws, report["binding"], report["binding"])
                c.require(report["verdict"] == "FAIL", "风险接受只适用于已经完成的产品 FAIL，不可覆盖工具错误或缺失检查")
                ph.update(status="risk_accepted", human_override={"by": a.by, "note": a.note,
                          "at": c.now(), "qa_verdict": "FAIL", "audit": ph["last_audit"]})
                accepted = unresolved(state, a.phase)
                ph["human_override"]["issue_ids"] = [i["id"] for i in accepted]
                for item in accepted:
                    item.update(status="accepted", decision={"by": a.by, "note": a.note, "at": c.now()})
            else:
                binding = ph.get("active_run")
                c.require(binding and ph.get("merged_audit"), "缺当前 run 的 merge 结果")
                c.validate_assets([ph["merged_audit"]])
                report = c.read(ph["merged_audit"]["path"])
                c.validate_binding(a.ws, report.get("binding"), binding)
                c.validate_assets(report["merged_from"])
                c.require(report["verdict"] == ("PASS" if a.status == "qa_passed" else "FAIL"), "执行错误不计产品失败轮；set 必须与本轮 verdict 一致")
                c.require(all(v["execution"] == "completed" for v in report["levels"].values()), "测试未完成")
                for value in report["levels"].values():
                    validate_level(value)
                old = {i.get("root_cause"): i for i in unresolved(state, a.phase)}
                retests = {r["root_cause"]: r for r in report["retests"]}
                roots = {i["root_cause"] for i in report["issues"] if i["severity"] in ("S0", "S1")}
                for root, item in old.items():
                    c.require(root in retests or root in roots, f"merge 后新增/遗漏阻塞项: {root}")
                    if retests.get(root, {}).get("status") == "pass":
                        c.validate_assets(retests[root]["evidence"])
                        item.update(status="resolved", resolved_at=c.now(), resolution=ph["merged_audit"])
                        ph.setdefault("repair_failures", {})[root] = 0
                # A repeated finding after a recorded repair counts; discovering a new root does not.
                for root in (roots & set(old) if ph.get("qa_rounds", 0) else set()):
                    repair = old[root].get("repair")
                    c.require(repair and repair.get("id") != old[root].get("consumed_repair"), "同根问题再次进入 QA 前，须 issue repair 记录本次修复与局部复验")
                    c.validate_assets([repair["evidence"]])
                    old[root]["consumed_repair"] = repair["id"]
                    ph.setdefault("repair_failures", {})[root] = ph.get("repair_failures", {}).get(root, 0) + 1
                triage = a.status == "qa_passed" and c.config(a.ws)[0].get("qa", {}).get("s2_triage")
                for finding in report["issues"]:
                    upsert_issue(state, finding, keep_triage=triage)
                if a.status == "qa_passed":
                    c.require(not unresolved(state, a.phase), "仍有未解决 S0/S1，不能通过")
                    c.require(all(v["status"] == "done" for v in state["tickets"].values() if v["phase"] == a.phase), "存在未实施 ticket，不能算 QA 通过")
                    if triage:
                        missing = untriaged_s2(state, a.phase)
                        if missing:
                            # Register findings so the operator can decide them by ID and retry this run.
                            prior = c.read(a.state)
                            for finding in report["issues"]:
                                upsert_issue(prior, finding, keep_triage=True)
                            phase(prior, a.phase)["s2_triage_pending"] = missing
                            base.save_state(a.state, prior)
                            raise c.ContractError(f"阶段 {a.phase} 有未分类 S2 {missing}，须挂修复票、记名接受或暂不处理并写明理由")
                        ph.pop("s2_triage_pending", None)
                    resolve_ticket_fixes(state, a.phase, report, ph["merged_audit"])
                ph.update(status=a.status, qa_seq=binding["round"], qa_rounds=ph.get("qa_rounds", 0) + 1,
                          last_audit=ph.pop("merged_audit"), updated_at=c.now())
                if binding.get("mode") == "full" and binding.get("git_head"):
                    ph["full_git_head"] = binding["git_head"]  # recheck scope stays relative to the last full round
                    if "dirty_sources" in binding:
                        ph["full_dirty_sources"] = binding["dirty_sources"]
                    else:
                        ph.pop("full_dirty_sources", None)
                ph.pop("active_run")
        base.save_state(a.state, state)
    c.event(a.ws, "state_changed", ticket=a.ticket, phase=a.phase, status=a.status)
    return output({"status": a.status, "ticket": a.ticket, "phase": a.phase})


def upsert_issue(state, finding, *, keep_triage=False):
    rows = state.setdefault("open_issues", [])
    existing = next((i for i in rows if i.get("root_cause") == finding["root_cause"] and i.get("phase") == finding["phase"]), None)
    if existing:
        status = existing.get("status")
        if (keep_triage and status in ("accepted", "deferred")
                and existing.get("severity") in ("S2", "S3") and finding["severity"] in ("S2", "S3")):
            existing.update(finding, status=status, updated_at=c.now())
            return
        if status != "open":
            existing["reopened"] = existing.get("reopened", 0) + 1
        existing.update(finding, status="open", updated_at=c.now())
    else:
        rows.append({**finding, "id": max((i["id"] for i in rows), default=0) + 1,
                     "status": "open", "created_at": c.now()})


def list_issues(a):
    state = base.load_state(a.state)
    if state is None:
        print(f"[error] 状态文件不存在: {a.state}", file=sys.stderr)
        return 1
    rows = [i for i in state.get("open_issues", []) if not a.undecided or i.get("status") == "open"]
    if not rows:
        print("（无" + ("未决 " if a.undecided else "") + "issue）")
        return 0
    marks = {"open": "⏳", "deferred": "⏸"}
    for item in sorted(rows, key=lambda i: (i.get("severity", "S2"), i.get("id", 0))):
        mark = marks.get(item.get("status"), "✅")
        print(f"{mark} #{item['id']:<3} {item.get('severity','?')}/{item.get('type','?'):<10} "
              f"[{item.get('ticket') or '-'}] {item.get('title','')}")
        if item.get("detail"):
            print(f"      {item['detail']}")
        if item.get("decision"):
            print(f"      决策: {item['decision']}")
    return 0


def issue(a):
    if a.issue_cmd == "list":
        return list_issues(a)
    with base.StateLock(a.state):
        state = load(a)
        if a.issue_cmd == "add":
            finding = normalize_issue({"severity": a.severity, "level": a.level, "type": a.itype,
                                       "root_cause": a.root_cause, "title": a.title, "detail": a.detail, "ticket": a.ticket}, a.phase)
            phase(state, a.phase)
            upsert_issue(state, finding)
        else:
            item = next((i for i in state["open_issues"] if i["id"] == a.id), None)
            c.require(item, "未知 issue")
            c.require(a.note and len(a.note.strip()) >= 10, "记录具体修复或决策依据")
            if a.issue_cmd == "repair":
                ph = phase(state, item["phase"])
                c.require(not ph.get("active_run"), "不能在 QA 运行中补写修复记录")
                c.require(item["status"] == "open", "只能修复 open issue")
                c.require(a.evidence, "修复需局部复验日志 --evidence")
                item["repair"] = {"id": uuid.uuid4().hex, "at": c.now(), "source_hash": c.hashes(a.ws)["source_hash"],
                                  "note": a.note, "evidence": c.asset(a.evidence)}
                cfg, root = c.config(a.ws)
                s = par.settings(cfg)
                if s and item.get("severity") in ("S0", "S1"):
                    c.require(a.regression, f"并行模式下修复 S0/S1 必须同时加一条回归测试 --regression（放在 {s['regression_root']}/ 下）")
                    reg = c.inside(root, a.regression)
                    c.require(par.under(str(reg.relative_to(root)), s["regression_root"]) and reg.is_file(),
                              f"回归测试必须是 {s['regression_root']}/ 下的文件")
                    item["repair"]["regression"] = c.asset(reg)
            elif a.issue_cmd == "defer":
                c.require(item["severity"] in ("S2", "S3"), "只有 S2/S3 可暂不处理")
                item.update(status="deferred", decision={"note": a.note.strip(), "at": c.now()})
            else:
                c.require(a.by, "接受已知边界必须记录授权人 --by，不用于自动关闭已修问题")
                c.require(item["severity"] in ("S2", "S3"), "S0/S1 必须在完整 QA FAIL 后以阶段 risk_accepted 记录，不能逐条隐藏后变成 PASS")
                item.update(status="accepted", decision={"by": a.by, "note": a.note, "at": c.now()})
        base.save_state(a.state, state)
    c.event(a.ws, "issue_" + a.issue_cmd, issue_id=getattr(a, "id", None))
    return 0


def abort(a):
    c.require(a.reason and len(a.reason.strip()) >= 10, "中止需记录原因")
    with base.StateLock(a.state):
        state = load(a)
        ph = phase(state, a.phase)
        binding = ph.get("active_run")
        c.require(binding, "没有 active run")
        if ph.get("merged_audit"):
            verdict = c.read(ph["merged_audit"]["path"]).get("verdict")
            c.require(verdict == "ERROR" or (verdict == "PASS" and ph.get("s2_triage_pending")),
                      "已完成的产品 QA 不能 abort 抹掉轮次；必须据 verdict 设置状态")
        ph.setdefault("aborted_runs", []).append({"binding": binding, "reason": a.reason, "at": c.now()})
        ph["qa_seq"] = binding["round"]
        ph.pop("active_run")
        ph.pop("merged_audit", None)
        ph.pop("s2_triage_pending", None)
        ph["status"] = "impl_done"
        base.save_state(a.state, state)
    c.event(a.ws, "qa_aborted", run_id=binding["run_id"], reason=a.reason)
    return 0


def rearm(a):
    c.require(a.by and a.reason and len(a.reason.strip()) >= 10, "rearm 需人授权 --by 与具体 --reason")
    with base.StateLock(a.state):
        state = load(a)
        ph = phase(state, a.phase)
        c.require(ph.get("qa_rounds", 0) < MAX_ROUNDS, "累计四轮产品 QA 已耗尽，不能 rearm 突破")
        c.require(budget_reason(ph) == "same_root_repair_failed", "只为同根修复反复失败提供有授权的重启")
        ph.setdefault("rearms", []).append({"by": a.by, "reason": a.reason, "at": c.now(), "repair_failures": ph.get("repair_failures", {})})
        ph["repair_failures"] = {}
        base.save_state(a.state, state)
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ws")
    p.add_argument("--state")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("init", init), ("sync", sync)):
        sp = sub.add_parser(name); sp.add_argument("--tickets")
        if name == "sync":
            sp.add_argument("--reason", required=True); sp.add_argument("--impact-json")
        sp.set_defaults(func=fn)
    sub.add_parser("next").set_defaults(func=next_action)
    wi = sub.add_parser("widen")
    wi.add_argument("--ticket", required=True)
    wi.add_argument("--add", required=True, action="append")
    wi.add_argument("--reason", required=True)
    wi.set_defaults(func=widen)
    sub.add_parser("report").set_defaults(func=base.cmd_report)
    ss = sub.add_parser("set")
    ss.add_argument("--ticket"); ss.add_argument("--phase"); ss.add_argument("--status", required=True)
    ss.add_argument("--note", default=""); ss.add_argument("--accept-json"); ss.add_argument("--by")
    ss.add_argument("--lock-check-json")
    ss.set_defaults(func=set_status)
    qa = sub.add_parser("qa").add_subparsers(dest="qa_cmd", required=True)
    st = qa.add_parser("start"); st.add_argument("--phase", required=True)
    st.add_argument("--environment", required=True); st.add_argument("--artifact-manifest", required=True)
    st.add_argument("--mode", choices=("full", "recheck"), default="full"); st.set_defaults(func=start)
    mg = qa.add_parser("merge"); mg.add_argument("--phase", required=True); mg.set_defaults(func=merge)
    ab = qa.add_parser("abort"); ab.add_argument("--phase", required=True); ab.add_argument("--reason", required=True); ab.set_defaults(func=abort)
    iss = sub.add_parser("issue").add_subparsers(dest="issue_cmd", required=True)
    il = iss.add_parser("list"); il.add_argument("--undecided", action="store_true"); il.set_defaults(func=issue)
    ia = iss.add_parser("add"); ia.add_argument("--phase", required=True); ia.add_argument("--ticket", default="")
    ia.add_argument("--severity", required=True); ia.add_argument("--level", required=True); ia.add_argument("--type", dest="itype", default="debt")
    ia.add_argument("--root-cause", required=True); ia.add_argument("--title", required=True); ia.add_argument("--detail", default=""); ia.set_defaults(func=issue)
    for name in ("repair", "accept-risk"):
        sp = iss.add_parser(name); sp.add_argument("--id", type=int, required=True); sp.add_argument("--note", required=True)
        sp.add_argument("--by"); sp.add_argument("--evidence"); sp.add_argument("--regression"); sp.set_defaults(func=issue)
    ide = iss.add_parser("defer")
    ide.add_argument("--id", type=int, required=True); ide.add_argument("--note", required=True); ide.set_defaults(func=issue)
    tl = sub.add_parser("tests").add_subparsers(dest="tests_cmd", required=True)
    lk = tl.add_parser("lock"); lk.add_argument("--ticket", required=True); lk.add_argument("--red-json")
    lk.add_argument("--relock", action="store_true"); lk.add_argument("--note", default=""); lk.set_defaults(func=tests_lock)
    cl = sub.add_parser("claim"); cl.add_argument("--ticket", required=True); cl.add_argument("--worktree", required=True)
    cl.add_argument("--branch", required=True); cl.set_defaults(func=claim)
    ir = sub.add_parser("impl-report"); ir.add_argument("--ticket", required=True); ir.add_argument("--report", required=True)
    ir.set_defaults(func=impl_report)
    re = sub.add_parser("rearm"); re.add_argument("--phase", required=True); re.add_argument("--reason", required=True); re.add_argument("--by", required=True); re.set_defaults(func=rearm)
    a = p.parse_args()
    a.ws = str(Path(base.resolve_ws(a.ws)).resolve())
    a.state = str(Path(a.state).resolve()) if a.state else str(Path(a.ws) / "waves/state.json")
    if hasattr(a, "tickets"):
        a.tickets = str(Path(a.tickets).resolve()) if a.tickets else str(Path(a.ws) / "tickets")
    try:
        return a.func(a)
    except (c.ContractError, OSError, KeyError, TypeError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
