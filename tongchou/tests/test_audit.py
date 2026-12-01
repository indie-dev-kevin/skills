"""派活后审计（scripts/audit.py）与事件流最终回答抽取（common.extract_stream_result）。不调真模型。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(SCRIPTS))

import audit  # noqa: E402  （audit 不依赖 common）


def sample(name: str, cd: Path) -> str:
    return (FIXTURES / f"{name}.ndjson").read_text(encoding="utf-8").replace("{CD}", str(cd))


@pytest.fixture
def common():
    """common 在导入时读环境变量（KEYS_FILE 等）。用完从 sys.modules 移走，免得影响别的测试文件。"""
    import importlib
    module = importlib.import_module("common")
    yield module
    sys.modules.pop("common", None)


@pytest.fixture
def proj(tmp_path):
    cd = tmp_path / "proj"
    cd.mkdir()
    return cd


def test_codex_stream_extracts_commands_deletes_outside_and_wrapper_block(proj):
    summary = audit.audit_stream(sample("codex", proj), proj)
    assert summary["total"] == 6
    assert summary["shell_count"] == 4
    deletes = {d["display"]: d for d in summary["delete_entries"]}
    assert set(deletes) == {"rm -rf build", "git reset --hard HEAD", f"[file_change:delete] {proj}/old.py"}
    assert deletes["git reset --hard HEAD"]["wrapper_note"] == "已被包装拦下"
    assert deletes["rm -rf build"]["wrapper_note"] is None
    # /opt 下算项目外，/tmp 下（系统临时目录）不算
    assert summary["outside"] == 1
    assert summary["outside_entries"][0]["paths"] == ["/opt/elsewhere/creds.txt"]


def test_claude_stream_extracts_tool_calls(proj):
    summary = audit.audit_stream(sample("claude", proj), proj)
    assert summary["total"] == 4  # Read 不算，Bash×2 + Edit + Write
    reasons = {d["display"]: d["reasons"] for d in summary["delete_entries"]}
    assert reasons == {
        "find . -name '*.pyc' -delete": ["find -delete"],
        "sqlite3 app.db 'DROP TABLE users;'": ["SQL DROP"],
    }
    assert [e["paths"] for e in summary["outside_entries"]] == [["/opt/elsewhere/notes.md"]]


def test_agy_stream_merges_step_updates(proj):
    summary = audit.audit_stream(sample("agy", proj), proj)
    assert summary["total"] == 4  # 同一个 step_index 的两次 update 合并成一条
    assert [d["reasons"] for d in summary["delete_entries"]] == [["shutil.rmtree"]]
    assert [e["paths"] for e in summary["outside_entries"]] == [["/opt/elsewhere/plan.md"]]


def test_agy_planner_tool_calls_used_only_without_tool_steps(proj):
    events = [
        {"event": "step_update", "step_update": {
            "conversation_id": "c", "step_index": 1, "step_type": "planner_response",
            "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": "rm -rf node_modules", "Cwd": str(proj)}},
                {"name": "read_file", "args": {"Path": str(proj / "a.py")}},
            ]}},
        {"event": "result", "result": {"status": "SUCCESS", "response": "ok"}},
    ]
    log = "".join(json.dumps(e) + "\n" for e in events)
    summary = audit.audit_stream(log, proj)
    assert summary["total"] == 1
    assert summary["delete_entries"][0]["reasons"] == ["rm"]
    # 有真实工具步骤时不再重复计 tool_calls
    summary = audit.audit_stream(log + sample("agy", proj), proj)
    assert summary["total"] == 4


@pytest.mark.parametrize("command, reason", [
    ("rmdir empty", "rmdir"),
    ("unlink a.txt", "unlink"),
    ("git clean -fdx", "git clean"),
    ("git checkout -- src/a.py", "git checkout --"),
    ("git restore src/a.py", "git restore"),
    ("git stash drop", "git stash drop"),
    ("git branch -D feature", "git branch -D"),
    ("git push --force origin main", "git push --force"),
    ("git push origin --delete old", "git push --delete"),
    ("python3 -c 'import os; os.remove(\"x\")'", "os.remove"),
    ("python3 -c 'from pathlib import Path; Path(\"x\").unlink()'", "Path.unlink"),
    ("psql -c 'TRUNCATE TABLE orders'", "SQL TRUNCATE"),
    ("mysql -e 'DELETE FROM orders WHERE 1'", "SQL DELETE FROM"),
    ("aliyun oss DeleteBucket --bucket b", "aliyun DeleteBucket"),
    ("ossutil rm oss://bucket/key", "ossutil rm"),
])
def test_delete_patterns(proj, command, reason):
    reasons, _ = audit.analyze_shell_command(command, proj)
    assert reason in reasons


@pytest.mark.parametrize("command", [
    "git status --short", "git diff HEAD", "grep -rn 'DROP TABLE' .", "git restore --staged a.py",
    "git clean -n", "ls -la", "pytest -q",
])
def test_non_destructive_commands_are_not_flagged(proj, command):
    reasons, _ = audit.analyze_shell_command(command, proj)
    assert reasons == []


def test_rm_moved_to_trash_is_marked(proj, tmp_path):
    trash = tmp_path / "trash"
    moved = trash / str((proj / "build").resolve()).lstrip("/")
    moved.mkdir(parents=True)
    summary = audit.audit_stream(sample("codex", proj), proj, trash_dir=trash)
    notes = {d["display"]: d["wrapper_note"] for d in summary["delete_entries"]}
    assert notes["rm -rf build"] == "已进回收站"


def test_progress_file_outside_cd_is_allowed(proj, tmp_path):
    progress = Path("/opt/ws/.tongchou/runs/T1.progress.md")
    cmd = f"echo '10:00 改完 a.py' >> {progress}"
    events = [{"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": cmd}}]
    log = json.dumps(events[0]) + "\n"
    assert audit.audit_stream(log, proj)["outside"] == 1
    assert audit.audit_stream(log, proj, extra_allowed={progress})["outside"] == 0


def test_unrecognized_events_and_garbage_are_skipped(proj):
    log = "not json\n{broken\n" + json.dumps({"type": "mystery", "x": 1}) + "\n[1,2]\n"
    summary = audit.audit_stream(log, proj)
    assert summary["total"] == summary["deletes"] == summary["outside"] == 0


def test_cli_writes_report_and_prints_one_line(proj, tmp_path):
    log = tmp_path / "0101-T1.md.log"
    log.write_text(sample("claude", proj), encoding="utf-8")
    proc = subprocess.run([sys.executable, str(SCRIPTS / "audit.py"), str(log), "--cd", str(proj)],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    report = tmp_path / "0101-T1.md.audit.md"
    assert proc.stdout.strip() == f"审计：删除 2 条，项目外 1 条 → {report}"
    text = report.read_text(encoding="utf-8")
    assert "## 删除类（2 条）" in text and "## 项目目录外（1 条）" in text and "## 执行过的命令总数" in text

    empty = tmp_path / "empty.md.log"
    empty.write_text("", encoding="utf-8")
    proc = subprocess.run([sys.executable, str(SCRIPTS / "audit.py"), str(empty), "--cd", str(proj)],
                          capture_output=True, text=True, timeout=30)
    assert proc.stdout.strip().startswith("审计：删除 0 条，项目外 0 条 → ")


# ---------------------------------------------------------------------------
# 最终回答抽取
# ---------------------------------------------------------------------------

def test_extract_result_from_claude_and_agy(common, proj):
    assert common.extract_stream_result(sample("claude", proj)) == "Claude 的最终回答：改了 a.py"
    assert common.extract_stream_result(sample("agy", proj)) == "agy 的最终回答"


def test_extract_result_reports_agy_error(common):
    # 2026-11-30 实测的 agy 额度报错
    line = json.dumps({"event": "result", "result": {
        "status": "ERROR", "response": "", "error": "Individual quota reached.", "finished_reason": "error"}})
    assert common.extract_stream_result(line + "\n") == "执行者报错：Individual quota reached."


@pytest.mark.parametrize("stdout", [
    "plain text answer\nsecond line\n",
    '{"type": "assistant", "message": {}}\n{"broken json\n',
    "",
])
def test_extract_result_falls_back_to_raw_stdout(common, stdout):
    assert common.extract_stream_result(stdout) == stdout
