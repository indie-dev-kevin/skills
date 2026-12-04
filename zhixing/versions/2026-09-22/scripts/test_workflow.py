"""Behavioral integration tests. Temporary repositories only; no network or live DB."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import yaml
import workflow_contract as c

SCRIPTS = Path(__file__).resolve().parent
ENTRY = SCRIPTS.parents[2] / "scripts/task_state.py"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.ws = self.root / "doc"
        for p in ("src", "doc/verify", "doc/authority", "doc/tickets/T-001", "build"):
            (self.root / p).mkdir(parents=True)
        (self.root / "src/app.py").write_text("answer = 42\n")
        (self.root / "build/app.bin").write_text("build of answer=42\n")
        (self.ws / "verify/probe.py").write_text("import json\nprint(json.dumps({'code':200,'answer':42}))\n")
        cfg = {"schema_version": 2, "release": c.RELEASE, "project_root": "..",
               "source_paths": ["src"], "harness_paths": ["doc/verify"], "runtime": {"capacity": 1},
               "integration_after": [], "preflight": {stage: [
                   {"id": "positive", "run": f"{sys.executable} doc/verify/probe.py", "expect_exit": 0},
                   {"id": "negative", "run": "exit 2", "expect_exit": 2}] for stage in ("tools", "integration")}}
        c.write(self.ws / "workflow.json", cfg)
        self.yaml("requirements.yaml", {"requirements": [{"id": "REQ-001", "source": "request", "text": "Return answer", "domain": "SYS", "priority": "P0", "status": "pending"}]})
        self.yaml("authority/flows.yaml", {"kind": "flow", "records": [{"id": "FLOW:F-001", "title": "Answer", "status": "active", "body": "Return answer"}]})
        self.yaml("phase-plan.yaml", {"phases": [{"id": "D1", "order": 1, "goal": "Answer", "qa_scope": {lv: ["Check answer"] for lv in c.LEVELS}}], "final_rehearsal": {"scenarios": ["Read answer"]}})
        self.fm = {"ticket": "T-001", "track": "SYS", "phase": "D1", "req_refs": ["REQ-001"], "depends_on": [],
                   "touches": ["src/app.py"], "blueprint_refs": ["FLOW:F-001"], "accept": [{"name": "answer", "form": "API",
                   "run": f"{sys.executable} doc/verify/probe.py", "counterfeit": "Incorrect answer fails"}]}
        self.ticket()
        self.state_path = self.ws / "waves/state.json"
        self.manifest = self.ws / "waves/deployment.json"
        self.log = self.ws / "qa-result.log"
        self.log.write_text("actual fixture result\n")
        c.write(self.ws / "authority/_snapshot.json", {"hashes": {"FLOW:F-001": "test"}})
        self.run_tool("workflow.py", "preflight", "--stage", "tools")
        self.run_tool("workflow.py", "preflight", "--stage", "integration")
        self.run_tool("task_state.py", "init")
        self.stamp()

    def tearDown(self):
        self.temporary.cleanup()

    def yaml(self, path, value):
        p = self.ws / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False))

    def ticket(self, fm=None):
        fm = self.fm if fm is None else fm
        path = self.ws / "tickets" / fm["ticket"] / "prompt.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\n" + yaml.safe_dump(fm, sort_keys=False) + "---\nImplement answer.\n")

    def run_tool(self, name, *args, ok=True, entry=None):
        p = subprocess.run([sys.executable, str(entry or SCRIPTS / name), "--ws", str(self.ws), *args],
                           cwd=self.root, text=True, capture_output=True)
        if ok is True:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        elif ok is False:
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def state(self):
        return c.read(self.state_path)

    def stamp(self):
        self.run_tool("workflow.py", "stamp", "--environment", "fixture", "--artifact", str(self.root / "build/app.bin"),
                      "--probe", f"{sys.executable} doc/verify/probe.py", "--out", str(self.manifest))

    def accept(self, ticket="T-001", *options, ok=True):
        return self.run_tool("workflow.py", "accept", "--ticket", ticket, "--environment", "fixture",
                             "--artifact-manifest", str(self.manifest), *options, ok=ok)

    def set_done(self, ticket, path, ok=True):
        return self.run_tool("task_state.py", "set", "--ticket", ticket, "--status", "done",
                             "--note", "fixture verified", "--accept-json", str(path), ok=ok)

    def done(self, ticket="T-001"):
        path = json.loads(self.accept(ticket).stdout)["accept_json"]
        self.set_done(ticket, path)
        return path

    def qa_start(self, phase="D1", *options, ok=True):
        return self.run_tool("task_state.py", "qa", "start", "--phase", phase, "--environment",
                             "fixture", "--artifact-manifest", str(self.manifest), *options, ok=ok)

    def start(self, phase="D1"):
        return json.loads(self.qa_start(phase).stdout)["binding"]

    def audit(self, binding, issues=None, retests=None):
        levels = {
            lv: {"execution": "completed", "evidence": [c.asset(self.log)],
                 "checks": [{"id": cid, "status": "pass", "assertions": 1} for cid in ids]}
            for lv, ids in binding["required_checks"].items()
        }
        d = {"binding": binding, "auditor": "independent", "levels": levels,
             "issues": issues or [], "retests": retests or []}
        name = "RECHECK" if binding["mode"] == "recheck" else "ALL"
        path = self.ws / f"waves/qa/{binding['phase']}-r{binding['round']}-{name}.json"
        c.write(path, d)
        return path, d

    def finding(self, root):
        return {"root_cause": root, "severity": "S1", "level": "L2", "type": "arch", "ticket": "T-001", "title": root}

    def counterfeit_phase(self, minimum=2):
        plan = yaml.safe_load((self.ws / "phase-plan.yaml").read_text())
        plan["phases"][0]["counterfeit_min"] = minimum
        self.yaml("phase-plan.yaml", plan)
        self.ticket({**self.fm, "ticket": "T-002", "touches": ["src/other.py"]})
        self.sync_fixture()
        self.done()
        self.done("T-002")

    def counterfeit_run(self, ticket="T-001", result="red"):
        return {"ticket": ticket, "accept": "answer", "mutation": "Return the wrong answer",
                "test": self.fm["accept"][0]["run"], "result": result, "evidence": [c.asset(self.log)]}

    def test_counterfeit_merge_is_unchanged_without_opt_in(self):
        self.done()
        binding = self.start()
        shard, data = self.audit(binding)
        data["counterfeit_runs"] = [{"result": "green"}]
        c.write(shard, data)

        result = self.run_tool("task_state.py", "qa", "merge", "--phase", "D1")
        canonical = shard.with_name("D1-r1.json")
        expected = {"verdict": "PASS", "audit": str(canonical.resolve()),
                    "hint": "ERROR: 修复执行器后续跑本 run；PASS/FAIL: set --phase --status qa_passed/qa_failed"}
        self.assertEqual(result.stdout, json.dumps(expected, ensure_ascii=False, indent=2) + "\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(c.read(canonical), {"binding": binding, "auditor": "independent", "verdict": "PASS",
                         "levels": data["levels"], "issues": [], "retests": [], "merged_from": [c.asset(shard)]})

    def test_counterfeit_merge_requires_minimum_distinct_assertions(self):
        self.counterfeit_phase()
        shard, data = self.audit(self.start())
        run = self.counterfeit_run()
        for runs in ([run], [run, run]):
            with self.subTest(runs=len(runs)):
                c.write(shard, dict(data, counterfeit_runs=runs))
                result = self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
                self.assertIn("counterfeit_min", result.stderr)

    def test_counterfeit_merge_rejects_missing_or_changed_evidence(self):
        self.counterfeit_phase()
        shard, data = self.audit(self.start())
        for evidence, message in (([], "缺少实际证据文件"),
                                  ([{**c.asset(self.log), "sha256": "wrong"}], "证据已改变")):
            with self.subTest(message=message):
                runs = [dict(self.counterfeit_run(), evidence=evidence), self.counterfeit_run("T-002")]
                c.write(shard, dict(data, counterfeit_runs=runs))
                result = self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
                self.assertIn(message, result.stderr)

    def test_counterfeit_merge_requires_green_issue_link(self):
        self.counterfeit_phase()
        shard, data = self.audit(self.start())
        runs = [self.counterfeit_run(result="green"), self.counterfeit_run("T-002")]
        issue = dict(self.finding("arbitrary-root-cause"), type="test", checks=["counterfeit:T-002:answer"])
        c.write(shard, dict(data, counterfeit_runs=runs, issues=[issue]))
        result = self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
        self.assertIn("counterfeit:T-001:answer", result.stderr)

        issue["checks"] = ["counterfeit:T-001:answer"]
        c.write(shard, dict(data, counterfeit_runs=runs, issues=[issue]))
        self.finish("FAIL")
        self.assertEqual(self.state()["open_issues"][0]["type"], "test")

    def test_counterfeit_merge_combines_red_runs_from_multiple_shards(self):
        self.counterfeit_phase()
        shard, data = self.audit(self.start())
        runs = [self.counterfeit_run(), self.counterfeit_run("T-002")]
        for suffix, levels, run in (("L01", ("L0", "L1"), runs[0]), ("L23", ("L2", "L3"), runs[1])):
            c.write(shard.with_name(f"D1-r1-{suffix}.json"),
                    dict(data, levels={lv: data["levels"][lv] for lv in levels}, counterfeit_runs=[run]))
        shard.unlink()
        self.finish()
        self.assertEqual(c.read(shard.with_name("D1-r1.json"))["counterfeit_runs"], runs)

    def test_counterfeit_merge_rejects_boolean_minimum(self):
        self.counterfeit_phase(True)
        self.audit(self.start())
        result = self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
        self.assertIn("counterfeit_min 必须是正整数", result.stderr)

    def finish(self, verdict="PASS", phase="D1"):
        p = self.run_tool("task_state.py", "qa", "merge", "--phase", phase)
        self.assertEqual(json.loads(p.stdout)["verdict"], verdict)
        if verdict in ("PASS", "FAIL"):
            self.run_tool("task_state.py", "set", "--phase", phase, "--status", "qa_passed" if verdict == "PASS" else "qa_failed")

    def repair(self, identifier):
        (self.root / "src/app.py").write_text((self.root / "src/app.py").read_text() + f"# repaired {identifier}\n")
        self.run_tool("task_state.py", "issue", "repair", "--id", str(identifier), "--note", "fixed root and local check passed", "--evidence", str(self.log))
        self.stamp()

    def configure_qa(self, qa, tests=None):
        cfg = c.read(self.ws / "workflow.json")
        cfg["qa"] = qa
        if tests is not None:
            cfg["tests"] = tests
        c.write(self.ws / "workflow.json", cfg)
        for stage in ("tools", "integration"):
            self.run_tool("workflow.py", "preflight", "--stage", stage)

    def git(self, *args):
        p = subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.org", *args],
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout.strip()

    def commit_source(self):
        self.git("add", "src")
        self.git("commit", "-qm", "Fixture source")

    def add_phases(self, *specs):
        plan = yaml.safe_load((self.ws / "phase-plan.yaml").read_text())
        for spec in specs:
            new_phase = {**copy.deepcopy(plan["phases"][0]), "order": len(plan["phases"]) + 1, **spec}
            plan["phases"].append(new_phase)
        self.yaml("phase-plan.yaml", plan)

    def sync_fixture(self):
        self.run_tool("task_state.py", "sync", "--reason", "fixture phase and ticket changes")

    def mark_tickets(self, **tickets):
        state = self.state()
        for tid, fields in tickets.items():
            state["tickets"][tid].update(fields)
        c.write(self.state_path, state)

    def widen(self, *globs, ok=None):
        """Return the command outcome unless the caller specifies an expected result."""
        return self.run_tool("task_state.py", "widen", "--ticket", "T-001",
                             "--reason", "实际改动包含同模块辅助文件",
                             *(value for glob in globs for value in ("--add", glob)), ok=ok)

    def test_widen_preserves_ticket_bytes_and_state_in_both_modes(self):
        path = self.ws / "tickets/T-001/prompt.md"
        original = path.read_bytes().replace(b"src/app.py", b"src/core/app.py")
        for parallel_on in (False, True):
            with self.subTest(parallel_on=parallel_on):
                original_touches = b"touches:\n- src/core/app.py\n"
                if parallel_on:
                    cfg = c.read(self.ws / "workflow.json")
                    cfg["parallel"] = {"max_impl": 2}
                    c.write(self.ws / "workflow.json", cfg)
                    for stage in ("tools", "integration"):
                        self.run_tool("workflow.py", "preflight", "--stage", stage)
                    before = original.replace(original_touches, b"touches: [src/core/app.py,] # scope\n")
                    before = before.replace(b"\n", b"\r\n")
                    original_item = b"touches: [src/core/app.py,"
                    expected_item = b'touches: [src/core/app.py, "src/core/extra.py", "src/core/sub/**"'
                else:
                    before = original.replace(original_touches, b"touches:\n- src/core/app.py # scope\n")
                    original_item = b"- src/core/app.py # scope\n"
                    expected_item = b'- src/core/app.py # scope\n- "src/core/extra.py"\n- "src/core/sub/**"\n'
                path.write_bytes(before)
                self.mark_tickets(**{"T-001": {"status": "pending"}})
                self.sync_fixture()
                if parallel_on:
                    self.mark_tickets(**{"T-001": {"status": "blocked", "stage": "impl_ready"}})
                ticket_before = self.state()["tickets"]
                self.widen("src/core/extra.py", "src/core/sub/**", "src/core/extra.py", ok=True)
                self.assertEqual(path.read_bytes(), before.replace(original_item, expected_item))
                self.assertEqual(self.state()["tickets"], ticket_before)
                self.assertEqual(self.state()["spec_hash"], c.hashes(self.ws)["spec_hash"])
                self.assertEqual(self.state()["scope_changes"][-1]["kind"], "touches_widened")
                events = [json.loads(line) for line in (self.ws / "waves/events.jsonl").read_text().splitlines()]
                self.assertEqual(events[-1]["kind"], "touches_widened")
                if not parallel_on:
                    self.assertEqual(json.loads(self.run_tool("task_state.py", "next").stdout)["action"], "impl")

    def test_widen_rejects_cross_module_conflicts_and_unsynced_changes(self):
        self.ticket(dict(self.fm, touches=["src/core/app.py"]))
        self.ticket(dict(self.fm, ticket="T-002", touches=["src/core/other.py"]))
        self.sync_fixture()
        path = self.ws / "tickets/T-001/prompt.md"
        for glob, expected in [
            ("other/x.py", "同模块"),
            ("src/core/../other/x.py", "同模块"),
            ("src/core/other.py", "T-002"),
            ("src/core/oth*.py", "T-002"),
        ]:
            with self.subTest(glob=glob):
                before = path.read_bytes(), self.state_path.read_bytes()
                failed = self.widen("src/core/valid.py", glob, ok=False)
                self.assertIn(expected, failed.stderr)
                self.assertIn("sync", failed.stderr)
                self.assertEqual((path.read_bytes(), self.state_path.read_bytes()), before)
        path.write_bytes(path.read_bytes() + b"unsynced\n")
        self.assertIn("未同步", self.widen("src/core/valid.py", ok=False).stderr)

    def test_widen_rejects_ui_contract_and_rolls_back_failed_workflow_check(self):
        self.ticket(dict(self.fm, touches=["src/core/app.py"]))
        self.sync_fixture()
        path = self.ws / "tickets/T-001/prompt.md"
        events = self.ws / "waves/events.jsonl"
        before = tuple(p.read_bytes() for p in (path, self.state_path, events))
        denied = self.widen("src/core/views/**", ok=False)
        self.assertIn("ui.required", denied.stderr)
        self.assertIn("缺 E2E accept", denied.stderr)
        self.assertIn("sync", denied.stderr)
        self.assertEqual(tuple(p.read_bytes() for p in (path, self.state_path, events)), before)
        self.run_tool("workflow.py", "check")
        self.accept()

        # This is hash-synchronized but fails coverage lint, which the ticket contract does not check.
        req_path = self.ws / "requirements.yaml"
        requirements = yaml.safe_load(req_path.read_text())
        requirements["requirements"][0]["id"] = "REQ-002"
        self.yaml("requirements.yaml", requirements)
        state = self.state()
        c.write(self.state_path, {**state, "spec_hash": c.hashes(self.ws)["spec_hash"]})
        before = tuple(p.read_bytes() for p in (path, self.state_path, events))
        denied = self.widen("src/core/helper.py", ok=False)
        self.assertIn("workflow.py check", denied.stderr)
        self.assertIn("sync", denied.stderr)
        self.assertEqual(tuple(p.read_bytes() for p in (path, self.state_path, events)), before)

    def test_done_ticket_cannot_widen_to_absorb_recheck_orphan(self):
        self.configure_qa({"recheck": True})
        self.ticket(dict(self.fm, touches=["src/app.py", "src/core/app.py"]))
        self.sync_fixture()
        self.git("init", "-q")
        self.commit_source()
        self.done()
        self.audit(self.start(), [self.finding("needs repair")])
        self.finish("FAIL")
        orphan = self.root / "src/core/helper.py"
        orphan.parent.mkdir()
        orphan.write_text("value = 1\n")
        self.repair(1)
        path = self.ws / "tickets/T-001/prompt.md"
        for status in ("done", "escalated"):
            with self.subTest(status=status):
                self.mark_tickets(**{"T-001": {"status": status}})
                before = path.read_bytes(), self.state_path.read_bytes()
                denied = self.widen("src/core/helper.py", ok=False)
                self.assertIn(status, denied.stderr)
                self.assertIn("sync", denied.stderr)
                self.assertEqual((path.read_bytes(), self.state_path.read_bytes()), before)
        denied = self.qa_start("D1", "--mode", "recheck", ok=False)
        self.assertIn("src/core/helper.py", denied.stderr)
        self.assertIn("必须跑 full", denied.stderr)

    def test_widen_rejects_one_directory_module(self):
        denied = self.widen("src/other.py", ok=False)
        self.assertIn("同模块", denied.stderr)

    def test_widen_rejects_active_qa(self):
        self.done()
        self.qa_start()
        self.assertIn("QA 正在运行", self.widen("src/extra.py", ok=False).stderr)

    def test_qa_pass_auto_resolves_only_fixed_low_issues_absent_from_report(self):
        self.ticket(dict(self.fm, fixes=[1, 2, 3, 5]))
        self.sync_fixture()
        rows = [dict(self.finding(root), id=index, status="open", phase="D1", severity=severity, created_at=c.now())
                for index, (root, severity) in enumerate(
                    [("fixed", "S2"), ("recurs", "S2"), ("fixed-s3", "S3"), ("unlinked", "S3")], 1)]
        c.write(self.state_path, dict(self.state(), open_issues=rows))
        self.done()
        self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S2", "--level", "L1",
                      "--root-cause", "after-done", "--title", "created after the ticket was done")
        self.done()  # A repeated done must not authorize a link made after the original transition.
        self.audit(self.start(), issues=[dict(self.finding("recurs"), severity="S3")])
        self.finish()
        state = self.state()
        issues = state["open_issues"]
        self.assertEqual([row["status"] for row in issues], ["resolved", "open", "resolved", "open", "open"])
        self.assertEqual(issues[0]["resolution"],
                         {"by_ticket": "T-001", "phase": "D1", "audit": state["phases"][0]["last_audit"]})

    def test_s2_triage_registers_new_findings_and_allows_three_dispositions(self):
        self.configure_qa({"s2_triage": True})
        self.add_phases({"id": "D2"})
        self.ticket(dict(self.fm, ticket="T-002", phase="D2", touches=["src/other.py"], fixes=[1]))
        self.ticket(dict(self.fm, fixes=[4]))
        self.sync_fixture()
        for root in ("linked-pending", "accepted", "deferred", "linked-done"):
            self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S2", "--level", "L2",
                          "--root-cause", root, "--title", root)
        self.done()
        findings = [dict(self.finding(root), severity="S2")
                    for root in ("linked-pending", "accepted", "deferred", "linked-done")]
        self.audit(self.start(), issues=findings)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1")
        update = ("task_state.py", "set", "--phase", "D1", "--status", "qa_passed")
        self.assertIn("[2, 3]", self.run_tool(*update, ok=False).stderr)
        self.assertEqual(len(self.state()["open_issues"]), 4)
        self.run_tool("task_state.py", "issue", "accept-risk", "--id", "2", "--by", "Fixture",
                      "--note", "human accepts the known impact")
        self.run_tool("task_state.py", "issue", "defer", "--id", "3", "--note", "too short", ok=False)
        self.run_tool("task_state.py", "issue", "defer", "--id", "3", "--note", "defer until next release")
        self.assertIn("⏸ #3", self.run_tool("task_state.py", "issue", "list").stdout)
        self.assertNotIn("deferred", self.run_tool("task_state.py", "issue", "list", "--undecided").stdout)
        self.run_tool(*update)
        self.assertEqual([row["status"] for row in self.state()["open_issues"]],
                         ["open", "accepted", "deferred", "open"])

    def test_s2_triage_rejects_issue_number_allocated_after_ticket_done(self):
        self.configure_qa({"s2_triage": True})
        self.ticket(dict(self.fm, fixes=[2]))
        self.sync_fixture()
        self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S3", "--level", "L1",
                      "--root-cause", "existing", "--title", "existing")
        self.done()
        self.audit(self.start(), [dict(self.finding("new-s2"), severity="S2")])
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1")
        denied = self.run_tool("task_state.py", "set", "--phase", "D1", "--status", "qa_passed", ok=False)
        self.assertIn("未分类 S2 [2]", denied.stderr)
        self.assertEqual(self.state()["open_issues"][1]["status"], "open")

    def test_triage_blocked_pass_can_be_restarted_to_link_a_fix_ticket(self):
        self.configure_qa({"s2_triage": True})
        self.done()
        binding = self.start()
        self.audit(binding, issues=[dict(self.finding("needs ticket"), severity="S2")])
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1")
        abort = ("task_state.py", "qa", "abort", "--phase", "D1", "--reason", "plan the newly found fix")
        self.run_tool(*abort, ok=False)
        self.run_tool("task_state.py", "set", "--phase", "D1", "--status", "qa_passed", ok=False)
        self.run_tool(*abort)
        self.add_phases({"id": "D2"})
        self.ticket(dict(self.fm, ticket="T-002", phase="D2", touches=["src/other.py"], fixes=[1]))
        impact_path = self.ws / "waves/impact.json"
        c.write(impact_path, {"from_spec_hash": self.state()["spec_hash"], "to_spec_hash": c.hashes(self.ws)["spec_hash"],
                              "tickets": ["T-002"]})
        self.run_tool("task_state.py", "sync", "--reason", "plan the newly found fix",
                      "--impact-json", str(impact_path))
        retry = self.start()
        self.assertEqual(retry["round"], binding["round"] + 1)
        self.audit(retry, issues=[dict(self.finding("needs ticket"), severity="S2")])
        self.finish()
        self.assertEqual(self.state()["open_issues"][0]["status"], "open")

    def test_opted_in_all_done_lists_only_untriaged_s2_across_phases(self):
        self.configure_qa({"s2_triage": True})
        self.ticket(dict(self.fm, fixes=[1, 7]))
        self.sync_fixture()
        self.done()
        self.audit(self.start())
        self.finish()
        result = self.run_tool("task_state.py", "next", ok=False)
        self.assertEqual(result.returncode, 2)
        clean = json.loads(result.stdout)
        self.assertEqual(clean["untriaged_s2"], [])
        done_at = self.state()["tickets"]["T-001"]["updated_at"]
        rows = [{"id": i, "phase": phase, "severity": sev, "status": status, "title": str(i),
                 "created_at": "2026-01-01T00:00:00+00:00" if i != 7 else done_at}
                for i, phase, sev, status in [(1, "D1", "S2", "open"), (2, "D1", "S2", "open"),
                      (3, "D0", "S2", "open"), (4, "D1", "S2", "accepted"),
                      (5, "D1", "S2", "deferred"), (6, "D1", "S3", "open"), (7, "D1", "S2", "open")]]
        c.write(self.state_path, dict(self.state(), open_issues=rows))
        data = json.loads(self.run_tool("task_state.py", "next", ok=False).stdout)
        self.assertEqual(data["untriaged_s2"], [2, 3, 7])
        self.assertNotEqual(data["hint"], clean["hint"])

    def test_serial_qa_without_fixes_or_triage_keeps_legacy_ledger_and_output(self):
        rows = [dict(self.finding("old"), id=1, status="open", severity="S2", phase="D1",
                     repair={"note": "already marked as fixed"})]
        c.write(self.state_path, dict(self.state(), open_issues=rows))
        before = self.run_tool("task_state.py", "issue", "list").stdout
        self.done()
        self.audit(self.start())
        self.finish()
        self.assertEqual(self.state()["open_issues"], rows)
        self.assertEqual(self.run_tool("task_state.py", "issue", "list").stdout, before)
        result = self.run_tool("task_state.py", "next", ok=False)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("untriaged_s2", json.loads(result.stdout))

    def test_serial_recheck_is_opt_in(self):
        self.done()
        binding = self.start()
        self.assertNotIn("dirty_sources", binding)
        self.audit(binding, [self.finding("legacy-bug")])
        self.finish("FAIL")
        self.repair(1)
        data = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertEqual(data["action"], "qa_rework")
        self.assertNotIn("recheck_allowed", data)
        denied = self.qa_start("D1", "--mode", "recheck", ok=False)
        self.assertEqual(denied.returncode, 1)
        self.assertEqual(denied.stderr, "[error] recheck 只用于并行模式（需要锁定的验收测试和回归测试可以重放）\n")

    def test_serial_recheck_includes_full_round_dirty_sources_after_revert(self):
        self.configure_qa({"recheck": True})
        self.git("init", "-q")
        tracked = self.root / "src/space name.py"
        tracked.write_text("original\n")
        self.commit_source()
        tracked.write_text("staged change\n")
        self.git("add", "src/space name.py")
        untracked = self.root / "src/untracked\n源码.py"
        untracked.write_text("new source\n")
        self.stamp()
        self.done()
        binding = self.start()
        self.audit(binding, [self.finding("needs repair")])
        self.finish("FAIL")
        self.git("restore", "--staged", "--worktree", "src/space name.py")
        untracked.unlink()
        self.repair(1)
        denied = self.qa_start("D1", "--mode", "recheck", ok=False)
        self.assertIn("必须跑 full", denied.stderr)
        self.assertIn("src/space name.py", denied.stderr)
        self.assertIn(repr("src/untracked\n源码.py"), denied.stderr)
        self.assertEqual(binding["dirty_sources"], ["src/space name.py", "src/untracked\n源码.py"])
        self.assertEqual(self.state()["phases"][0]["full_dirty_sources"], binding["dirty_sources"])

    def test_serial_recheck_replays_l0_and_tickets_and_closes_issue(self):
        self.configure_qa({"recheck": True}, tests={"regression_root": "qa/regression"})
        self.git("init", "-q")
        self.commit_source()
        initial_head = self.git("rev-parse", "HEAD")
        self.add_phases({"id": "D2"})
        self.ticket({**self.fm, "ticket": "T-002", "phase": "D2", "accept": [
            {**self.fm["accept"][0], "name": "downstream", "run": "test -f src/app.py"},
            {**self.fm["accept"][0], "name": "shared command"},
        ]})
        self.sync_fixture()
        self.done()
        gate = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertIs(gate["recheck_allowed"], False)
        self.audit(self.start(), [self.finding("bad-answer")])
        self.finish("FAIL")
        self.repair(1)
        self.commit_source()
        action = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertEqual(action["action"], "qa_rework")
        self.assertIs(action["recheck_allowed"], True)
        started = json.loads(self.qa_start("D1", "--mode", "recheck").stdout)
        self.assertEqual(len(started["shards"]), 1)
        binding = started["binding"]
        self.assertEqual(binding["recheck_scope"], {"since": initial_head, "changed_files": ["src/app.py"],
                                                     "tickets": ["T-001", "T-002"]})
        replay = list(binding["required_checks"]["REPLAY"].values())
        self.assertEqual(replay[0], "Check answer")
        self.assertEqual(len(replay), 4)
        self.assertTrue(any("T-001" in row and "answer" in row and self.fm["accept"][0]["run"] in row for row in replay))
        self.assertTrue(any("T-002" in row and "downstream" in row and "test -f src/app.py" in row for row in replay))
        self.assertTrue(any("重放回归测试目录" in row and "qa/regression" in row for row in replay))
        impact = list(binding["required_checks"]["IMPACT"].values())
        self.assertEqual(len(impact), 3)
        self.assertTrue(all("亲自复查" in row for row in impact))
        self.audit(binding)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
        self.audit(binding, retests=[{"root_cause": "bad-answer", "status": "pass", "evidence": [c.asset(self.log)]}])
        self.finish()
        self.assertEqual(self.state()["open_issues"][0]["status"], "resolved")

    def fix_phase_fixture(self, fixes=(1,), prior_full=True, kind="fix", **fix_phase_fields):
        self.configure_qa({"recheck": True})
        self.git("init", "-q")
        self.commit_source()
        self.add_phases({"id": "D2"}, {"id": "D3", "kind": kind, **fix_phase_fields})
        self.ticket({**self.fm, "ticket": "T-002", "phase": "D2"})
        self.ticket({**self.fm, "ticket": "T-003", "phase": "D3", "fixes": [1]})
        last = {**self.fm, "ticket": "T-004", "phase": "D3"}
        if fixes is not None:
            last["fixes"] = list(fixes)
        self.ticket(last)
        self.sync_fixture()
        self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S2", "--level", "L1",
                      "--root-cause", "earlier-issue", "--title", "earlier defect")
        self.done()
        self.done("T-002")
        if prior_full:
            self.audit(self.start())
            self.finish()
            (self.root / "src/app.py").write_text("answer = 41\n")
            self.commit_source()
            self.stamp()
            self.audit(self.start("D2"))
            self.finish(phase="D2")
        else:
            state = self.state()
            for phase in state["phases"][:2]:
                phase["status"] = "qa_passed"
            c.write(self.state_path, state)
        self.done("T-003")
        self.done("T-004")
        return self.git("rev-parse", "HEAD")

    def test_fix_phase_first_recheck_uses_nearest_completed_full(self):
        since = self.fix_phase_fixture()
        (self.root / "src/app.py").write_text("answer = 42\n")
        self.commit_source()
        self.stamp()
        action = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertEqual((action["action"], action["phase"], action["recheck_allowed"]), ("qa_gate", "D3", True))
        started = json.loads(self.qa_start("D3", "--mode", "recheck").stdout)["binding"]
        self.assertEqual(started["round"], 1)
        self.assertEqual(started["recheck_scope"]["since"], since)

    def test_counterfeit_merge_is_not_required_in_recheck(self):
        self.fix_phase_fixture(counterfeit_min=2)
        binding = json.loads(self.qa_start("D3", "--mode", "recheck").stdout)["binding"]
        self.audit(binding)
        self.finish(phase="D3")

    def test_fix_phase_first_recheck_requires_every_ticket_to_reference_an_issue(self):
        self.fix_phase_fixture(fixes=None)
        action = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertIs(action["recheck_allowed"], False)
        result = self.qa_start("D3", "--mode", "recheck", ok=False)
        self.assertIn("T-004", result.stderr)
        self.assertIn("fixes", result.stderr)

    def test_fix_phase_first_recheck_requires_an_earlier_full(self):
        self.fix_phase_fixture(prior_full=False)
        action = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertIs(action["recheck_allowed"], False)
        result = self.qa_start("D3", "--mode", "recheck", ok=False)
        self.assertIn("更早", result.stderr)
        self.assertIn("full_git_head", result.stderr)

    def test_fix_phase_first_recheck_refuses_unowned_source_changes(self):
        self.fix_phase_fixture()
        (self.root / "src/unowned.py").write_text("value = 1\n")
        self.stamp()
        result = self.qa_start("D3", "--mode", "recheck", ok=False)
        self.assertIn("src/unowned.py", result.stderr)
        self.assertIn("必须跑 full", result.stderr)
        self.commit_source()
        result = self.qa_start("D3", "--mode", "recheck", ok=False)
        self.assertIn("src/unowned.py", result.stderr)

    def test_fix_phase_recheck_rejects_late_fixes_and_old_serial_baseline(self):
        self.fix_phase_fixture(fixes=(2,))
        self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S2", "--level", "L1",
                      "--root-cause", "late-fix", "--title", "recorded after the fix tickets finished")
        denied = self.qa_start("D3", "--mode", "recheck", ok=False)
        self.assertIn("完工前", denied.stderr)
        self.assertIn("[2]", denied.stderr)
        self.done("T-004")  # Repeating done must preserve the original transition time.
        self.assertIn("[2]", self.qa_start("D3", "--mode", "recheck", ok=False).stderr)

        state = self.state()
        state["open_issues"][1]["created_at"] = state["open_issues"][0]["created_at"]
        state["phases"][1].pop("full_dirty_sources")
        c.write(self.state_path, state)
        self.assertIn("dirty_sources", self.qa_start("D3", "--mode", "recheck", ok=False).stderr)
        action = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertIs(action["recheck_allowed"], False)

    def test_fix_phase_rejects_unknown_kind_and_unlisted_issue(self):
        self.fix_phase_fixture(fixes=(99,), kind="feature")
        result = self.qa_start("D3", "--mode", "recheck", ok=False)
        self.assertIn("kind", result.stderr)
        path = self.ws / "phase-plan.yaml"
        path.write_text(path.read_text().replace("kind: feature", "kind: fix"))
        result = self.qa_start("D3", "--mode", "recheck", ok=False)
        self.assertIn("99", result.stderr)
        self.assertIn("open_issues", result.stderr)

    def test_optional_qa_and_fixes_contract(self):
        for fixes in (None, "1", [True], [0], [-1], ["3"], [1.0]):
            with self.subTest(fixes=fixes):
                self.assertTrue(any("fixes" in msg for msg in c.ticket_errors({**self.fm, "fixes": fixes})))
        for fm in (self.fm, {**self.fm, "fixes": []}, {**self.fm, "fixes": [1]}):
            self.assertEqual(c.ticket_errors(fm), [])
        path = self.ws / "workflow.json"
        cfg = c.read(path)
        for qa in (None, [], {"recheck": 1}, {"replay_related": -1}, {"replay_related": True},
                   {"replay_related": 1.5}):
            with self.subTest(qa=qa):
                c.write(path, {**cfg, "qa": qa})
                with self.assertRaisesRegex(c.ContractError, "qa"):
                    c.config(self.ws)
        c.write(path, {**cfg, "qa": {"recheck": False, "replay_related": 0}})
        c.config(self.ws)

    def related_fixture(self):
        self.add_phases({"id": "D2"})
        requirements = yaml.safe_load((self.ws / "requirements.yaml").read_text())
        requirements["requirements"].append({**requirements["requirements"][0], "id": "REQ-002"})
        self.yaml("requirements.yaml", requirements)
        fixture = [
            ("T-002", "D1", "src/app.py", "printf shared"),
            ("T-003", "D1", "src/**", "printf shared"),
            ("T-004", "D2", "src/app.py", "test -f old-contract.flag"),
            ("T-005", "D1", "src/disjoint.py", "exit 2"),
            ("T-006", "D1", "src/app.py", "exit 3"),
        ]
        for tid, phase, touch, run in fixture:
            self.ticket({**self.fm, "ticket": tid, "phase": phase, "touches": [touch],
                         "req_refs": ["REQ-002"] if tid >= "T-004" else ["REQ-001"],
                         "accept": [{**self.fm["accept"][0], "name": tid, "run": run}]})
        self.sync_fixture()
        self.mark_tickets(**{
            tid: {"status": "done", "updated_at": f"2026-12-02T00:00:0{rank}+00:00"}
            for rank, tid in enumerate(("T-002", "T-003", "T-004", "T-005", "T-001"))
        })

    def test_related_replay_selection_dedup_and_failure(self):
        self.related_fixture()
        proc = self.accept("T-001", "--replay-related", "2")
        replay = c.read(json.loads(proc.stdout)["accept_json"])["related_replay"]
        self.assertEqual(replay["selected"], ["T-003", "T-002"])
        self.assertEqual(replay["skipped_over_cap"], ["T-004"])
        self.assertEqual(len(replay["checks"]), 1)
        log = Path(replay["checks"][0]["evidence"][0]["path"])
        events = [json.loads(line) for line in (self.ws / "waves/events.jsonl").read_text().splitlines()]
        self.assertTrue(any(row.get("label") == "accept:T-001:related:T-003:0" and row.get("run_id") == log.parent.name
                            for row in events))
        proc = self.accept("T-001", "--replay-related", ok=False)
        self.assertEqual(proc.returncode, 1)
        report = c.read(json.loads(proc.stdout)["accept_json"])
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["related_replay"]["selected"], ["T-003", "T-002", "T-004"])
        self.assertEqual([row["status"] for row in report["related_replay"]["checks"]], ["pass", "fail"])
        self.assertIn("--expect-red", self.accept("T-001", "--replay-related", "--expect-red", ok=False).stderr)
        self.assertIn("非负整数", self.accept("T-001", "--replay-related", "-1", ok=False).stderr)

    def test_related_e2e_requires_fresh_matching_result_and_archives_evidence(self):
        self.configure_qa({"replay_related": 2})
        adapter = self.root / "related_adapter.py"
        result = self.ws / "waves/related-result.json"
        run = f"{sys.executable} {adapter.name}"
        e2e = {**self.fm["accept"][0], "run": run, "form": "E2E", "entry": "home",
               "action": "save", "outcome": "saved", "result": "doc/waves/related-result.json"}
        for tid, accept in (("T-002", e2e), ("T-003", {**self.fm["accept"][0], "run": run})):
            self.ticket({**self.fm, "ticket": tid, "accept": [accept]})
        self.sync_fixture()
        # The higher-ranked API check shares the command with the E2E check.
        self.mark_tickets(**{"T-003": {"status": "done", "updated_at": "2026-01-02T00:00:00+00:00"},
                             "T-002": {"status": "done", "updated_at": "2026-01-01T00:00:00+00:00"}})
        payload = {"status": "pass", "assertions": 2, "entry": "home", "action": "save", "outcome": "saved",
                   "evidence": [c.asset(self.log)]}
        for override, expected in [({"status": "fail"}, "实际成功断言"), ({"assertions": 0}, "实际成功断言"),
                                   ({"entry": "other"}, "入口/操作/业务结果"),
                                   ({"action": "other"}, "入口/操作/业务结果"),
                                   ({"outcome": "other"}, "入口/操作/业务结果"), (None, "不能读取 JSON")]:
            with self.subTest(override=override):
                result.unlink(missing_ok=True)
                adapter.write_text("pass\n" if override is None else
                                   f"from pathlib import Path\nPath({str(result)!r}).write_text({json.dumps({**payload, **override})!r})\n")
                denied = self.accept("T-001", "--replay-related", ok=False)
                self.assertIn(expected, denied.stderr)

        adapter.write_text(f"from pathlib import Path\nPath({str(result)!r}).write_text({json.dumps(payload)!r})\n")
        c.write(result, payload)
        denied = self.accept("T-001", "--replay-related", ok=False)
        self.assertIn("本次新文件", denied.stderr)
        result.unlink()
        accepted = json.loads(self.accept("T-001", "--replay-related").stdout)
        replay = c.read(accepted["accept_json"])["related_replay"]
        self.assertEqual(replay["selected"], ["T-003", "T-002"])
        self.assertEqual(len(replay["checks"]), 1)
        log, archived_result, archived_evidence = replay["checks"][0]["evidence"]
        result.unlink()
        report = c.read(accepted["accept_json"])
        old_report = copy.deepcopy(report)
        old_report["related_replay"]["checks"][0]["evidence"] = [log]
        c.write(accepted["accept_json"], old_report)
        self.assertIn("E2E", self.set_done("T-001", accepted["accept_json"], ok=False).stderr)
        c.write(accepted["accept_json"], report)
        self.set_done("T-001", accepted["accept_json"])
        c.validate_assets([log, archived_result, archived_evidence])
        self.assertEqual(c.read(archived_result["path"]), payload)
        self.assertEqual(archived_evidence["sha256"], c.asset(self.log)["sha256"])

    def test_done_requires_current_complete_related_report_only_when_configured(self):
        self.related_fixture()
        self.mark_tickets(**{"T-001": {"status": "pending"}})
        old_path = self.done()
        self.assertNotIn("related_replay", c.read(old_path))
        self.mark_tickets(**{"T-001": {"status": "pending"}})
        self.configure_qa({"replay_related": 2})
        action = json.loads(self.run_tool("task_state.py", "next").stdout)
        self.assertTrue(action["hint"].endswith("--replay-related。"))
        path = json.loads(self.accept().stdout)["accept_json"]
        self.assertIn("related_replay", self.set_done("T-001", path, ok=False).stderr)
        path = json.loads(self.accept("T-001", "--replay-related").stdout)["accept_json"]
        report = c.read(path)
        self.assertEqual(report["related_replay"]["selected"], ["T-003", "T-002"])
        self.mark_tickets(**{"T-002": {"updated_at": "2026-12-02T00:00:09+00:00"}})
        self.assertIn("selected", self.set_done("T-001", path, ok=False).stderr)
        path = json.loads(self.accept("T-001", "--replay-related").stdout)["accept_json"]
        report = c.read(path)
        bad = copy.deepcopy(report)
        bad["related_replay"]["checks"].clear()
        c.write(path, bad)
        self.assertIn("未全部执行", self.set_done("T-001", path, ok=False).stderr)
        bad = copy.deepcopy(report)
        bad["related_replay"]["checks"][0].update(status="fail", exit_code=1)
        c.write(path, bad)
        self.assertIn("不全绿", self.set_done("T-001", path, ok=False).stderr)
        c.write(path, report)
        self.set_done("T-001", path)

    def test_full_path_accept_and_qa(self):
        self.done(); binding = self.start(); self.audit(binding); self.finish()
        self.assertEqual(self.state()["phases"][0]["status"], "qa_passed")
        self.assertEqual(self.state()["phases"][0]["qa_rounds"], 1)

    def test_check_accepts_decision_and_api_anchors(self):
        self.yaml("decisions.yaml", {"decisions": [{
            "id": "D-0001", "topic": "Answer", "status": "decided", "decision": "Return 42",
        }]})
        self.yaml("authority/apis.yaml", {"kind": "api", "records": [{
            "id": "API:answer.get", "title": "Read the answer", "status": "active",
            "method": "GET", "path": "/answer", "response": {"answer": "integer"},
        }]})
        self.fm["blueprint_refs"] = ["D-0001", "API:answer.get"]
        self.ticket()

        p = self.run_tool("workflow.py", "check")

        self.assertIn("四项静态检查通过", p.stdout)

    def test_check_rejects_dangling_api_anchor(self):
        self.fm["blueprint_refs"].append("API:not-exist")
        self.ticket()

        p = self.run_tool("workflow.py", "check", ok=False)

        self.assertIn("blueprint_refs API:not-exist", p.stdout)
        self.assertIn("悬空", p.stdout)

    def test_done_requires_current_complete_accept(self):
        self.run_tool("task_state.py", "set", "--ticket", "T-001", "--status", "done", "--note", "no evidence", ok=False)
        path = self.done()
        (self.root / "src/app.py").write_text("answer = 0\n")
        self.run_tool("task_state.py", "set", "--ticket", "T-001", "--status", "done", "--note", "stale", "--accept-json", path, ok=False)

    def test_tool_error_never_passes_or_counts_product_round(self):
        self.done(); binding = self.start(); path, data = self.audit(binding)
        data["levels"]["L2"]["execution"] = "error"
        data["levels"]["L2"]["checks"][0].update(status="error", assertions=0)
        data["issues"] = [{**self.finding("browser"), "type": "harness"}]
        c.write(path, data); self.finish("ERROR")
        self.run_tool("task_state.py", "set", "--phase", "D1", "--status", "qa_passed", ok=False)
        self.run_tool("task_state.py", "set", "--phase", "D1", "--status", "qa_failed", ok=False)
        self.assertEqual(self.state()["phases"][0]["qa_rounds"], 0)

    def test_missing_level_and_missing_scope_rejected(self):
        self.done(); binding = self.start(); path, data = self.audit(binding)
        data["levels"].pop("L2"); c.write(path, data)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
        path, data = self.audit(binding)
        data["levels"]["L2"]["checks"][0]["id"] = "different-scope"; c.write(path, data)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)

    def test_wrong_binding_and_changed_evidence_rejected(self):
        self.done(); binding = self.start(); path, data = self.audit(binding)
        data["binding"] = dict(binding, phase="D2"); c.write(path, data)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
        self.audit(binding)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1")
        self.log.write_text("altered after merge")
        self.run_tool("task_state.py", "set", "--phase", "D1", "--status", "qa_passed", ok=False)

    def test_unresolved_issue_cannot_disappear(self):
        self.done()
        self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S0", "--level", "L2", "--root-cause", "lost", "--title", "critical")
        self.audit(self.start())
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)

    def test_different_new_roots_continue_and_retests_close_ledger(self):
        self.done(); self.audit(self.start(), [self.finding("root-a")]); self.finish("FAIL")
        self.repair(1)
        self.audit(self.start(), [self.finding("root-b")], [{"root_cause": "root-a", "status": "pass", "evidence": [c.asset(self.log)]}]); self.finish("FAIL")
        p = self.run_tool("task_state.py", "next")
        self.assertEqual(json.loads(p.stdout)["action"], "qa_rework")
        self.assertEqual(self.state()["open_issues"][0]["status"], "resolved")
        self.repair(2)
        self.audit(self.start(), retests=[{"root_cause": "root-b", "status": "pass", "evidence": [c.asset(self.log)]}]); self.finish()

    def test_same_root_two_failed_repairs_stop(self):
        self.done(); self.audit(self.start(), [self.finding("persistent")]); self.finish("FAIL")
        for _ in range(2):
            self.repair(1); self.audit(self.start(), [self.finding("persistent")]); self.finish("FAIL")
        p = self.run_tool("task_state.py", "next", ok=False)
        self.assertEqual(json.loads(p.stdout)["kind"], "same_root_repair_failed")

    def test_completed_round_cannot_be_aborted(self):
        self.done(); self.audit(self.start(), [self.finding("failure")])
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1")
        self.run_tool("task_state.py", "qa", "abort", "--phase", "D1", "--reason", "attempt to erase product failure", ok=False)

    def test_four_round_total_budget_and_rearm_cannot_reset_it(self):
        self.done()
        previous = None
        for index in range(4):
            retests = []
            if previous:
                self.repair(index)
                retests = [{"root_cause": previous, "status": "pass", "evidence": [c.asset(self.log)]}]
            root = f"new-root-{index}"
            self.audit(self.start(), [self.finding(root)], retests); self.finish("FAIL")
            previous = root
        p = self.run_tool("task_state.py", "next", ok=False)
        self.assertEqual(json.loads(p.stdout)["kind"], "qa_budget_exhausted")
        self.run_tool("task_state.py", "rearm", "--phase", "D1", "--by", "fixture", "--reason", "authorized retry cannot bypass cap", ok=False)

    def test_deduplicates_same_root_across_levels(self):
        self.done(); binding = self.start()
        findings = [{**self.finding("same-query-root"), "level": lv, "checks": [f"{lv}-001"]} for lv in ("L1", "L2")]
        path, data = self.audit(binding, findings)
        for lv in ("L1", "L2"):
            data["levels"][lv]["checks"][0]["status"] = "fail"
        c.write(path, data); self.finish("FAIL")
        self.assertEqual(len(self.state()["open_issues"]), 1)

    def test_no_silent_failed_check_or_zero_assertions(self):
        self.done(); binding = self.start(); path, data = self.audit(binding)
        data["levels"]["L2"]["checks"][0]["status"] = "fail"; c.write(path, data)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)
        data["levels"]["L2"]["checks"][0].update(status="pass", assertions=0); c.write(path, data)
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)

    def test_post_merge_issue_and_changed_artifact_block_set(self):
        self.done(); self.audit(self.start()); self.run_tool("task_state.py", "qa", "merge", "--phase", "D1")
        self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S0", "--level", "L2", "--root-cause", "late", "--title", "late issue")
        self.run_tool("task_state.py", "set", "--phase", "D1", "--status", "qa_passed", ok=False)
        (self.root / "build/app.bin").write_text("different binary")
        self.run_tool("task_state.py", "qa", "merge", "--phase", "D1", ok=False)

    def test_runtime_error_can_resume_same_round(self):
        self.done(); binding = self.start(); path, data = self.audit(binding)
        data["levels"]["L2"]["execution"] = "blocked"
        data["levels"]["L2"]["checks"][0].update(status="blocked", assertions=0)
        c.write(path, data); self.finish("ERROR")
        self.audit(binding); self.finish()
        self.assertEqual(self.state()["phases"][0]["qa_rounds"], 1)

    def test_human_risk_acceptance_stays_distinct_from_qa_pass(self):
        self.done(); self.audit(self.start(), [self.finding("known-risk")]); self.finish("FAIL")
        self.run_tool("task_state.py", "set", "--phase", "D1", "--status", "risk_accepted", "--by", "test-user",
                      "--note", "Explicit fixture authorization accepts this known residual; no claim that QA passed.")
        ph = self.state()["phases"][0]
        self.assertEqual(ph["status"], "risk_accepted")
        self.assertEqual(ph["human_override"]["qa_verdict"], "FAIL")

    def test_mutated_harness_invalidates_preflight(self):
        (self.ws / "verify/probe.py").write_text("print('different harness')")
        p = self.run_tool("task_state.py", "next", ok=False)
        self.assertEqual(json.loads(p.stdout)["action"], "preflight_required")

    def test_preflight_requires_both_positive_and_negative_cases(self):
        cfg = c.read(self.ws / "workflow.json")
        for cases in ([{"id": "only-negative", "run": "exit 1", "expect_exit": 1}],
                      [{"id": "only-positive", "run": "exit 0", "expect_exit": 0}]):
            cfg["preflight"]["tools"] = cases
            c.write(self.ws / "workflow.json", cfg)
            self.run_tool("workflow.py", "preflight", "--stage", "tools", ok=False)

    def test_blocking_issue_cannot_be_individually_hidden(self):
        self.done(); self.audit(self.start(), [self.finding("blocking-risk")]); self.finish("FAIL")
        self.run_tool("task_state.py", "issue", "accept-risk", "--id", "1", "--by", "test-user",
                      "--note", "Accept a residual without changing the original verdict", ok=False)
        self.assertEqual(self.state()["open_issues"][0]["status"], "open")

    def test_first_qa_can_record_an_existing_issue_without_claiming_a_repair(self):
        self.done()
        self.run_tool("task_state.py", "issue", "add", "--phase", "D1", "--severity", "S1", "--level", "L2",
                      "--root-cause", "known-before-qa", "--title", "Known before independent QA")
        self.audit(self.start(), [self.finding("known-before-qa")]); self.finish("FAIL")
        self.assertEqual(self.state()["phases"][0].get("repair_failures", {}), {})

    def test_sequential_repairs_of_multiple_roots_preserve_attempt_count(self):
        self.done(); self.audit(self.start(), [self.finding("one"), self.finding("two")]); self.finish("FAIL")
        self.repair(1); self.repair(2)
        self.audit(self.start(), [self.finding("one"), self.finding("two")]); self.finish("FAIL")
        self.assertEqual(self.state()["phases"][0]["repair_failures"], {"one": 1, "two": 1})

    def test_changed_spec_needs_explicit_sync(self):
        self.fm["accept"][0]["counterfeit"] = "changed contract"
        self.ticket()
        p = self.run_tool("task_state.py", "next", ok=False)
        self.assertEqual(json.loads(p.stdout)["action"], "blueprint_changed")

    def test_ui_contract_is_required(self):
        self.fm["touches"] = ["src/components/Button.vue"]
        errors = c.ticket_errors(self.fm)
        self.assertTrue(any("E2E" in x for x in errors))
        self.fm["ui"] = {"required": True}
        self.fm["accept"][0].update(form="E2E", entry="home", action="save", outcome="persisted", result="result.json")
        self.assertEqual(c.ticket_errors(self.fm), [])

    def test_root_level_ui_paths_require_e2e_in_real_lint(self):
        for directory in ("pages", "views", "components", "router", "routes"):
            with self.subTest(directory=directory):
                self.fm["touches"] = [directory + "/Invoice.vue"]
                self.assertTrue(any("E2E" in x for x in c.ticket_errors(self.fm)))
        self.ticket()
        p = subprocess.run([sys.executable, str(SCRIPTS / "dag_lint.py"), str(self.ws / "tickets")],
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("E2E", p.stdout)

    def e2e_ticket(self, assertions=2, outcome="saved"):
        self.fm["touches"] = ["src/components/Button.vue"]
        self.fm["ui"] = {"required": True}
        result = self.ws / "waves/ui-result.json"
        payload = {"status": "pass", "assertions": assertions, "entry": "home", "action": "save",
                   "outcome": outcome, "evidence": [c.asset(self.log)]}
        adapter = self.ws / "verify/ui_adapter.py"
        adapter.write_text("from pathlib import Path\nPath('doc/waves/ui-result.json').write_text(" + repr(json.dumps(payload)) + ")\n")
        self.fm["accept"][0].update(form="E2E", entry="home", action="save", outcome="saved", result="doc/waves/ui-result.json",
                                    run=f"{sys.executable} doc/verify/ui_adapter.py")
        self.ticket()
        self.run_tool("task_state.py", "sync", "--reason", "fixture plans E2E contract before implementation")
        self.run_tool("workflow.py", "preflight", "--stage", "tools")
        self.stamp()
        return result

    def test_e2e_adapter_protocol_complete_result_is_accepted(self):
        self.e2e_ticket()
        path = self.done()
        self.assertEqual(c.read(path)["checks"][0]["form"], "E2E")

    def test_e2e_rejects_zero_assertions_and_wrong_scenario(self):
        result = self.e2e_ticket(assertions=0)
        args = ("accept", "--ticket", "T-001", "--environment", "fixture", "--artifact-manifest", str(self.manifest))
        self.run_tool("workflow.py", *args, ok=False)
        result.unlink()
        self.e2e_ticket(outcome="different outcome")
        self.run_tool("workflow.py", *args, ok=False)

    def test_e2e_rejects_stale_result(self):
        result = self.e2e_ticket()
        c.write(result, {"status": "pass"})
        self.run_tool("workflow.py", "accept", "--ticket", "T-001", "--environment", "fixture", "--artifact-manifest", str(self.manifest), ok=False)

    def test_e2e_rejects_result_written_by_previous_lock_holder(self):
        result = self.e2e_ticket()
        events = self.ws / "waves/events.jsonl"
        offset = len(events.read_text())
        args = [sys.executable, str(SCRIPTS / "workflow.py"), "--ws", str(self.ws), "accept", "--ticket", "T-001",
                "--environment", "fixture", "--artifact-manifest", str(self.manifest)]
        with c.lock(self.ws / "waves/locks/verification.lock"):
            process = subprocess.Popen(args, cwd=self.root, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(process.wait)
            self.addCleanup(process.kill)
            deadline = time.monotonic() + 10
            while '"kind": "command_wait"' not in events.read_text()[offset:] and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIn('"kind": "command_wait"', events.read_text()[offset:])
            c.write(result, {"status": "pass"})
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1, stdout + stderr)
        self.assertIn("本次新文件", stderr)

    def test_e2e_rerun_preserves_previous_archived_evidence(self):
        result = self.e2e_ticket()
        first = c.read(self.done())
        result.unlink()
        self.done()
        for check in first["checks"]:
            c.validate_assets(check["evidence"])

    def test_runner_exposes_log_and_releases_lock_after_timeout(self):
        p = self.run_tool("workflow.py", "run", "--label", "log-check", "--", sys.executable, "-c", "print('observed')")
        log = json.loads(p.stdout)["evidence"]
        self.assertIn("observed", Path(log["path"]).read_text())
        self.run_tool("workflow.py", "run", "--label", "timeout-check", "--timeout", "1", "--", sys.executable, "-c", "import time;time.sleep(20)", ok=False)
        self.run_tool("workflow.py", "run", "--label", "after-timeout", "--", sys.executable, "-c", "print('released')")

    def test_wrapper_uses_v2_for_opted_in_state(self):
        p = self.run_tool("task_state.py", "next", entry=ENTRY)
        self.assertEqual(json.loads(p.stdout)["action"], "impl")

    def test_legacy_state_ignores_new_profile(self):
        state = self.state(); state.pop("workflow_version"); state.pop("release")
        c.write(self.state_path, state)
        p = self.run_tool("task_state.py", "set", "--ticket", "T-001", "--status", "done", "--note", "legacy unchanged", entry=ENTRY)
        self.assertEqual(self.state()["tickets"]["T-001"]["status"], "done")

    def test_resource_lock_times_out_before_command(self):
        code = "import fcntl,time,sys; f=open(sys.argv[1],'a'); fcntl.flock(f,fcntl.LOCK_EX); print('locked',flush=True); time.sleep(2)"
        path = self.ws / "resource.lock"
        child = subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True)
        self.assertEqual(child.stdout.readline().strip(), "locked")
        try:
            with self.assertRaises(c.ContractError):
                with c.lock(path, timeout=0.1):
                    self.fail("concurrent resource entry")
        finally:
            child.terminate(); child.wait(); child.stdout.close()
        with c.lock(path, timeout=0.1):
            pass


if __name__ == "__main__":
    unittest.main()
