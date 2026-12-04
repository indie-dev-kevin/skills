#!/usr/bin/env python3
"""D0, artifact provenance, executable ticket acceptance and resource locking."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import _legacy_state as base
import parallel as par
import workflow_contract as c


def preflight(a):
    cfg, root = c.config(a.ws)
    checks = cfg["preflight"].get(a.stage)
    c.require(isinstance(checks, list) and checks, f"preflight.{a.stage} 必须配置实际检查")
    ids = [x.get("id") for x in checks]
    c.require(all(ids) and len(set(ids)) == len(ids), "D0 检查 id 必须非空且唯一")
    c.require(any(x.get("expect_exit", 0) == 0 for x in checks), "D0 必须包含一条预期成功的正例，验证执行器确实可用")
    c.require(any(x.get("expect_exit", 0) != 0 for x in checks), "D0 必须包含一条预期失败的反例，验证错误不会被吞")
    before = c.hashes(a.ws)
    rows = []
    for check in checks:
        c.require(isinstance(check.get("run"), str) and check["run"].strip(), "D0 缺 run")
        expected = check.get("expect_exit", 0)
        c.require(type(expected) is int and expected >= 0, "expect_exit 必须是非负整数")
        rc, evidence = c.command(a.ws, check["run"], f"D0:{a.stage}:{check['id']}", check.get("timeout", 300), shell=True)
        rows.append({"id": check["id"], "status": "pass" if rc == expected else "fail",
                     "exit_code": rc, "expected_exit": expected, "evidence": [evidence]})
    after = c.hashes(a.ws)
    stable = all(before[k] == after[k] for k in ("config_hash", "harness_hash"))
    report = {"stage": a.stage, "status": "pass" if stable and all(x["status"] == "pass" for x in rows) else "fail",
              "python": str(Path(sys.executable).resolve()), "at": c.now(), **after, "checks": rows}
    path = Path(a.ws) / f"waves/preflight-{a.stage}.json"
    c.write(path, report)
    print(json.dumps({"status": report["status"], "report": str(path)}, ensure_ascii=False))
    return 0 if report["status"] == "pass" else 1


def stamp(a):
    before = c.hashes(a.ws)
    artifacts = [c.asset(p) for p in a.artifact]
    rc, evidence = c.command(a.ws, a.probe, "artifact_probe", a.timeout, shell=True)
    c.require(rc == 0, "运行产物版本探测失败，未签发产物清单")
    c.require(before == c.hashes(a.ws), "探测期间源码/规格/工具发生变化")
    c.validate_assets(artifacts)
    c.write(a.out, {"environment": a.environment, "source_hash": before["source_hash"],
                   "at": c.now(), "artifacts": artifacts, "probe_exit": rc, "probe_evidence": [evidence]})
    print(a.out)
    return 0


def execute_accept(a, root, accepts, label, archive):
    accept = accepts[0]
    c.require(isinstance(accept.get("run"), str) and accept["run"].strip(), "accept.run 为空")
    e2e = {}
    for contract in accepts:
        if contract.get("form") == "E2E":
            result = c.inside(root, contract["result"])
            scenario = tuple(contract[key] for key in ("entry", "action", "outcome"))
            e2e[(result, scenario)] = None
    assets = []

    def check_freshness():
        for result, _ in e2e:
            c.require(not result.exists(), f"E2E 输出必须是本次新文件，先清理旧结果: {result}")

    def collect_evidence():
        for index, (result, scenario) in enumerate(e2e):
            directory = archive if index == 0 else archive / f"contract-{index}"
            assets.extend(archive_e2e_result(result, scenario, directory))

    # Fail early for a stale result, and recheck after acquiring the shared execution lock.
    check_freshness()
    rc, evidence = c.command(a.ws, accept["run"], label, accept.get("timeout", a.timeout), shell=True,
                             before=check_freshness if e2e else None,
                             on_success=collect_evidence if e2e and not a.expect_red else None)
    status = "pass" if rc == 0 else "fail"
    if a.expect_red:
        status = "red" if rc != 0 else "green"
    return {"status": status, "exit_code": rc, "evidence": [evidence, *assets]}


def archive_e2e_result(result, scenario, directory):
    ui = c.read(result)
    c.require(ui.get("status") == "pass" and type(ui.get("assertions")) is int and ui["assertions"] > 0,
              "E2E 必须有实际成功断言，零用例不算通过")
    c.require(tuple(ui.get(key) for key in ("entry", "action", "outcome")) == scenario,
              "E2E 结果未覆盖票面入口/操作/业务结果")
    c.validate_assets(ui.get("evidence"))
    directory.mkdir(parents=True)
    assets = []
    for number, source in enumerate([c.asset(result), *ui["evidence"]]):
        target = directory / f"{number}-{Path(source['path']).name}"
        shutil.copyfile(source["path"], target)
        saved = c.asset(target)
        c.require(saved["sha256"] == source["sha256"], "E2E 证据归档期间发生变化")
        assets.append(saved)
    return assets


def acceptance(a):
    cfg, root = c.config(a.ws)
    replay_cap = a.replay_related
    if replay_cap is not None:
        c.require(not a.expect_red, "--replay-related 不能与 --expect-red 同时使用")
        if replay_cap is True:
            replay_cap = cfg.get("qa", {}).get("replay_related", 5)
        c.require(replay_cap >= 0, "--replay-related 上限必须是非负整数")
    c.preflight_valid(a.ws, "tools")
    paths = list((Path(a.ws) / "tickets").rglob("prompt.md"))
    candidates = [(p, c.ticket_fm(p)) for p in paths]
    matches = [(p, fm) for p, fm in candidates if str(fm.get("ticket") or p.parent.name) == a.ticket]
    c.require(len(matches) == 1, "ticket 不存在或重复")
    path, fm = matches[0]
    c.require(not c.ticket_errors(fm), "; ".join(c.ticket_errors(fm)))
    accepts = fm.get("accept")
    c.require(isinstance(accepts, list) and accepts, "accept 为空")
    before = c.identity(a.ws, a.environment, a.artifact_manifest)
    binding = {**before, "ticket": a.ticket, "ticket_hash": c.file_hash(path), "run_id": uuid.uuid4().hex}
    s = par.settings(cfg)
    if s:
        binding["tests_hash"] = par.tests_hash(root, s, a.ticket)
    c.require(not a.expect_red or s, "--expect-red 只用于并行模式（workflow.json 有 parallel 段）")
    rows = []
    archive = Path(a.ws) / "waves/evidence" / binding["run_id"]
    for index, accept in enumerate(accepts):
        row = {"index": index, "name": accept.get("name"), "form": accept.get("form"),
               **execute_accept(a, root, [accept], f"accept:{a.ticket}:{index}", archive / f"accept-{index}")}
        rows.append(row)
    related = replay_related(a, root, replay_cap, archive) if replay_cap is not None else None
    c.require(before == c.identity(a.ws, a.environment, a.artifact_manifest), "验收期间源码/规格/工具/产物变化，请重新运行")
    if s:
        c.require(binding["tests_hash"] == par.tests_hash(root, s, a.ticket), "验收期间测试文件被改动，请重新运行")
    if a.expect_red:
        report = {"binding": binding, "mode": "red", "at": c.now(), "checks": rows,
                  "status": "red" if all(x["status"] == "red" for x in rows) else "not_red"}
        out = Path(a.ws) / "waves/accept" / f"{a.ticket}-red-{binding['run_id']}.json"
        c.write(out, report)
        c.event(a.ws, "red_check", ticket=a.ticket, status=report["status"], report=str(out))
        print(json.dumps({"status": report["status"], "red_json": str(out),
                          "green": [x["name"] for x in rows if x["status"] == "green"]}, ensure_ascii=False))
        return 0 if report["status"] == "red" else 1
    report = {"binding": binding, "status": "pass" if all(x["status"] == "pass" for x in rows) else "fail",
              "at": c.now(), "checks": rows}
    if related is not None:
        report["related_replay"] = related
        if any(row["status"] != "pass" for row in related["checks"]):
            report["status"] = "fail"
    out = Path(a.ws) / "waves/accept" / f"{a.ticket}-{binding['run_id']}.json"
    c.write(out, report)
    c.event(a.ws, "accept_complete", ticket=a.ticket, status=report["status"], report=str(out))
    print(json.dumps({"status": report["status"], "accept_json": str(out)}, ensure_ascii=False))
    return 0 if report["status"] == "pass" else 1


def replay_related(a, root, cap, archive):
    state = c.read(Path(a.ws) / "waves/state.json")
    meta, errors = base.load_tickets(state["tickets_dir"])
    c.require(not errors, f"ticket 读取失败: {errors}")
    selected, skipped = c.related_selection(state, meta, a.ticket, cap)
    rows = []
    for index, (command, accepts) in enumerate(c.related_commands(meta, selected)):
        label = f"accept:{a.ticket}:related:{command['ticket']}:{command['index']}"
        rows.append({**command, **execute_accept(a, root, accepts, label, archive / f"related-{index}")})
    return {"selected": selected, "skipped_over_cap": skipped, "checks": rows}


def lock_check(a):
    """Check locked tests and scope before merging a worktree branch."""
    cfg, root = c.config(a.ws)
    s = par.settings(cfg)
    c.require(s, "lock-check 只用于并行模式")
    if a.waive_same_module:
        c.require(a.reason and len(a.reason.strip()) >= 10, "--waive-same-module 需 --reason 记录至少 10 字核对依据")
    state = c.read(Path(a.ws) / "waves/state.json")
    item = state["tickets"].get(a.ticket)
    c.require(item and item.get("branch"), "这张票没有 claim 记录（没有分支）")
    meta = par.ticket_meta(state)
    if a.waive_same_module:
        branch_head = par.git(root, "rev-parse", item["branch"])
        integration_head = par.git(root, "rev-parse", "HEAD")
        files = par.changed_files(root, integration_head, branch_head, exact_paths=True)
    else:
        files = par.changed_files(root, "HEAD", item["branch"])
        branch_head = par.git(root, "rev-parse", item["branch"])
        integration_head = par.git(root, "rev-parse", "HEAD")
    touches = meta[a.ticket]["touches"]
    test_dirs = (s["accept_root"], s["regression_root"])
    if a.waive_same_module:
        test_dirs = tuple(c.inside(root, directory).relative_to(root).as_posix() for directory in test_dirs)
    locked = [f for f in files if any(par.under(f, directory) for directory in test_dirs)]
    outside = [f for f in files if f not in locked and not par.matches(f, touches, legacy=not a.waive_same_module)]
    details = {}
    if a.waive_same_module:
        same = [f for f in outside if par.same_module(f, touches)]
        cross = [f for f in outside if f not in same]
        details.update(outside_same_module=same, outside_cross_module=cross)
        if same and not cross and not locked:
            protected = [m["touches"] for tid, m in meta.items() if tid != a.ticket and
                         (m["exclusive"] or state["tickets"].get(tid, {}).get("stage") in ("impl_running", "impl_ready"))]
            if not any(par.matches(f, globs, legacy=False) for f in same for globs in protected):
                details["waived"] = {"files": same, "reason": a.reason.strip()}
    status = "pass" if not locked and (not outside or "waived" in details) else "fail"
    report = {"ticket": a.ticket, "status": status, "branch": item["branch"],
              "branch_head": branch_head, "integration_head": integration_head,
              "changed_files": files, "edited_locked_tests": locked, "outside_touches": outside, "at": c.now(), **details}
    out = Path(a.ws) / "waves/lockcheck" / f"{a.ticket}-{uuid.uuid4().hex}.json"
    c.write(out, report)
    c.event(a.ws, "lock_check", ticket=a.ticket, status=status, **({"waived": True} if "waived" in details else {}))
    print(json.dumps({"status": status, "lock_check_json": str(out), "edited_locked_tests": locked,
                      "outside_touches": outside, **details}, ensure_ascii=False))
    return 0 if status == "pass" else 1


def check(a):
    cfg, root = c.config(a.ws)
    skills = Path(__file__).resolve().parents[3].parent
    # Handoff checks use the same xuqiu scripts that define the current anchors.
    xuqiu = skills / "xuqiu" / "scripts"
    zhixing = Path(__file__).resolve().parent
    # Installed and staging layouts deliberately have identical sibling structure.
    jobs = [([sys.executable, str(zhixing / "dag_lint.py"), str(Path(a.ws) / "tickets")], {0, 2}),
            ([sys.executable, str(xuqiu / "coverage_lint.py"), "--ws", a.ws], {0}),
            ([sys.executable, str(xuqiu / "authority_lint.py"), "--ws", a.ws, "check"], {0}),
            ([sys.executable, str(xuqiu / "adr_check.py"), "--ws", a.ws, "--repo-root", str(root)], {0, 2})]
    for argv, allowed in jobs:
        completed = subprocess.run(argv, cwd=root)
        if completed.returncode not in allowed:
            return 1
    print("四项静态检查通过；warning 单独评估，不把 exit 2 当结构失败。")
    return 0


def run_command(a):
    argv = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
    c.require(argv, "run 缺命令")
    rc, evidence = c.command(a.ws, argv, a.label, a.timeout)
    print(json.dumps({"exit_code": rc, "evidence": evidence}, ensure_ascii=False))
    return rc


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ws", required=True)
    sub = p.add_subparsers(dest="command", required=True)
    pf = sub.add_parser("preflight")
    pf.add_argument("--stage", choices=("tools", "integration"), required=True)
    pf.set_defaults(func=preflight)
    st = sub.add_parser("stamp")
    st.add_argument("--environment", required=True)
    st.add_argument("--artifact", action="append", required=True)
    st.add_argument("--probe", required=True, help="实际查询运行实例版本的命令；不是 echo 一个本地期望值")
    st.add_argument("--out", required=True)
    st.add_argument("--timeout", type=int, default=60)
    st.set_defaults(func=stamp)
    ac = sub.add_parser("accept")
    ac.add_argument("--ticket", required=True)
    ac.add_argument("--environment", required=True)
    ac.add_argument("--artifact-manifest", required=True)
    ac.add_argument("--timeout", type=int, default=300)
    ac.add_argument("--expect-red", action="store_true", help="功能实现前跑：每条都必须失败，才能 tests lock")
    ac.add_argument("--replay-related", nargs="?", type=int, const=True, metavar="N",
                    help="重放最多 N 张 touches 有交集的已完成票；省略 N 用 qa.replay_related 或 5")
    ac.set_defaults(func=acceptance)
    lc = sub.add_parser("lock-check", help="合并前：分支没改锁定测试、没超出 touches")
    lc.add_argument("--ticket", required=True)
    lc.add_argument("--waive-same-module", action="store_true")
    lc.add_argument("--reason")
    lc.set_defaults(func=lock_check)
    ch = sub.add_parser("check")
    ch.set_defaults(func=check)
    fp = sub.add_parser("fingerprint")
    fp.set_defaults(func=lambda a: print(json.dumps(c.hashes(a.ws), ensure_ascii=False)) or 0)
    run = sub.add_parser("run", help="在共享验证锁内跑一次命令；用于返工复验与回归 runner")
    run.add_argument("--label", required=True)
    run.add_argument("--timeout", type=int, default=300)
    run.add_argument("argv", nargs=argparse.REMAINDER)
    run.set_defaults(func=run_command)
    a = p.parse_args()
    a.ws = str(Path(a.ws).resolve())
    try:
        return a.func(a)
    except (c.ContractError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
