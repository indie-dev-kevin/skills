import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SHIMS = SCRIPTS.parent / "shims"
FAKE_CLI = r"""
import json
import os
import sys
import time
from pathlib import Path

name = Path(sys.argv[0]).name
args = sys.argv[1:]
if args == ["--version"]:
    print("fake 1.0")
    sys.exit(0)
if args == ["models"]:
    print(os.environ.get("FAKE_MODELS", "gemini-4-neon-high\ngemini-4-neon-medium"))
    sys.exit(0)

if name == "codex":
    start = args.index("exec")
    profile = os.environ.get("FAKE_CODEX_PROFILE", "operator")
    if profile:
        assert args[start:start + 4] == ["exec", "--skip-git-repo-check", "-p", profile]
    else:
        assert args[start:start + 2] == ["exec", "--skip-git-repo-check"] and "-p" not in args[:-1]
    assert not {"-s", "--full-auto", "-m"}.intersection(args[:-1])
    output = Path(args[args.index("-o") + 1])
    prompt = args[-1]
else:
    output = None
    prompt = sys.stdin.read() if name == "claude" else args[-1]

calls = Path(os.environ["FAKE_CALLS"])
with (calls / "calls.jsonl").open("a") as handle:
    handle.write(json.dumps({"name": name, "args": args, "prompt": prompt,
                             "progress": os.environ.get("TONGCHOU_PROGRESS"),
                             "env": {key: os.environ[key] for key in (
                                 "PATH", "TONGCHOU_SHIM_DIR", "TONGCHOU_TRASH",
                                 "TONGCHOU_WORKDIR", "TONGCHOU_PROGRESS",
                             )}}) + "\n")
behavior = json.loads(os.environ.get("FAKE_BEHAVIOR", "{}")).get(name)
if behavior == "timeout":
    print("partial output: RATE LIMIT", flush=True)
    time.sleep(10)
if behavior == "quota":
    if output:
        output.write_text("partial draft", encoding="utf-8")
    else:
        print("partial draft")
    print("provider error: RATE LIMIT", file=sys.stderr)
    sys.exit(1)
if behavior == "quota-in-output":
    output.write_text("额度已用完", encoding="utf-8")
    sys.exit(1)
if behavior == "quota-no-draft":
    sys.exit("provider error: insufficient_quota")
if behavior == "error":
    print(prompt, file=sys.stderr)
    print("ordinary execution error", file=sys.stderr)
    sys.exit(2)
if "barrier:" in prompt:
    label = prompt.split("barrier:", 1)[1].split()[0]
    (calls / label).touch()
    deadline = time.monotonic() + 5
    while not ((calls / "one").exists() and (calls / "two").exists()):
        if time.monotonic() > deadline:
            sys.exit("the other worker did not start concurrently")
        time.sleep(0.02)
stream = json.loads(os.environ.get("FAKE_STREAM", "{}")).get(name)
if stream:
    # 模拟 --json / --output-format stream-json：事件流打到 stdout
    print(Path(stream).read_text(encoding="utf-8"), end="")
    if output:
        output.write_text("final from " + name, encoding="utf-8")
    sys.exit(0)
if output:
    output.write_text("ok from " + name, encoding="utf-8")
else:
    print("ok from " + name)
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("codex", "claude", "agy"):
        executable = bin_dir / name
        executable.write_text(f"#!{sys.executable}\n{FAKE_CLI}", encoding="utf-8")
        executable.chmod(0o755)
    calls = tmp_path / "calls"
    calls.mkdir()
    prefix = tmp_path / "clean-qa.md"
    prefix.write_text("---\nname: clean-qa\n---\nIndependent review instructions", encoding="utf-8")
    routing = {
        "providers": {},
        "workers": {
            "codex": {"kind": "codex", "family": "openai", "profile": "operator", "status": "verified"},
            "claude-headless": {
                "kind": "cli", "cmd": ["claude", "-p"], "family": "anthropic",
                "model": "claude-sonnet-5-5", "status": "approved",
            },
            "gemini": {
                "kind": "cli", "cmd": ["agy", "--mode", "plan", "-p"], "prompt_via": "arg",
                "model": "gemini-4-neon-high", "family": "google", "status": "approved",
            },
            "gemini-agent": {
                "kind": "cli", "cmd": ["agy", "--mode", "auto", "-p"], "prompt_via": "arg",
                "model": "gemini-4-neon-high", "family": "google", "status": "approved",
            },
            "gemini-neon": {
                "kind": "cli", "cmd": ["agy", "--mode", "plan", "-p"], "prompt_via": "arg",
                "model": "gemini-4-neon-medium", "family": "google", "status": "verified",
            },
        },
        "routes": {
            "default": {"worker": "codex", "fallback": ["claude-headless", "gemini-agent"]},
            "code": {"worker": "codex", "fallback": ["claude-headless", "gemini-agent"]},
            "review": {"workers": ["claude-headless", "gemini-agent", "codex"], "prefix": str(prefix)},
            "look": {"worker": "gemini", "fallback": ["gemini-neon", "codex"]},
            "read-long": "gemini",
            "research": {"worker": "codex", "search": True, "effort": "medium", "fallback": ["gemini"]},
            "write": {"worker": "gemini-agent", "fallback": ["claude-headless"]},
        },
        "pools": {
            "codex": {
                "default": {"worker": "codex", "fallback": ["claude-headless", "gemini-agent"]},
                "code": {"worker": "codex", "fallback": ["claude-headless", "gemini-agent"]},
                "research": {"worker": "codex", "search": True, "effort": "medium", "fallback": ["gemini"]},
            },
            "gemini": {
                "default": {"worker": "gemini-agent", "fallback": ["claude-headless", "codex"]},
                "code": {"worker": "gemini-agent", "fallback": ["claude-headless", "codex"]},
                "research": {"worker": "gemini", "fallback": ["codex"]},
            },
        },
        "aliases": {"sonnet": "claude-headless", "gemini": "gemini-agent"},
    }
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TONGCHOU_ROUTING", str(tmp_path / "routing.yaml"))
    monkeypatch.setenv("TONGCHOU_KEYS_FILE", str(tmp_path / "no-keys.env"))
    monkeypatch.setenv("TONGCHOU_POOL_FILE", str(tmp_path / "pool"))
    monkeypatch.delenv("TONGCHOU_POOL", raising=False)
    monkeypatch.setenv("FAKE_CALLS", str(calls))
    monkeypatch.setenv("FAKE_BEHAVIOR", "{}")
    monkeypatch.setenv("FAKE_MODELS", "gemini-4-neon-high\ngemini-4-neon-medium")
    write_yaml(tmp_path / "routing.yaml", routing)
    return tmp_path, routing


def write_yaml(path, data):
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def run(root, *args, script="dispatch.py"):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *map(str, args)],
        cwd=root, capture_output=True, text=True, timeout=10,
    )


def rows(root):
    return read_jsonl(root / ".tongchou" / "ledger.jsonl")


def calls(root):
    return read_jsonl(root / "calls" / "calls.jsonl")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


PROGRESS_NOTE = "\n\n每完成一个步骤，往 $TONGCHOU_PROGRESS（"


def task_body(prompt):
    """去掉 dispatch 自动追加在任务书末尾的进度文件说明。"""
    return prompt.split(PROGRESS_NOTE, 1)[0]


@pytest.mark.parametrize("location", ["root", "nested", "outside"])
def test_agy_receives_shim_copies_in_its_project(workspace, location, monkeypatch):
    root, routing = workspace
    project = root / "project"
    project.mkdir()
    cd = {"root": project, "nested": project / "src", "outside": root / "project-worktree"}[location]
    cd.mkdir(exist_ok=True)
    shim_root = cd if location == "outside" else project
    shim_dir = shim_root / ".tongchou" / "shims"
    shim_dir.mkdir(parents=True)
    for name in ("rm", "git"):
        stale = shim_dir / name
        stale.write_text("stale copy", encoding="utf-8")
        stale.chmod(0o600)
    monkeypatch.setenv("HOME", str(root))
    routing["workers"]["gemini"]["cmd"][0] = "~/bin/agy"
    write_yaml(root / "routing.yaml", routing)

    result = run(root, "gemini", "--text", "check shims", "--ws", project, "--cd", cd)

    assert result.returncode == 0, result.stderr
    env = calls(root)[0]["env"]
    assert env["PATH"].split(os.pathsep)[0] == str(shim_dir)
    assert env["TONGCHOU_SHIM_DIR"] == str(shim_dir)
    for name in ("rm", "git"):
        copy = shim_dir / name
        assert copy.read_bytes() == (SHIMS / name).read_bytes()
        assert os.access(copy, os.X_OK)
    if location == "outside":
        assert not (project / ".tongchou" / "shims").exists()


def test_agy_copied_shims_protect_and_forward_commands(workspace, monkeypatch):
    root, _ = workspace
    inherited_shims = root / "parent-dispatch" / ".tongchou" / "shims"
    parent_shims = {str(SHIMS), os.environ.get("TONGCHOU_SHIM_DIR")}
    base_path = os.pathsep.join(part for part in os.environ["PATH"].split(os.pathsep)
                                if part not in parent_shims)
    monkeypatch.setenv("TONGCHOU_SHIM_DIR", str(inherited_shims))
    monkeypatch.setenv("PATH", os.pathsep.join([str(inherited_shims), str(SHIMS), base_path]))

    result = run(root, "gemini", "--text", "check shims")
    assert result.returncode == 0, result.stderr
    env = {**os.environ, **calls(root)[0]["env"]}
    assert env["PATH"] == os.pathsep.join([str(root / ".tongchou" / "shims"), base_path])

    victim = root / "victim.txt"
    victim.write_text("recover me", encoding="utf-8")
    removed = subprocess.run(["rm", "victim.txt"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=5)
    assert removed.returncode == 0, removed.stderr
    assert not victim.exists()
    trashed = Path(env["TONGCHOU_TRASH"]) / victim.relative_to("/")
    assert trashed.read_text(encoding="utf-8") == "recover me"
    direct = subprocess.run(["rm", str(trashed)], cwd=root, env=env,
                            capture_output=True, text=True, timeout=5)
    assert direct.returncode == 0, direct.stderr
    assert not trashed.exists()

    blocked = subprocess.run(["git", "reset", "--hard"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=5)
    assert blocked.returncode == 1
    assert "已拒绝" in blocked.stderr
    version = subprocess.run(["git", "--version"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=5)
    assert version.returncode == 0, version.stderr
    assert version.stdout.startswith("git version ")


def test_review_of_uses_latest_successful_non_review_attempt(workspace):
    root, _ = workspace
    ledger = root / ".tongchou" / "ledger.jsonl"
    ledger.parent.mkdir()
    past = [
        {"task": "T1", "worker": "claude-headless", "route": "code", "ok": True},
        {"task": "T1", "worker": "codex", "route": "code", "ok": True},
        {"task": "T1", "worker": "claude-headless", "route": "code", "ok": False},
        {"task": "T1", "worker": "claude-headless", "route": "review", "ok": True},
        {"task": "T1", "worker": "claude-headless", "route": "code", "type": "verdict", "verdict": "pass"},
    ]
    ledger.write_text("".join(json.dumps(row) + "\n" for row in past), encoding="utf-8")
    result = run(root, "review", "--text", "check it", "--task", "QA1", "--of", "T1")
    assert result.returncode == 0, result.stderr
    assert rows(root)[-1]["worker"] == "claude-headless"
    assert task_body(calls(root)[0]["prompt"]) == (
        "Independent review instructions\n\n---\n\n只读任务：请勿修改项目文件。\n\ncheck it"
    )


def test_codex_profile_comes_from_routing_and_can_be_omitted(workspace, monkeypatch):
    root, routing = workspace
    assert run(root, "code", "--text", "a", "--task", "P1").returncode == 0
    del routing["workers"]["codex"]["profile"]
    write_yaml(root / "routing.yaml", routing)
    monkeypatch.setenv("FAKE_CODEX_PROFILE", "")
    result = run(root, "code", "--text", "b", "--task", "P2")
    assert result.returncode == 0, result.stderr
    monkeypatch.setenv("FAKE_CODEX_PROFILE", "other")
    result = run(root, "code", "--text", "c", "--task", "P3", "--profile", "other")
    assert result.returncode == 0, result.stderr
    assert [call["name"] for call in calls(root)] == ["codex", "codex", "codex"]


def test_relative_review_prefix_is_read_from_skill_dir(workspace):
    root, routing = workspace
    routing["routes"]["review"]["prefix"] = "clean-qa.md"
    write_yaml(root / "routing.yaml", routing)
    result = run(root, "review", "--text", "check it", "--author", "codex")
    assert result.returncode == 0, result.stderr
    body = task_body(calls(root)[0]["prompt"])
    assert body.startswith("你是独立对抗验收者") and body.endswith("check it")
    assert "name: clean-qa" not in body


def test_review_explicit_author_and_missing_author(workspace):
    root, _ = workspace
    result = run(root, "review", "--text", "check it")
    assert result.returncode != 0
    assert "--of" in result.stderr and "--author" in result.stderr
    assert not (root / ".tongchou").exists()
    result = run(root, "review", "--text", "check it", "--author", "claude-headless")
    assert result.returncode == 0, result.stderr
    assert rows(root)[-1]["worker"] == "gemini-agent"
    assert calls(root)[0]["args"][:2] == ["--mode", "auto"]


def test_gemini_agent_is_only_available_through_routes(workspace):
    root, routing = workspace
    routing["workers"]["backup-only"] = {
        "kind": "cli", "cmd": ["agy", "--mode", "auto", "-p"], "prompt_via": "arg",
        "model": "gemini-4-neon-high", "family": "google", "status": "approved",
        "route_only": True,
    }
    write_yaml(root / "routing.yaml", routing)
    result = run(root, "backup-only", "--text", "direct dispatch")
    assert result.returncode != 0
    assert "兜底" in result.stderr and "review" in result.stderr
    assert not (root / "calls" / "calls.jsonl").exists()


def test_code_fallback_archives_output_and_log_and_keeps_prompt(workspace, monkeypatch):
    root, _ = workspace
    monkeypatch.setenv("FAKE_BEHAVIOR", '{"codex": "quota", "claude": "quota"}')
    result = run(root, "code", "--text", "same prompt", "--task", "T2", "--out", "result.md")
    assert result.returncode == 0, result.stderr
    assert "Codex 额度/限流 → 换 claude-headless" in result.stdout
    ledger = rows(root)
    assert [row["worker"] for row in ledger] == ["codex", "claude-headless", "gemini-agent"]
    assert [row["ok"] for row in ledger] == [False, False, True]
    assert [row["fallback_from"] for row in ledger] == [None, "codex", "claude-headless"]
    assert all(row["fallback_reason"] for row in ledger[1:])
    attempts = calls(root)
    assert [task_body(call["prompt"]) for call in attempts] == ["same prompt"] * 3
    assert [call["name"] for call in attempts] == ["codex", "claude", "agy"]
    local_shims = root / ".tongchou" / "shims"
    for call, expected, row in zip(attempts, [SHIMS, SHIMS, local_shims], ledger):
        env = call["env"]
        assert env["PATH"].split(os.pathsep)[0] == str(expected)
        assert env["TONGCHOU_SHIM_DIR"] == str(expected)
        assert env["TONGCHOU_TRASH"] == row["trash"] == ledger[0]["trash"]
        assert env["TONGCHOU_WORKDIR"] == str(root)
        assert env["TONGCHOU_PROGRESS"] == str(root / ".tongchou" / "runs" / "T2.progress.md")
    assert (root / "result.md").read_text(encoding="utf-8").strip() == "ok from agy"
    assert (root / "result.md.codex.failed").read_text(encoding="utf-8") == "partial draft"
    assert "RATE LIMIT" in Path(ledger[0]["log"]).read_text(encoding="utf-8")
    assert "partial draft" in (root / "result.md.claude-headless.failed").read_text(encoding="utf-8")


def test_fallback_with_no_draft_does_not_link_to_next_workers_output(workspace, monkeypatch):
    root, _ = workspace
    monkeypatch.setenv("FAKE_BEHAVIOR", '{"codex": "quota-no-draft"}')
    result = run(root, "code", "--text", "same prompt", "--out", "result.md")
    assert result.returncode == 0, result.stderr
    first, second = rows(root)
    assert first["out"] != second["out"]
    assert Path(first["log"]).name == "result.md.codex.failed.log"
    assert "insufficient_quota" in Path(first["log"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("behavior, extra", [("error", []), ("quota", ["--no-fallback"])])
def test_failure_without_fallback(workspace, monkeypatch, behavior, extra):
    root, _ = workspace
    monkeypatch.setenv("FAKE_BEHAVIOR", json.dumps({"codex": behavior}))
    result = run(root, "code", "--text", "Describe a rate limit", *extra)
    assert result.returncode != 0
    assert [row["worker"] for row in rows(root)] == ["codex"]
    assert rows(root)[0]["ok"] is False


def test_research_falls_back_on_result_text(workspace, monkeypatch):
    root, _ = workspace
    monkeypatch.setenv("FAKE_BEHAVIOR", '{"codex": "quota-in-output"}')
    result = run(root, "research", "--text", "research it")
    assert result.returncode == 0, result.stderr
    assert [row["worker"] for row in rows(root)] == ["codex", "gemini"]
    codex, agy = calls(root)
    assert codex["args"][0] == "--search"
    assert 'model_reasoning_effort="medium"' in codex["args"]
    assert agy["args"][:2] == ["--mode", "plan"]
    assert codex["env"]["PATH"].split(os.pathsep)[0] == str(SHIMS)
    assert agy["env"]["PATH"].split(os.pathsep)[0] == str(root / ".tongchou" / "shims")


@pytest.mark.parametrize("target, worker, executable", [
    ("code", "codex", "codex"), ("look", "gemini", "agy"),
])
@pytest.mark.parametrize("use_override", [False, True])
def test_cli_timeout_is_recorded_and_never_falls_back(
    workspace, monkeypatch, target, worker, executable, use_override
):
    root, routing = workspace
    routing["workers"][worker]["timeout"] = 30 if use_override else 3
    write_yaml(root / "routing.yaml", routing)
    monkeypatch.setenv("FAKE_BEHAVIOR", json.dumps({executable: "timeout"}))
    extra = ["--timeout", "3"] if use_override else []
    result = run(root, target, "--text", "stall", *extra)
    assert result.returncode != 0
    assert "超时" in result.stderr
    ledger = rows(root)
    assert len(ledger) == 1
    assert ledger[0]["worker"] == worker and ledger[0]["ok"] is False
    assert ledger[0]["error"] == "超时"
    assert "partial output" in Path(ledger[0]["log"]).read_text(encoding="utf-8") or (
        target == "look" and "partial output" in Path(ledger[0]["out"]).read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("other_cd", ["work/../work", "work/child"])
def test_batch_rejects_same_or_nested_write_directories_before_dispatch(workspace, other_cd):
    root, _ = workspace
    (root / "work" / "child").mkdir(parents=True)
    (root / "task.md").write_text("work", encoding="utf-8")
    manifest = write_yaml(root / "batch.yaml", [
        {"target": "code", "prompt": "task.md", "task": "T1", "cd": "work"},
        {"target": "default", "prompt": "task.md", "task": "T2", "cd": other_cd},
    ])
    result = run(root, "batch", manifest, "--ws", root)
    assert result.returncode != 0
    assert "同一份产物同一时间只能一个执行者改" in result.stderr
    assert "worktree" in result.stderr
    assert not (root / ".tongchou").exists()
    assert not (root / "calls" / "calls.jsonl").exists()


def test_batch_runs_readonly_items_concurrently_in_same_directory(workspace):
    root, _ = workspace
    (root / "one.md").write_text("barrier:one", encoding="utf-8")
    (root / "two.md").write_text("barrier:two", encoding="utf-8")
    manifest = write_yaml(root / "batch.yaml", [
        {"target": "look", "prompt": "one.md", "task": "T1", "cd": "."},
        {"target": "code", "prompt": "two.md", "task": "T2", "cd": ".", "readonly": True},
    ])
    result = run(root, "batch", manifest)
    assert result.returncode == 0, result.stderr
    assert "批量汇总" in result.stdout
    assert {row["task"] for row in rows(root)} == {"T1", "T2"}
    assert all(row["ok"] for row in rows(root))


def test_verdict_and_stats_include_legacy_dispatch_rows(workspace, monkeypatch):
    root, _ = workspace
    empty = run(root, "stats", "--ws", root)
    assert empty.returncode == 0
    assert not (root / ".tongchou").exists()
    unknown = run(root, "verdict", "unknown", "pass")
    assert unknown.returncode != 0
    assert not (root / ".tongchou").exists()
    ledger = root / ".tongchou" / "ledger.jsonl"
    ledger.parent.mkdir()
    ledger.write_text(
        '{"task":"T0","route":"code","worker":"codex","ok":true,"seconds":2.0}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_BEHAVIOR", '{"codex": "quota"}')
    result = run(root, "code", "--text", "work", "--task", "T3")
    assert result.returncode == 0, result.stderr
    for task, verdict in [("T3", "pass"), ("T3", "rework"), ("T0", "reject")]:
        result = run(root, "verdict", task, verdict, "--note", "统筹验收", "--ws", root)
        assert result.returncode == 0, result.stderr
    verdict_rows = [row for row in rows(root) if row.get("type") == "verdict"]
    assert [(row["worker"], row["route"], row["verdict"]) for row in verdict_rows] == [
        ("claude-headless", "code", "pass"), ("claude-headless", "code", "rework"),
        ("codex", "code", "reject"),
    ]
    assert all(row["note"] == "统筹验收" for row in verdict_rows)
    before = ledger.read_bytes()
    result = run(root, "stats", "--ws", root)
    assert result.returncode == 0, result.stderr
    table = [line.split("\t") for line in result.stdout.splitlines()]
    assert table[1] == ["当前池：codex"]
    assert ["code", "claude-headless", "1", "1", "1", "1", "1", "0"] == table[2][:8]
    assert ["code", "codex", "2", "1", "0", "0", "0", "1"] == table[3][:8]
    assert float(table[3][8]) == pytest.approx((2.0 + rows(root)[1]["seconds"]) / 2, abs=0.06)
    assert ledger.read_bytes() == before


def test_reserved_route_name_is_rejected(workspace):
    root, routing = workspace
    routing["routes"]["stats"] = "codex"
    write_yaml(root / "routing.yaml", routing)
    result = run(root, "code", "--text", "work")
    assert result.returncode != 0
    assert "stats" in result.stderr
    assert not (root / ".tongchou").exists()


def test_doctor_checks_agy_models_and_all_route_references(workspace, monkeypatch):
    root, routing = workspace
    routing["workers"]["gemini-agent"]["status"] = "pending"
    routing["workers"]["claude-headless"]["status"] = "broken"
    write_yaml(root / "routing.yaml", routing)
    monkeypatch.setenv("FAKE_MODELS", "gemini-4-neon-medium\ngemini-4-neon-high-extra")
    result = run(root, script="doctor.py")
    assert result.returncode != 0
    assert "agy models" in result.stdout and "缺少 gemini-4-neon-high" in result.stdout
    assert "claude 命令" in result.stdout
    assert "路由 code → claude-headless" in result.stdout and "broken" in result.stdout
    assert "路由 review → gemini-agent" in result.stdout and "pending" in result.stdout


def test_pool_default_is_codex_and_use_switches_to_gemini_with_fallback(workspace, monkeypatch):
    root, _ = workspace
    pool_path = root / "pool"
    shown = run(root, "use")
    assert shown.returncode == 0, shown.stderr
    assert not pool_path.exists()
    assert "当前池：codex" in shown.stdout
    assert "code → codex（兜底：claude-headless → gemini-agent）" in shown.stdout
    assert "default → codex（兜底：claude-headless → gemini-agent）" in shown.stdout
    assert "research → codex（兜底：gemini）" in shown.stdout

    first = run(root, "code", "--text", "default pool work", "--task", "P1")
    assert first.returncode == 0, first.stderr
    assert rows(root)[-1]["worker"] == "codex"
    assert rows(root)[-1]["pool"] == "codex"

    switched = run(root, "use", "gemini")
    assert switched.returncode == 0, switched.stderr
    assert pool_path.read_text(encoding="utf-8").strip() == "gemini"
    assert "当前池：gemini" in switched.stdout
    assert "code → gemini-agent（兜底：claude-headless → codex）" in switched.stdout
    assert "default → gemini-agent（兜底：claude-headless → codex）" in switched.stdout
    assert "research → gemini（兜底：codex）" in switched.stdout
    assert run(root, "use").stdout == switched.stdout

    monkeypatch.setenv("FAKE_BEHAVIOR", '{"agy": "quota"}')
    second = run(root, "code", "--text", "gemini pool work", "--task", "P2", "--out", "p2.md")
    assert second.returncode == 0, second.stderr
    assert "gemini-agent 额度/限流 → 换 claude-headless" in second.stdout
    recent = rows(root)[-2:]
    assert [row["worker"] for row in recent] == ["gemini-agent", "claude-headless"]
    assert [row["ok"] for row in recent] == [False, True]
    assert [row["pool"] for row in recent] == ["gemini", "gemini"]
    assert (root / "p2.md").read_text(encoding="utf-8").strip() == "ok from claude"

    stats = run(root, "stats", "--ws", root)
    assert stats.returncode == 0, stats.stderr
    assert stats.stdout.splitlines()[1] == "当前池：gemini"


def test_pool_env_overrides_pool_file(workspace, monkeypatch):
    root, _ = workspace
    pool_path = root / "pool"
    assert run(root, "use", "gemini").returncode == 0
    monkeypatch.setenv("TONGCHOU_POOL", "codex")

    shown = run(root, "use")
    assert shown.returncode == 0, shown.stderr
    assert "当前池：codex" in shown.stdout
    assert pool_path.read_text(encoding="utf-8").strip() == "gemini"

    dispatched = run(root, "code", "--text", "env override", "--task", "P3")
    assert dispatched.returncode == 0, dispatched.stderr
    assert rows(root)[-1]["worker"] == "codex"
    assert rows(root)[-1]["pool"] == "codex"
    assert pool_path.read_text(encoding="utf-8").strip() == "gemini"


def test_unknown_pool_and_reserved_use_route_are_rejected(workspace, monkeypatch):
    root, routing = workspace
    pool_path = root / "pool"
    bad_switch = run(root, "use", "nonexistent")
    assert bad_switch.returncode != 0
    assert "nonexistent" in bad_switch.stderr
    assert "codex" in bad_switch.stderr and "gemini" in bad_switch.stderr
    assert not pool_path.exists()

    monkeypatch.setenv("TONGCHOU_POOL", "nonexistent")
    for cmd in [("use",), ("code", "--text", "work")]:
        failed = run(root, *cmd)
        assert failed.returncode != 0
        assert "nonexistent" in failed.stderr and "codex" in failed.stderr
    monkeypatch.delenv("TONGCHOU_POOL")

    routing["routes"]["use"] = "codex"
    write_yaml(root / "routing.yaml", routing)
    reserved = run(root, "code", "--text", "work")
    assert reserved.returncode != 0
    assert "use" in reserved.stderr


def test_review_cross_family_unaffected_by_pool_and_yaml_only_third_pool(workspace):
    root, routing = workspace
    assert run(root, "use", "gemini").returncode == 0
    authored = run(root, "code", "--text", "implement feature", "--task", "T9")
    assert authored.returncode == 0, authored.stderr
    assert rows(root)[-1]["worker"] == "gemini-agent"

    by_task = run(root, "review", "--text", "review it", "--of", "T9")
    assert by_task.returncode == 0, by_task.stderr
    assert rows(root)[-1]["worker"] == "claude-headless"
    assert rows(root)[-1]["pool"] == "gemini"

    assert run(root, "use", "codex").returncode == 0
    by_author = run(root, "review", "--text", "review it", "--author", "gemini-agent")
    assert by_author.returncode == 0, by_author.stderr
    assert rows(root)[-1]["worker"] == "claude-headless"

    routing["pools"]["claude"] = {
        "default": {"worker": "claude-headless", "fallback": ["codex"]},
        "code": {"worker": "claude-headless", "fallback": ["codex"]},
    }
    write_yaml(root / "routing.yaml", routing)
    assert run(root, "use", "claude").returncode == 0
    third = run(root, "code", "--text", "third pool")
    assert third.returncode == 0, third.stderr
    assert rows(root)[-1]["worker"] == "claude-headless"
    assert rows(root)[-1]["pool"] == "claude"


def test_doctor_prints_current_pool_and_checks_active_pool_routes(workspace):
    root, routing = workspace
    assert run(root, "use", "gemini").returncode == 0
    routing["workers"]["gemini-agent"]["status"] = "pending"
    write_yaml(root / "routing.yaml", routing)
    result = run(root, script="doctor.py")
    assert result.returncode != 0
    assert "当前池：gemini" in result.stdout
    assert "路由 code → gemini-agent：status=pending" in result.stdout
    assert "路由 research → gemini（gemini-4-neon-high）" in result.stdout


# ---------------------------------------------------------------------------
# T10b：事件流 → out/.log/.audit.md、--plan-only、进度文件
# ---------------------------------------------------------------------------

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def stream_fixture(root, name):
    path = root / f"{name}-stream.jsonl"
    path.write_text((FIXTURES / f"{name}.ndjson").read_text(encoding="utf-8").replace("{CD}", str(root)),
                    encoding="utf-8")
    return path


@pytest.mark.parametrize("target, fake, fixture, answer, deletes, outside", [
    ("claude-headless", "claude", "claude", "Claude 的最终回答：改了 a.py", 2, 1),
    ("gemini-agent", "agy", "agy", "agy 的最终回答", 1, 1),
    ("codex", "codex", "codex", "final from codex", 3, 1),
])
def test_stream_output_goes_to_log_answer_to_out_and_audit_runs(
        workspace, monkeypatch, target, fake, fixture, answer, deletes, outside):
    root, _ = workspace
    stream = stream_fixture(root, fixture)
    monkeypatch.setenv("FAKE_STREAM", json.dumps({fake: str(stream)}))
    result = run(root, target, "--text", "do it", "--task", "S1", "--out", "res.md")
    assert result.returncode == 0, result.stderr
    out, log, report = root / "res.md", root / "res.md.log", root / "res.md.audit.md"
    assert out.read_text(encoding="utf-8") == answer
    assert stream.read_text(encoding="utf-8") in log.read_text(encoding="utf-8")
    assert f"审计：删除 {deletes} 条，项目外 {outside} 条 → {report}" in result.stdout
    assert "## 删除类" in report.read_text(encoding="utf-8")
    row = rows(root)[-1]
    assert (row["audit_deletes"], row["audit_outside"], row["audit"]) == (deletes, outside, str(report))
    if fake == "codex":
        args = calls(root)[-1]["args"]
        assert "--json" in args and args[args.index("-o") + 1] == str(out)


def test_unparseable_stream_falls_back_to_raw_stdout_and_zero_audit_is_printed(workspace):
    root, _ = workspace
    result = run(root, "claude-headless", "--text", "hi", "--task", "S2", "--out", "res.md")
    assert result.returncode == 0, result.stderr
    assert (root / "res.md").read_text(encoding="utf-8") == "ok from claude\n"
    assert f"审计：删除 0 条，项目外 0 条 → {root / 'res.md.audit.md'}" in result.stdout
    assert rows(root)[-1]["audit_deletes"] == 0 and rows(root)[-1]["audit_outside"] == 0


def test_plan_only_prefix_readonly_and_ledger_phase(workspace):
    root, _ = workspace
    result = run(root, "code", "--plan-only", "--text", "重构 X", "--task", "P1")
    assert result.returncode == 0, result.stderr
    prompt = task_body(calls(root)[0]["prompt"])
    assert prompt == ("这一轮只读代码、写实施方案：要改哪些文件、每处怎么改、风险和要统筹定的点。"
                      "不要改任何文件。\n\n重构 X")
    assert rows(root)[-1]["phase"] == "plan"
    result = run(root, "code", "--text", "按方案做", "--task", "P1")
    assert "phase" not in rows(root)[-1]


def test_plan_only_batch_items_count_as_readonly(workspace):
    root, _ = workspace
    (root / "a.md").write_text("plan a", encoding="utf-8")
    (root / "b.md").write_text("plan b", encoding="utf-8")
    manifest = write_yaml(root / "batch.yaml", [
        {"target": "code", "prompt": "a.md", "task": "PA", "cd": ".", "plan_only": True},
        {"target": "code", "prompt": "b.md", "task": "PB", "cd": ".", "plan_only": True},
    ])
    result = run(root, "batch", manifest)
    assert result.returncode == 0, result.stderr
    assert {row["phase"] for row in rows(root)} == {"plan"}
    # 不是 plan_only 的两个写任务同目录仍然拒绝
    manifest = write_yaml(root / "batch2.yaml", [
        {"target": "code", "prompt": "a.md", "task": "PA", "cd": "."},
        {"target": "code", "prompt": "b.md", "task": "PB", "cd": ".", "plan_only": False},
    ])
    assert run(root, "batch", manifest).returncode != 0


def test_progress_file_env_and_instruction(workspace):
    root, _ = workspace
    result = run(root, "code", "--text", "做事", "--task", "T7")
    assert result.returncode == 0, result.stderr
    progress = (root / ".tongchou" / "runs" / "T7.progress.md").resolve()
    call = calls(root)[0]
    assert call["progress"] == str(progress)
    assert call["prompt"].endswith(
        f"每完成一个步骤，往 $TONGCHOU_PROGRESS（{progress}）追加一行：时间 + 做了什么。"
        "这是你唯一可以写的 .tongchou 下的文件。"
    )
    assert rows(root)[-1]["progress"] == str(progress)


@pytest.mark.parametrize("target", ["code", "research", "look", "write", "gemini-neon"])
def test_project_pin_overrides_pool_routes_and_direct_workers(workspace, target):
    root, _ = workspace
    assert run(root, "use", "gemini").returncode == 0
    pin = run(root, "pin", "SoNNeT")
    assert pin.returncode == 0, pin.stderr
    assert "本项目全部任务 → claude-headless（claude-sonnet-5-5）" in pin.stdout

    result = run(root, target, "--text", "do the work")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "点名：SoNNeT（claude-sonnet-5-5）"
    assert [call["name"] for call in calls(root)] == ["claude"]
    attempt, = rows(root)
    assert attempt["pool"] == "gemini"
    assert attempt["route"] == ("" if target == "gemini-neon" else target)
    assert attempt["worker"] == attempt["pinned"] == "claude-headless"
    assert attempt["pin_scope"] == "project"
    assert task_body(calls(root)[0]["prompt"]).startswith("只读任务：") == (target in {"research", "look"})


def test_task_pin_matches_hyphen_boundary_and_overrides_project_pin(workspace):
    root, _ = workspace
    assert run(root, "pin", "sonnet", "--task", "T3").returncode == 0
    for task in ("T3", "T3-plan", "T30", "T4"):
        extra = ["--plan-only"] if task == "T3-plan" else []
        result = run(root, "code", "--task", task, "--text", "work", *extra)
        assert result.returncode == 0, result.stderr
    assert run(root, "pin", "gemini").returncode == 0
    for task in ("T3-review", "T4"):
        result = run(root, "code", "--task", task, "--text", "work again")
        assert result.returncode == 0, result.stderr

    ledger = rows(root)
    assert [(row["worker"], row.get("pin_scope")) for row in ledger] == [
        ("claude-headless", "task"), ("claude-headless", "task"),
        ("codex", None), ("codex", None),
        ("claude-headless", "task"), ("gemini-agent", "project"),
    ]
    assert ledger[1]["phase"] == "plan"
    assert task_body(calls(root)[1]["prompt"]).startswith("这一轮只读代码、写实施方案：")
    assert "pinned" not in ledger[2]


def test_pinned_quota_failure_stops_without_fallback(workspace, monkeypatch):
    root, _ = workspace
    assert run(root, "pin", "gemini", "--task", "T3").returncode == 0
    monkeypatch.setenv("FAKE_BEHAVIOR", '{"agy": "quota"}')

    result = run(root, "code", "--task", "T3", "--text", "work")
    assert result.returncode != 0
    assert "点名的 gemini-agent 额度用完" in result.stderr
    assert "dispatch.py unpin --task T3" in result.stderr
    assert [call["name"] for call in calls(root)] == ["agy"]
    attempt, = rows(root)
    assert (attempt["ok"], attempt["pinned"], attempt["pin_scope"]) == (False, "gemini-agent", "task")
    assert attempt["fallback_from"] is None


@pytest.mark.parametrize("task_args", [[], ["--task", "T3-review"]])
def test_pinned_review_executes_same_family_with_original_prompt_constraints(workspace, task_args):
    root, routing = workspace
    routing["routes"]["review"]["workers"] = ["claude-headless"]
    write_yaml(root / "routing.yaml", routing)
    assert run(root, "pin", "sonnet", "--task", "T3").returncode == 0
    assert run(root, "code", "--task", "T3", "--text", "implement").returncode == 0

    result = run(root, "review", "--of", "T3", "--text", "check it", *task_args)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[:2] == [
        "点名：sonnet（claude-sonnet-5-5）", "复核者和作者同一家（点名）",
    ]
    assert task_body(calls(root)[-1]["prompt"]) == (
        "Independent review instructions\n\n---\n\n只读任务：请勿修改项目文件。\n\ncheck it"
    )
    assert rows(root)[-1]["worker"] == "claude-headless"


def test_pinned_worker_keeps_research_route_options(workspace):
    root, _ = workspace
    assert run(root, "pin", "codex").returncode == 0
    result = run(root, "research", "--text", "investigate")
    assert result.returncode == 0, result.stderr
    args = calls(root)[0]["args"]
    assert "--search" in args and 'model_reasoning_effort="medium"' in args


def test_batch_applies_project_and_task_pins_in_selected_workspace(workspace):
    root, _ = workspace
    project = root / "project"
    ws = project / ".tongchou"
    assert run(root, "pin", "gemini", "--ws", project).returncode == 0
    assert run(root, "pin", "sonnet", "--task", "T3", "--ws", ws).returncode == 0
    assert "无" in run(root, "pin").stdout
    (root / "prompt.md").write_text("investigate", encoding="utf-8")
    manifest = write_yaml(root / "batch.yaml", [
        {"target": "research", "prompt": "prompt.md", "task": "T3-plan"},
        {"target": "look", "prompt": "prompt.md", "task": "T30"},
    ])

    result = run(root, "batch", manifest, "--ws", project)
    assert result.returncode == 0, result.stderr
    assert {row["task"]: (row["pinned"], row["pin_scope"]) for row in rows(project)} == {
        "T3-plan": ("claude-headless", "task"), "T30": ("gemini-agent", "project"),
    }
    assert sorted(call["name"] for call in calls(root)) == ["agy", "claude"]


def test_pin_listing_and_all_unpin_modes(workspace):
    root, _ = workspace
    for args in [("sonnet",), ("gemini", "--task", "T3"), ("claude-headless", "--task", "T4")]:
        assert run(root, "pin", *args).returncode == 0
    shown = run(root, "pin").stdout
    assert "本项目全部任务 → claude-headless" in shown and "T3 → gemini-agent" in shown
    assert "T4 → claude-headless" in shown
    pins = json.loads((root / ".tongchou" / "pin.json").read_text(encoding="utf-8"))
    assert pins["project"]["set_at"] and all(pin["set_at"] for pin in pins["tasks"].values())

    assert run(root, "unpin", "--task", "T3").returncode == 0
    shown = run(root, "pin").stdout
    assert "T3" not in shown and "T4" in shown and "本项目全部任务" in shown
    assert run(root, "unpin").returncode == 0
    shown = run(root, "pin").stdout
    assert "本项目全部任务" not in shown and "T4" in shown
    assert run(root, "pin", "sonnet").returncode == 0
    assert run(root, "unpin", "--all", "--task", "T4").returncode != 0
    assert run(root, "unpin", "--all").returncode == 0
    assert run(root, "pin").stdout.strip() == "当前点名：无"


def test_pin_alias_takes_precedence_and_unknown_reports_available_names(workspace):
    root, routing = workspace
    assert run(root, "pin", "GeMiNi").returncode == 0
    assert "本项目全部任务 → gemini-agent" in run(root, "pin").stdout
    unknown = run(root, "pin", "missing")
    assert unknown.returncode != 0 and "missing" in unknown.stderr
    assert all(name in unknown.stderr for name in (*routing["aliases"], *routing["workers"]))
    assert "本项目全部任务 → gemini-agent" in run(root, "pin").stdout


@pytest.mark.parametrize("command", ["pin", "unpin"])
def test_pin_commands_are_reserved_route_names(workspace, command):
    root, routing = workspace
    routing["pools"]["gemini"][command] = "codex"
    write_yaml(root / "routing.yaml", routing)
    result = run(root, "use")
    assert result.returncode != 0
    assert f"路由不能使用保留命令名：{command}" in result.stderr


def test_use_stats_and_doctor_display_project_and_task_pins(workspace):
    root, _ = workspace
    commands = [(('use',), 'dispatch.py'), (('stats',), 'dispatch.py'), ((), 'doctor.py')]
    for args, script in commands:
        assert "当前点名" not in run(root, *args, script=script).stdout
    assert run(root, "pin", "sonnet").returncode == 0
    assert run(root, "pin", "gemini", "--task", "T3").returncode == 0
    for args, script in commands:
        line, = [line for line in run(root, *args, script=script).stdout.splitlines()
                 if line.startswith("当前点名：")]
        assert "本项目全部任务 → claude-headless" in line and "T3 → gemini-agent" in line


def test_concurrent_pin_updates_keep_all_tasks(workspace):
    root, _ = workspace
    tasks = [f"T{i}" for i in range(8)]
    with ThreadPoolExecutor() as executor:
        results = list(executor.map(lambda task: run(root, "pin", "sonnet", "--task", task), tasks))
    assert all(result.returncode == 0 for result in results)
    shown = run(root, "pin").stdout
    assert all(f"{task} → claude-headless" in shown for task in tasks)


@pytest.mark.parametrize("target, extra, warns", [("write", [], True), ("look", [], False),
                                                  ("code", ["--plan-only"], False)])
def test_chat_pin_warns_for_writing_only_and_uses_explicit_timeout(
        workspace, monkeypatch, target, extra, warns):
    root, routing = workspace
    routing["providers"]["stub"] = {"key": "FAKE_PIN_CHAT_KEY", "base_url": "https://invalid.example"}
    routing["workers"]["chat-stub"] = {"kind": "chat", "provider": "stub", "model": "stub-model"}
    write_yaml(root / "routing.yaml", routing)
    assert run(root, "pin", "chat-stub").returncode == 0
    monkeypatch.setenv("FAKE_PIN_CHAT_KEY", "stub")
    # 在派活子进程替换 HTTP 库，避免测试进程缓存 common 的临时密钥路径。
    (root / "requests.py").write_text('''\
class RequestException(Exception):
    pass

class Timeout(RequestException):
    pass

class FakeResponse:
    status_code = 200

    def json(self):
        return {"choices": [{"message": {"content": "answer"}}]}

def post(url, *, json, timeout, headers):
    assert json["model"] == "stub-model" and timeout == 17
    return FakeResponse()
''', encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(root), prepend=os.pathsep)

    result = run(root, target, "--text", "work", "--timeout", "17", "--out", "result.md", *extra)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "点名：chat-stub（stub-model）"
    assert ("文本模型不会改文件，结果只是一份回答" in result.stdout) == warns
    assert (root / "result.md").read_text(encoding="utf-8") == "answer"
