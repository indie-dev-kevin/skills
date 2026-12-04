"""Parallel mode tests: scheduling, red-first lock, worktree claim, lock-check, recheck scope.
Temporary git repositories only; no network or live DB."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml
import parallel as par
import workflow_contract as c

SCRIPTS = Path(__file__).resolve().parent

# ticket -> (phase, touches, exclusive, depends_on)
TICKETS = {
    "A": ("D1", ["src/a.py"], [], []),
    "B": ("D1", ["src/b.py"], [], []),
    "C": ("D1", ["src/a.py"], [], []),              # same file as A
    "E": ("D1", ["src/e.py"], ["db-migration"], []),
    "F": ("D1", ["src/f.py"], ["db-migration"], []),  # same exclusive tag as E
    "G": ("D2", ["src/g.py"], [], ["A"]),
}


class ParallelTests(unittest.TestCase):
    def setUp(self, start_after="merged", max_impl=3):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.ws = self.root / "doc"
        for p in ("src", "doc/verify", "doc/authority", "qa/accept", "qa/regression", "build"):
            (self.root / p).mkdir(parents=True)
        (self.root / ".gitignore").write_text(".zhixing/\ndoc/waves/\n")
        (self.root / "src/base.py").write_text("base = 1\n")
        (self.root / "build/app.bin").write_text("build\n")
        (self.ws / "verify/probe.py").write_text("print('ok')\n")
        cfg = {"schema_version": 2, "release": c.RELEASE, "project_root": "..",
               "source_paths": ["src"], "harness_paths": ["doc/verify"], "runtime": {"capacity": 1},
               "parallel": {"max_impl": max_impl, "executor": "codex", "worktree_root": ".zhixing/wt"},
               "tests": {"accept_root": "qa/accept", "regression_root": "qa/regression"},
               "integration_after": [], "preflight": {stage: [
                   {"id": "positive", "run": f"{sys.executable} doc/verify/probe.py", "expect_exit": 0},
                   {"id": "negative", "run": "exit 2", "expect_exit": 2}] for stage in ("tools", "integration")}}
        c.write(self.ws / "workflow.json", cfg)
        self.yaml("requirements.yaml", {"requirements": [{"id": f"REQ-{t}", "source": "request", "text": t, "domain": "SYS", "priority": "P0", "status": "pending"} for t in TICKETS]})
        self.yaml("authority/flows.yaml", {"kind": "flow", "records": [{"id": "FLOW:F-001", "title": "x", "status": "active", "body": "x"}]})
        scope = {lv: ["check"] for lv in c.LEVELS}
        self.yaml("phase-plan.yaml", {"phases": [
            {"id": "D1", "order": 10, "goal": "one", "qa_scope": scope},
            {"id": "D2", "order": 20, "goal": "two", "start_after": start_after, "depends_on_phases": ["D1"], "qa_scope": scope}],
            "final_rehearsal": {"scenarios": ["all"]}})
        for t, (ph, touches, ex, deps) in TICKETS.items():
            fm = {"ticket": t, "track": "SYS", "phase": ph, "req_refs": [f"REQ-{t}"], "depends_on": deps,
                  "touches": touches, "exclusive": ex, "blueprint_refs": ["FLOW:F-001"],
                  "accept": [{"name": f"{t} marker", "form": "API",
                              "run": f"{sys.executable} qa/accept/{t}/check.py", "counterfeit": "marker missing fails"}]}
            d = self.ws / f"tickets/{t}"
            d.mkdir(parents=True)
            (d / "prompt.md").write_text("---\n" + yaml.safe_dump(fm, sort_keys=False) + "---\nwork\n")
        c.write(self.ws / "authority/_snapshot.json", {"hashes": {"FLOW:F-001": "test"}})
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.invalid"); self.git("config", "user.name", "t")
        self.git("add", "-A"); self.git("commit", "-qm", "init")
        self.log = self.ws / "qa-result.log"
        self.log.write_text("evidence\n")
        self.tool("workflow.py", "preflight", "--stage", "tools")
        self.tool("workflow.py", "preflight", "--stage", "integration")
        self.tool("task_state.py", "init")
        self.manifest = self.ws / "waves/deployment.json"

    def tearDown(self):
        self.temporary.cleanup()

    def yaml(self, path, value):
        p = self.ws / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False))

    def git(self, *args, cwd=None):
        p = subprocess.run(["git", "-C", str(cwd or self.root), *args], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def tool(self, name, *args, ok=True):
        p = subprocess.run([sys.executable, str(SCRIPTS / name), "--ws", str(self.ws), *args],
                           cwd=self.root, text=True, capture_output=True)
        (self.assertEqual if ok else self.assertNotEqual)(p.returncode, 0, p.stdout + p.stderr)
        return p

    def state(self):
        return c.read(self.ws / "waves/state.json")

    def edit_state(self, fn):
        s = self.state(); fn(s); c.write(self.ws / "waves/state.json", s)

    def plan(self):
        cfg, _ = c.config(self.ws)
        return par.schedule(self.state(), str(self.ws), cfg)

    def stamp(self):
        self.tool("workflow.py", "stamp", "--environment", "fx", "--artifact", str(self.root / "build/app.bin"),
                  "--probe", f"{sys.executable} doc/verify/probe.py", "--out", str(self.manifest))

    def write_test(self, t):
        name = {"A": "a", "B": "b", "C": "a", "E": "e", "F": "f", "G": "g"}[t]
        d = self.root / f"qa/accept/{t}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "check.py").write_text(
            f"import pathlib,sys\np=pathlib.Path('src/{name}.py')\nsys.exit(0 if p.exists() and 'done_{t}' in p.read_text() else 1)\n")
        self.git("add", "-A"); self.git("commit", "-qm", f"tests {t}")

    def lock_tests(self, t):
        self.write_test(t); self.stamp()
        p = self.tool("workflow.py", "accept", "--ticket", t, "--environment", "fx", "--artifact-manifest", str(self.manifest), "--expect-red")
        self.tool("task_state.py", "tests", "lock", "--ticket", t, "--red-json", json.loads(p.stdout)["red_json"])

    def claim(self, t):
        wt = self.root / f".zhixing/wt/{t}"
        self.git("worktree", "add", "-q", str(wt), "-b", f"t/{t}", "HEAD")
        self.tool("task_state.py", "claim", "--ticket", t, "--worktree", str(wt), "--branch", f"t/{t}")
        return wt

    def implement(self, wt, t, path=None, extra=None):
        name = {"A": "a", "B": "b", "C": "a", "E": "e", "F": "f", "G": "g"}[t]
        (wt / (path or f"src/{name}.py")).write_text(f"value = 'done_{t}'\n")
        if extra:
            target = wt / extra
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("changed\n")
        self.git("add", "-A", cwd=wt); self.git("commit", "-qm", f"impl {t}", cwd=wt)
        report = self.ws / f"impl-{t}.md"
        report.write_text("built, unit tests pass\n")
        self.tool("task_state.py", "impl-report", "--ticket", t, "--report", str(report))

    def verify_and_merge(self, t, *lock_options):
        p = self.tool("workflow.py", "lock-check", "--ticket", t, *lock_options)
        lock = json.loads(p.stdout)["lock_check_json"]
        self.git("merge", "-q", "--no-ff", "-m", f"merge {t}", f"t/{t}")
        self.stamp()
        p = self.tool("workflow.py", "accept", "--ticket", t, "--environment", "fx", "--artifact-manifest", str(self.manifest))
        self.tool("task_state.py", "set", "--ticket", t, "--status", "done", "--note", "verified in fixture",
                  "--accept-json", json.loads(p.stdout)["accept_json"], "--lock-check-json", lock)

    # ── scheduling ──────────────────────────────────────────────
    def test_next_asks_for_tests_first_for_every_ready_ticket(self):
        out = json.loads(self.tool("task_state.py", "next").stdout)
        self.assertEqual(out["action"], "parallel")
        self.assertEqual([x["ticket"] for x in out["write_tests"]], ["A", "B", "C", "E", "F"])
        self.assertEqual(out["dispatch"], [])

    def test_dispatch_respects_slots_touches_and_exclusive(self):
        self.edit_state(lambda s: [s["tickets"][t].update(stage="tests_locked") for t in "ABCEF"])
        plan = self.plan()
        self.assertEqual([x["ticket"] for x in plan["dispatch"]], ["A", "B", "E"])
        reasons = {d["ticket"]: d.get("reason") for d in plan["deferred"]}
        self.assertEqual(reasons, {"C": "touches", "F": "exclusive"})

    def test_slot_limit(self):
        def fn(s):
            for t in "ABCEF":
                s["tickets"][t]["stage"] = "tests_locked"
            s["tickets"]["A"]["stage"] = "impl_running"
            s["tickets"]["B"]["stage"] = "impl_running"
        self.edit_state(fn)
        plan = self.plan()
        self.assertEqual([x["ticket"] for x in plan["dispatch"]], ["E"])
        self.assertEqual(plan["free_slots"], 0)

    def test_lookahead_only_when_start_after_merged(self):
        def fn(s):
            for t in "ABCEF":
                s["tickets"][t].update(status="done", stage="merged")
        self.edit_state(fn)
        out = json.loads(self.tool("task_state.py", "next").stdout)
        self.assertEqual(out["action"], "qa_gate")
        self.assertEqual([x["ticket"] for x in out["lookahead"]["write_tests"]], ["G"])

    def test_no_lookahead_by_default(self):
        self.tearDown(); self.setUp(start_after="qa_passed")
        def fn(s):
            for t in "ABCEF":
                s["tickets"][t].update(status="done", stage="merged")
        self.edit_state(fn)
        out = json.loads(self.tool("task_state.py", "next").stdout)
        self.assertEqual(out["action"], "qa_gate")
        self.assertNotIn("lookahead", out)

    def test_lookahead_ticket_never_verifies_during_qa(self):
        def fn(s):
            for t in "ABCEF":
                s["tickets"][t].update(status="done", stage="merged")
            s["tickets"]["G"]["stage"] = "impl_ready"
        self.edit_state(fn)
        self.assertEqual(self.plan()["verify"], [])

    # ── red-first and locking ────────────────────────────────────
    def test_green_before_impl_is_rejected(self):
        self.write_test("A")
        (self.root / "src/a.py").write_text("value = 'done_A'\n")   # already satisfied -> test proves nothing
        self.stamp()
        p = self.tool("workflow.py", "accept", "--ticket", "A", "--environment", "fx", "--artifact-manifest", str(self.manifest), "--expect-red", ok=False)
        red = json.loads(p.stdout)
        self.assertEqual(red["status"], "not_red")
        self.tool("task_state.py", "tests", "lock", "--ticket", "A", "--red-json", red["red_json"], ok=False)

    def test_full_ticket_pipeline(self):
        self.lock_tests("A")
        self.assertEqual(self.state()["tickets"]["A"]["stage"], "tests_locked")
        wt = self.claim("A")
        self.implement(wt, "A")
        self.verify_and_merge("A")
        item = self.state()["tickets"]["A"]
        self.assertEqual((item["status"], item["stage"]), ("done", "merged"))

    def test_relock_is_recorded_and_needs_reason(self):
        self.lock_tests("A")
        (self.root / "qa/accept/A/check.py").write_text((self.root / "qa/accept/A/check.py").read_text() + "# fixed assertion\n")
        self.tool("task_state.py", "tests", "lock", "--ticket", "A", "--relock", "--note", "short", ok=False)
        self.tool("task_state.py", "tests", "lock", "--ticket", "A", "--relock", "--note", "测试把状态名写成了 done，PRD 里是 completed，已改正")
        item = self.state()["tickets"]["A"]
        self.assertEqual(len(item["relocks"]), 1)
        self.assertEqual(item["tests_hash"], item["relocks"][0]["to"])

    def test_claim_refused_before_tests_locked(self):
        wt = self.root / ".zhixing/wt/A"
        self.git("worktree", "add", "-q", str(wt), "-b", "t/A", "HEAD")
        self.tool("task_state.py", "claim", "--ticket", "A", "--worktree", str(wt), "--branch", "t/A", ok=False)

    def test_lock_check_catches_edited_test_and_outside_touches(self):
        self.lock_tests("A")
        wt = self.claim("A")
        self.implement(wt, "A", extra="qa/accept/A/check.py")
        out = json.loads(self.tool("workflow.py", "lock-check", "--ticket", "A", ok=False).stdout)
        self.assertEqual(out["edited_locked_tests"], ["qa/accept/A/check.py"])
        self.tearDown(); self.setUp()
        self.lock_tests("A")
        wt = self.claim("A")
        self.implement(wt, "A", extra="src/router.py")
        out = json.loads(self.tool("workflow.py", "lock-check", "--ticket", "A", ok=False).stdout)
        self.assertEqual(out["outside_touches"], ["src/router.py"])
        self.assertEqual(set(out), {"status", "lock_check_json", "edited_locked_tests", "outside_touches"})
        report = c.read(out["lock_check_json"])
        self.assertEqual(set(report), {"ticket", "status", "branch", "branch_head", "integration_head",
                                       "changed_files", "edited_locked_tests", "outside_touches", "at"})

    def test_same_module_uses_fixed_directory_before_first_wildcard(self):
        for path, glob, expected in [
            ("MyApp/Draft/Sub/x.swift", "MyApp/Draft/**", True),
            ("MyApp/Drafts/x.swift", "MyApp/Draft/**", False),
            ("MyApp/Home/y.swift", "MyApp/Draft/**", False),
            ("src/core/other.py", "./src/core/a?.py", True),
            ("src/core/other.py", "src/core/[ab].py", True),
            ("src/core/other.py", "src/core/a.py", True),
            ("src/core/other.py", "src/co*/a.py", False),
            ("src/core/other.py", "src/a.py", False),
            ("src/other.py", "./src/a?.py", False),
            ("src/other.py", "src/[ab].py", False),
            ("src/other.py", "src/a.py", False),
            ("src/other.py", "src*/x.py", False),
            ("src/other.py", "*.py", False),
            ("src/other.py", "**/other.py", False),
            ("src/other.py", "src", False),
            (".hidden/other.py", ".hidden/a.py", False),
            (".hidden/core/other.py", ".hidden/core/a.py", True),
        ]:
            with self.subTest(path=path, glob=glob):
                self.assertEqual(par.same_module(path, [glob]), expected)
        self.assertTrue(par.same_module("src/core/other.py", ["root.py", "other/**", "src/core/a.py"]))

    def waiver_scope(self):
        for tid, name in (("A", "a"), ("B", "b"), ("E", "e")):
            path = self.ws / f"tickets/{tid}/prompt.md"
            path.write_text(path.read_text().replace(f"- src/{name}.py\n", f"- src/{name}.py\n- src/core/{name}.py\n"))
        self.tool("task_state.py", "sync", "--reason", "fixture defines two-level waiver modules")

    def test_waived_lock_check_is_audited_and_allows_done(self):
        self.waiver_scope()
        self.lock_tests("A")
        wt = self.claim("A")
        self.implement(wt, "A", extra="src/core/补充.py")
        reason = "补齐同模块内遗漏的辅助实现文件"
        self.tool("workflow.py", "lock-check", "--ticket", "A",
                  "--waive-same-module", "--reason", "太短", ok=False)
        self.verify_and_merge("A", "--waive-same-module", "--reason", reason)
        item = self.state()["tickets"]["A"]
        self.assertEqual(item["status"], "done")
        report = c.read(item["lock_check"]["path"])
        self.assertEqual(report["outside_touches"], ["src/core/补充.py"])
        self.assertEqual(report["outside_same_module"], ["src/core/补充.py"])
        self.assertEqual(report["outside_cross_module"], [])
        self.assertEqual(report["waived"], {"files": ["src/core/补充.py"], "reason": reason})
        events = [json.loads(line) for line in (self.ws / "waves/events.jsonl").read_text().splitlines()]
        self.assertIs(next(row for row in events if row["kind"] == "lock_check")["waived"], True)

    def test_lock_check_waiver_rejects_protected_changes(self):
        cases = [
            ("other/x.py", [], [], ["other/x.py"], None),
            ("src/unowned.py", [], [], ["src/unowned.py"], None),
            ("qa/regression/check.py", ["qa/regression/check.py"], [], [], None),
            ("src/core/b.py", [], ["src/core/b.py"], [], "impl_running"),
            ("src/core/b.py", [], ["src/core/b.py"], [], "impl_ready"),
            ("src/core/e.py", [], ["src/core/e.py"], [], None),
        ]
        for index, (path, locked, same, cross, stage) in enumerate(cases):
            with self.subTest(path=path, stage=stage):
                if index:
                    self.tearDown()
                    self.setUp()
                self.waiver_scope()
                self.lock_tests("A")
                wt = self.claim("A")
                self.implement(wt, "A", extra=path)
                if stage:
                    self.edit_state(lambda s: s["tickets"]["B"].update(stage=stage))
                if locked:
                    config = self.ws / "workflow.json"
                    cfg = c.read(config)
                    cfg["tests"]["regression_root"] = "./qa/regression"
                    c.write(config, cfg)
                out = json.loads(self.tool("workflow.py", "lock-check", "--ticket", "A",
                                           "--waive-same-module", "--reason", "核对同模块实际改动范围", ok=False).stdout)
                report = c.read(out["lock_check_json"])
                self.assertEqual(report["edited_locked_tests"], locked)
                self.assertEqual(report["outside_same_module"], same)
                self.assertEqual(report["outside_cross_module"], cross)
                self.assertNotIn("waived", report)

    def test_done_refused_before_merge(self):
        self.lock_tests("A")
        wt = self.claim("A")
        self.implement(wt, "A")
        lock = json.loads(self.tool("workflow.py", "lock-check", "--ticket", "A").stdout)["lock_check_json"]
        # copy the change without merging the branch: accept passes but the branch is not in integration
        (self.root / "src/a.py").write_text("value = 'done_A'\n")
        self.stamp()
        acc = json.loads(self.tool("workflow.py", "accept", "--ticket", "A", "--environment", "fx", "--artifact-manifest", str(self.manifest)).stdout)
        self.tool("task_state.py", "set", "--ticket", "A", "--status", "done", "--note", "x", "--accept-json", acc["accept_json"],
                  "--lock-check-json", lock, ok=False)

    def test_failed_verify_returns_to_dispatch_in_same_worktree(self):
        self.lock_tests("A")
        wt = self.claim("A")
        self.implement(wt, "A")
        self.tool("task_state.py", "set", "--ticket", "A", "--status", "failed", "--note", "accept red after merge attempt")
        item = self.state()["tickets"]["A"]
        self.assertEqual(item["stage"], "tests_locked")
        d = next(x for x in self.plan()["dispatch"] if x["ticket"] == "A")
        self.assertEqual((d["worktree"], d["retry"]), (str(wt.resolve()), 1))

    # ── recheck scope ─────────────────────────────────────────────
    def test_recheck_scope_maps_changes_to_tickets_and_refuses_orphans(self):
        since = self.git("rev-parse", "HEAD")
        (self.root / "src/a.py").write_text("fix\n")
        self.git("add", "-A"); self.git("commit", "-qm", "fix a")
        cfg, root = c.config(self.ws)
        files, hit, _ = par.recheck_scope(self.state(), root, cfg["source_paths"], since)
        self.assertEqual(hit, ["A", "C"])
        (self.root / "src/shared.py").write_text("x\n")
        self.git("add", "-A"); self.git("commit", "-qm", "orphan")
        with self.assertRaises(c.ContractError):
            par.recheck_scope(self.state(), root, cfg["source_paths"], since)

    def test_first_round_cannot_be_recheck(self):
        def fn(s):
            for t in "ABCEF":
                s["tickets"][t].update(status="done", stage="merged")
        self.edit_state(fn)
        self.stamp()
        self.tool("task_state.py", "qa", "start", "--phase", "D1", "--environment", "fx",
                  "--artifact-manifest", str(self.manifest), "--mode", "recheck", ok=False)

    def test_parallel_next_disables_recheck_for_invalid_phase_kind_but_full_starts(self):
        plan = yaml.safe_load((self.ws / "phase-plan.yaml").read_text())
        plan["phases"][0]["kind"] = "typo"
        self.yaml("phase-plan.yaml", plan)
        self.tool("task_state.py", "sync", "--reason", "fixture sets an invalid phase kind")
        self.assertEqual(json.loads(self.tool("task_state.py", "next").stdout)["action"], "parallel")

        def mark_done(state):
            for tid in "ABCEF":
                state["tickets"][tid].update(status="done", stage="merged")

        self.edit_state(mark_done)
        self.stamp()
        action = json.loads(self.tool("task_state.py", "next").stdout)
        self.assertEqual(action["action"], "qa_gate")
        self.assertIs(action["recheck_allowed"], False)
        self.assertIn("kind", action["hint"])
        args = ("task_state.py", "qa", "start", "--phase", "D1", "--environment", "fx",
                "--artifact-manifest", str(self.manifest))
        denied = self.tool(*args, "--mode", "recheck", ok=False)
        self.assertIn("kind", denied.stderr)
        self.assertEqual(json.loads(self.tool(*args).stdout)["binding"]["mode"], "full")

    def test_parallel_fix_first_round_reuses_earlier_full_and_parallel_replay(self):
        plan_path = self.ws / "phase-plan.yaml"
        plan = yaml.safe_load(plan_path.read_text())
        plan["phases"][1]["kind"] = "fix"
        self.yaml("phase-plan.yaml", plan)
        ticket = self.ws / "tickets/G/prompt.md"
        ticket.write_text(ticket.read_text().replace("phase: D2\n", "phase: D2\nfixes: [1]\n"))
        self.tool("task_state.py", "sync", "--reason", "fixture adds a fix phase")
        self.tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S2", "--level", "L1",
                  "--root-cause", "earlier-observation", "--title", "earlier defect")

        def mark_done(state):
            for item in state["tickets"].values():
                item.update(status="done", stage="merged", updated_at=c.now())

        self.edit_state(mark_done)
        self.stamp()

        def start(pid, *args):
            proc = self.tool("task_state.py", "qa", "start", "--phase", pid, "--environment", "fx",
                             "--artifact-manifest", str(self.manifest), *args)
            return json.loads(proc.stdout)["binding"]

        earlier = start("D1")
        self.shard(earlier, c.LEVELS, "ALL")
        self.tool("task_state.py", "qa", "merge", "--phase", "D1")
        self.tool("task_state.py", "set", "--phase", "D1", "--status", "qa_passed")
        (self.root / "src/g.py").write_text("fix\n")
        self.git("add", "src/g.py")
        self.git("commit", "-qm", "fix g")
        self.stamp()
        action = json.loads(self.tool("task_state.py", "next").stdout)
        self.assertEqual((action["phase"], action["recheck_allowed"]), ("D2", True))
        started = start("D2", "--mode", "recheck")
        self.assertEqual(started["recheck_scope"]["since"], earlier["git_head"])
        self.assertEqual(started["required_checks"]["REPLAY"], {
            "REPLAY-001": "重放 qa/accept/ 与 qa/regression/ 下全部测试（所有阶段），逐条记录结果",
        })

    def test_parallel_next_mentions_related_replay_only_when_enabled(self):
        initial = json.loads(self.tool("task_state.py", "next").stdout)
        self.assertEqual(initial["action"], "parallel")
        self.assertNotIn("--replay-related", initial["hint"])
        path = self.ws / "workflow.json"
        c.write(path, {**c.read(path), "qa": {"replay_related": 2}})
        for stage in ("tools", "integration"):
            self.tool("workflow.py", "preflight", "--stage", stage)
        enabled = json.loads(self.tool("task_state.py", "next").stdout)
        self.assertEqual(enabled["hint"], initial["hint"] + " 票验收时带 --replay-related。")

    def shard(self, binding, levels, name, issues=None, retests=None):
        data = {"binding": binding, "auditor": "independent", "issues": issues or [], "retests": retests or [],
                "levels": {lv: {"execution": "completed", "evidence": [c.asset(self.log)],
                                "checks": [{"id": cid, "status": "pass", "assertions": 1} for cid in binding["required_checks"][lv]]}
                           for lv in levels}}
        c.write(self.ws / f"waves/qa/D1-r{binding['round']}-{name}.json", data)

    def test_rework_round_uses_recheck_and_requires_regression_test(self):
        def fn(s):
            for t in "ABCEF":
                s["tickets"][t].update(status="done", stage="merged")
        self.edit_state(fn)
        self.stamp()
        start = lambda *extra: json.loads(self.tool("task_state.py", "qa", "start", "--phase", "D1", "--environment", "fx",
                                                    "--artifact-manifest", str(self.manifest), *extra).stdout)
        out = start()
        b = out["binding"]
        self.assertEqual(b["mode"], "full")
        bug = {"root_cause": "a-wrong", "severity": "S1", "level": "L1", "title": "a wrong", "checks": ["L1-001"]}
        self.shard(b, c.LEVELS, "ALL", issues=[bug])
        data = c.read(self.ws / "waves/qa/D1-r1-ALL.json")
        data["levels"]["L1"]["checks"][0]["status"] = "fail"
        c.write(self.ws / "waves/qa/D1-r1-ALL.json", data)
        self.assertEqual(json.loads(self.tool("task_state.py", "qa", "merge", "--phase", "D1").stdout)["verdict"], "FAIL")
        self.tool("task_state.py", "set", "--phase", "D1", "--status", "qa_failed")
        # fix in code owned by A + a regression test
        (self.root / "src/a.py").write_text("value = 'done_A fixed'\n")
        (self.root / "qa/regression/a_wrong.py").write_text("print('regression')\n")
        self.git("add", "-A"); self.git("commit", "-qm", "fix a")
        issue_id = str(self.state()["open_issues"][0]["id"])
        self.tool("task_state.py", "issue", "repair", "--id", issue_id, "--note", "fixed a and local replay passed",
                  "--evidence", str(self.log), ok=False)
        self.tool("task_state.py", "issue", "repair", "--id", issue_id, "--note", "fixed a and local replay passed",
                  "--evidence", str(self.log), "--regression", "qa/regression/a_wrong.py")
        self.stamp()
        out = start("--mode", "recheck")
        b = out["binding"]
        self.assertEqual(set(b["required_checks"]), {"REPLAY", "IMPACT"})
        self.assertEqual(b["recheck_scope"]["tickets"], ["A", "C"])
        self.assertEqual(len(out["shards"]), 1)
        retest = {"root_cause": "a-wrong", "status": "pass", "evidence": [c.asset(self.log)]}
        self.shard(b, ("REPLAY", "IMPACT"), "RECHECK", retests=[retest])
        self.assertEqual(json.loads(self.tool("task_state.py", "qa", "merge", "--phase", "D1").stdout)["verdict"], "PASS")
        self.tool("task_state.py", "set", "--phase", "D1", "--status", "qa_passed")
        st = self.state()
        self.assertEqual(st["phases"][0]["status"], "qa_passed")
        self.assertEqual(st["open_issues"][0]["status"], "resolved")

    def test_config_rejects_tests_inside_source(self):
        cfg = c.read(self.ws / "workflow.json")
        cfg["tests"]["accept_root"] = "src/tests"
        with self.assertRaises(c.ContractError):
            par.validate_config(cfg)


if __name__ == "__main__":
    unittest.main()
