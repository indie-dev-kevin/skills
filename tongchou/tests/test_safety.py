from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SHIMS = ROOT / "shims"
REJECT_MSG = "tongchou：这个 git 操作会丢掉内容，已拒绝。需要的话写进报告，交给统筹做"


def init_git_repo(repo: Path, *, initial_commit: bool = True) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "tester@example.com"], check=True)
    if initial_commit:
        (repo / "README.md").write_text("hello\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return repo


def shim_env(trash: Path | None = None, **extra: str) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{SHIMS}{os.pathsep}{env.get('PATH', '')}"
    env["TONGCHOU_SHIM_DIR"] = str(SHIMS)
    if trash is None:
        env.pop("TONGCHOU_TRASH", None)
    else:
        env["TONGCHOU_TRASH"] = str(trash)
    env.pop("TONGCHOU_WORKDIR", None)
    env.update(extra)
    return env


# ---------------------------------------------------------------------------
# 1. shims/rm 测试
# ---------------------------------------------------------------------------

def test_rm_moves_to_trash_preserving_abs_path_and_duplicates(tmp_path):
    trash = tmp_path / ".tongchou" / "trash" / "T1-run"
    proj = tmp_path / "a" / "b"
    proj.mkdir(parents=True)
    f = proj / "c.txt"
    f.write_text("v1", encoding="utf-8")

    res = subprocess.run([str(SHIMS / "rm"), str(f)], env=shim_env(trash), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert not f.exists()
    trashed_first = trash / str(f.resolve()).lstrip("/")
    assert trashed_first.read_text(encoding="utf-8") == "v1"

    # 同名再次删除应加序号保留两份
    f.write_text("v2", encoding="utf-8")
    res2 = subprocess.run([str(SHIMS / "rm"), "-v", "--", str(f)], env=shim_env(trash), capture_output=True, text=True)
    assert res2.returncode == 0, res2.stderr
    assert str(f) in res2.stdout
    trashed_second = trashed_first.with_name("c.txt.1")
    assert trashed_first.read_text(encoding="utf-8") == "v1"
    assert trashed_second.read_text(encoding="utf-8") == "v2"


def test_rm_directory_flags_and_force_missing(tmp_path):
    trash = tmp_path / ".tongchou" / "trash" / "T2-run"
    missing = tmp_path / "does_not_exist.txt"

    # 无 -f 删除不存在文件：报错且非 0
    r_fail = subprocess.run([str(SHIMS / "rm"), str(missing)], env=shim_env(trash), capture_output=True, text=True)
    assert r_fail.returncode != 0
    assert "No such file or directory" in r_fail.stderr

    # 有 -f 删除不存在文件：静默成功
    r_ok = subprocess.run([str(SHIMS / "rm"), "-f", str(missing)], env=shim_env(trash), capture_output=True, text=True)
    assert r_ok.returncode == 0
    assert r_ok.stderr == ""
    assert r_ok.stdout == ""

    # 目录不带 -r/-d 报错；-d 空目录可移入回收站；-rf 非空目录可移入回收站
    empty_dir = tmp_path / "empty_d"
    empty_dir.mkdir()
    r_dir_err = subprocess.run([str(SHIMS / "rm"), str(empty_dir)], env=shim_env(trash), capture_output=True, text=True)
    assert r_dir_err.returncode != 0
    assert empty_dir.exists()

    r_dir_d = subprocess.run([str(SHIMS / "rm"), "-d", str(empty_dir)], env=shim_env(trash), capture_output=True, text=True)
    assert r_dir_d.returncode == 0, r_dir_d.stderr
    assert not empty_dir.exists()
    assert (trash / str(empty_dir.resolve()).lstrip("/")).is_dir()

    tree = tmp_path / "src"
    tree.mkdir()
    (tree / "main.py").write_text("print(1)\n", encoding="utf-8")
    r_rf = subprocess.run([str(SHIMS / "rm"), "-Rf", str(tree)], env=shim_env(trash), capture_output=True, text=True)
    assert r_rf.returncode == 0, r_rf.stderr
    assert not tree.exists()
    assert (trash / str((tree / "main.py").resolve()).lstrip("/")).read_text(encoding="utf-8") == "print(1)\n"


def test_rm_interactive_flag(tmp_path):
    trash = tmp_path / ".tongchou" / "trash" / "Ti"
    f = tmp_path / "keep_or_drop.txt"
    f.write_text("data", encoding="utf-8")

    r_no = subprocess.run(
        [str(SHIMS / "rm"), "-i", str(f)],
        input="n\n", env=shim_env(trash), capture_output=True, text=True,
    )
    assert r_no.returncode == 0
    assert f.exists()

    r_yes = subprocess.run(
        [str(SHIMS / "rm"), "-i", str(f)],
        input="y\n", env=shim_env(trash), capture_output=True, text=True,
    )
    assert r_yes.returncode == 0
    assert not f.exists()
    assert (trash / str(f.resolve()).lstrip("/")).exists()


def test_rm_direct_delete_in_temp_and_trash_and_passthrough_without_env(tmp_path):
    trash = tmp_path / ".tongchou" / "trash" / "T3-run"

    # 1) /tmp 下的文件直接真删，不进回收站
    with tempfile.NamedTemporaryFile(dir="/tmp", prefix="tongchou-rm-test-", delete=False) as tf:
        sys_tmp_file = Path(tf.name)
        tf.write(b"ephemeral")
    res_tmp = subprocess.run(
        [str(SHIMS / "rm"), str(sys_tmp_file)],
        env=shim_env(trash), capture_output=True, text=True,
    )
    assert res_tmp.returncode == 0, res_tmp.stderr
    assert not sys_tmp_file.exists()
    assert not trash.exists()

    # 2) 自定义 $TMPDIR 下的文件直接真删
    custom_tmp = tmp_path / "custom_tmpdir"
    custom_tmp.mkdir()
    custom_file = custom_tmp / "scratch.dat"
    custom_file.write_text("scratch", encoding="utf-8")
    res_custom = subprocess.run(
        [str(SHIMS / "rm"), str(custom_file)],
        env=shim_env(trash, TMPDIR=str(custom_tmp)), capture_output=True, text=True,
    )
    assert res_custom.returncode == 0, res_custom.stderr
    assert not custom_file.exists()
    assert not trash.exists()

    # 3) TONGCHOU_TRASH 内部文件直接真删（不套娃）
    inside_trash = trash / "old.txt"
    inside_trash.parent.mkdir(parents=True, exist_ok=True)
    inside_trash.write_text("old", encoding="utf-8")
    res_in_trash = subprocess.run(
        [str(SHIMS / "rm"), str(inside_trash)],
        env=shim_env(trash), capture_output=True, text=True,
    )
    assert res_in_trash.returncode == 0, res_in_trash.stderr
    assert not inside_trash.exists()
    assert list(trash.rglob("*")) == []

    # 4) 未设置 TONGCHOU_TRASH 时直通真 rm（即使没有设 TONGCHOU_SHIM_DIR 也不会死循环）
    direct_file = tmp_path / "direct.txt"
    direct_file.write_text("gone", encoding="utf-8")
    env_no_trash = dict(os.environ)
    env_no_trash["PATH"] = f"{SHIMS}{os.pathsep}{env_no_trash.get('PATH', '')}"
    env_no_trash.pop("TONGCHOU_TRASH", None)
    env_no_trash.pop("TONGCHOU_SHIM_DIR", None)
    res_pass = subprocess.run(
        [str(SHIMS / "rm"), str(direct_file)],
        env=env_no_trash, capture_output=True, text=True,
    )
    assert res_pass.returncode == 0, res_pass.stderr
    assert not direct_file.exists()


# ---------------------------------------------------------------------------
# 2. shims/git 测试
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("blocked_args", [
    ["clean", "-fd"],
    ["clean", "-f"],
    ["clean"],
    ["reset", "--hard"],
    ["reset", "--hard", "HEAD~1"],
    ["-C", ".", "reset", "--hard"],
    ["checkout", "--", "README.md"],
    ["checkout", "HEAD", "--", "README.md"],
    ["checkout", "."],
    ["checkout", "./src"],
    ["checkout", "-f"],
    ["checkout", "--force", "main"],
    ["restore", "README.md"],
    ["restore", "."],
    ["restore", "--worktree", "README.md"],
    ["restore", "-W", "README.md"],
    ["restore", "--staged", "--worktree", "README.md"],
    ["restore", "-SW", "README.md"],
    ["stash", "drop"],
    ["stash", "drop", "stash@{0}"],
    ["stash", "clear"],
    ["branch", "-D", "feat"],
    ["branch", "-d", "--force", "feat"],
    ["branch", "-df", "feat"],
    ["branch", "--delete", "--force", "feat"],
    ["push", "--force", "origin", "main"],
    ["push", "-f", "origin", "main"],
    ["push", "-uf", "origin", "main"],
    ["push", "--force-with-lease", "origin", "main"],
    ["push", "--force-with-lease=main:abc", "origin", "main"],
    ["push", "--delete", "origin", "feat"],
    ["push", "-d", "origin", "feat"],
    ["push", "origin", ":feat"],
    ["worktree", "remove", "--force", "../wt"],
    ["worktree", "remove", "../wt", "--force"],
])
def test_git_shim_blocks_destructive_commands(tmp_path, blocked_args):
    repo = init_git_repo(tmp_path / "repo")
    res = subprocess.run(
        [str(SHIMS / "git"), *blocked_args],
        cwd=repo, env=shim_env(tmp_path / "trash"), capture_output=True, text=True,
    )
    assert res.returncode == 1
    assert REJECT_MSG in res.stderr


def test_git_shim_allows_safe_commands_and_preserves_exit_code(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    repo = init_git_repo(tmp_path / "repo")
    env = shim_env(tmp_path / "trash")

    # status 放行
    st = subprocess.run([str(SHIMS / "git"), "status", "--short"], cwd=repo, env=env, capture_output=True, text=True)
    assert st.returncode == 0

    # clean -n / --dry-run 放行
    (repo / "untracked.tmp").write_text("x", encoding="utf-8")
    for flag in ("-n", "--dry-run"):
        cl = subprocess.run([str(SHIMS / "git"), "clean", flag, "-d"], cwd=repo, env=env, capture_output=True, text=True)
        assert cl.returncode == 0
    assert (repo / "untracked.tmp").exists()
    (repo / "untracked.tmp").unlink()

    # reset --merge / --keep / 默认 放行
    for reset_flag in ("--merge", "--keep"):
        rs = subprocess.run([str(SHIMS / "git"), "reset", reset_flag, "HEAD"], cwd=repo, env=env, capture_output=True, text=True)
        assert rs.returncode == 0, rs.stderr

    # restore --staged 放行
    (repo / "README.md").write_text("edited\n", encoding="utf-8")
    subprocess.run([str(SHIMS / "git"), "add", "README.md"], cwd=repo, env=env, check=True)
    rst = subprocess.run([str(SHIMS / "git"), "restore", "--staged", "README.md"], cwd=repo, env=env, capture_output=True, text=True)
    assert rst.returncode == 0, rst.stderr
    assert (repo / "README.md").read_text(encoding="utf-8") == "edited\n"

    # commit 放行
    subprocess.run([str(SHIMS / "git"), "add", "README.md"], cwd=repo, env=env, check=True)
    cm = subprocess.run([str(SHIMS / "git"), "commit", "-m", "second"], cwd=repo, env=env, capture_output=True, text=True)
    assert cm.returncode == 0, cm.stderr

    # 无内容可提交时 commit 返回非 0 退出码原样保留（且不含拒绝文案）
    cm_empty = subprocess.run([str(SHIMS / "git"), "commit", "-m", "empty"], cwd=repo, env=env, capture_output=True, text=True)
    assert cm_empty.returncode == 1
    assert REJECT_MSG not in cm_empty.stderr

    # checkout -b / branch -d 放行
    co = subprocess.run([str(SHIMS / "git"), "checkout", "-b", "temp-br"], cwd=repo, env=env, capture_output=True, text=True)
    assert co.returncode == 0, co.stderr
    subprocess.run([str(SHIMS / "git"), "checkout", "-"], cwd=repo, env=env, check=True, capture_output=True)
    bd = subprocess.run([str(SHIMS / "git"), "branch", "-d", "temp-br"], cwd=repo, env=env, capture_output=True, text=True)
    assert bd.returncode == 0, bd.stderr

    # push 不带 force 放行
    branch = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run([str(SHIMS / "git"), "remote", "add", "origin", str(remote)], cwd=repo, env=env, check=True)
    ps = subprocess.run([str(SHIMS / "git"), "push", "-u", "origin", branch], cwd=repo, env=env, capture_output=True, text=True)
    assert ps.returncode == 0, ps.stderr

    # 非 git 目录下运行 git status 原样返回 128
    non_repo = tmp_path / "not_a_repo"
    non_repo.mkdir()
    bad = subprocess.run([str(SHIMS / "git"), "status"], cwd=non_repo, env=env, capture_output=True, text=True)
    assert bad.returncode == 128
    assert REJECT_MSG not in bad.stderr


# ---------------------------------------------------------------------------
# 3. 派活前留底、备份、回收站超期清理、restore 与端到端测试
# ---------------------------------------------------------------------------

FAKE_EXEC = r"""
import json
import os
import subprocess
import sys
from pathlib import Path

name = Path(sys.argv[0]).name
args = sys.argv[1:]
if name == "codex":
    assert "exec" in args and "--skip-git-repo-check" in args and "-p" in args
    out = Path(args[args.index("-o") + 1])
    cd = Path(args[args.index("-C") + 1])
    prompt = args[-1]
else:
    out = None
    cd = Path.cwd()
    prompt = sys.stdin.read() if name == "claude" else args[-1]

env_dump = Path(os.environ["FAKE_ENV_DUMP"])
env_dump.write_text(json.dumps({
    "PATH": os.environ.get("PATH", ""),
    "TONGCHOU_TRASH": os.environ.get("TONGCHOU_TRASH"),
    "TONGCHOU_SHIM_DIR": os.environ.get("TONGCHOU_SHIM_DIR"),
}), encoding="utf-8")

shell_cmd = os.environ.get("FAKE_SHELL_CMD", "")
shell_info = {}
if shell_cmd:
    proc = subprocess.run(["/bin/sh", "-c", shell_cmd], cwd=cd, capture_output=True, text=True)
    shell_info = {"rc": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    (env_dump.parent / "shell_result.json").write_text(json.dumps(shell_info), encoding="utf-8")

msg = f"done by {name}"
if out:
    out.write_text(msg, encoding="utf-8")
else:
    print(msg)
"""


@pytest.fixture
def env_setup(tmp_path, monkeypatch):
    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    for tool in ("codex", "claude", "agy"):
        exe = bin_dir / tool
        exe.write_text(f"#!{sys.executable}\n{FAKE_EXEC}", encoding="utf-8")
        exe.chmod(0o755)

    routing = {
        "providers": {
            "mockprov": {"base_url": "http://127.0.0.1:9", "key": "MOCK_KEY"},
        },
        "workers": {
            "codex": {"kind": "codex", "family": "openai", "profile": "operator", "status": "verified"},
            "claude-headless": {"kind": "cli", "cmd": ["claude", "-p"], "family": "anthropic", "status": "approved"},
            "mock-chat": {"kind": "chat", "provider": "mockprov", "model": "mock-1", "family": "alibaba", "status": "approved"},
        },
        "routes": {
            "default": {"worker": "codex"},
            "code": {"worker": "codex"},
        },
        "pools": {
            "codex": {"default": {"worker": "codex"}, "code": {"worker": "codex"}},
        },
    }
    routing_path = tmp_path / "routing.yaml"
    routing_path.write_text(yaml.safe_dump(routing), encoding="utf-8")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("TONGCHOU_ROUTING", str(routing_path))
    monkeypatch.setenv("TONGCHOU_KEYS_FILE", str(tmp_path / "keys.env"))
    monkeypatch.setenv("TONGCHOU_POOL_FILE", str(tmp_path / "pool"))
    monkeypatch.delenv("TONGCHOU_POOL", raising=False)
    monkeypatch.setenv("FAKE_ENV_DUMP", str(tmp_path / "env_dump.json"))
    monkeypatch.delenv("FAKE_SHELL_CMD", raising=False)
    return tmp_path


def run_dispatch(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "dispatch.py"), *map(str, args)],
        cwd=cwd, capture_output=True, text=True, timeout=15,
    )


def read_ledger(repo: Path) -> list[dict]:
    path = repo / ".tongchou" / "ledger.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_snapshot_preserves_index_head_worktree_and_backs_up_ignored_excluding_node_modules(env_setup):
    repo = init_git_repo(env_setup / "proj")
    (repo / ".gitignore").write_text(".env\nsecrets/\nnode_modules/\n.venv/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add gitignore"], check=True)

    # 准备 staged、unstaged、untracked、ignored、node_modules
    (repo / "staged.txt").write_text("staged-v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "staged.txt"], check=True)
    (repo / "README.md").write_text("unstaged-edit\n", encoding="utf-8")
    (repo / "untracked.py").write_text("x = 1\n", encoding="utf-8")
    (repo / ".env").write_text("API_SECRET=42\n", encoding="utf-8")
    (repo / "secrets").mkdir()
    (repo / "secrets" / "cert.pem").write_text("CERTDATA\n", encoding="utf-8")
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "node_modules" / "pkg" / "index.js").write_text("module.exports = {}\n", encoding="utf-8")
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "activate").write_text("# venv\n", encoding="utf-8")

    head_before = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    index_bytes_before = (repo / ".git" / "index").read_bytes()
    status_before = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--", ".", ":(exclude).tongchou"], capture_output=True, text=True, check=True).stdout

    res = run_dispatch(repo, "code", "--text", "noop", "--task", "T10")
    assert res.returncode == 0, res.stderr
    assert "restore T10" in res.stdout

    # 真正的 index、HEAD、工作区丝毫未动
    head_after = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert head_after == head_before
    assert (repo / ".git" / "index").read_bytes() == index_bytes_before
    status_after = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--", ".", ":(exclude).tongchou"], capture_output=True, text=True, check=True).stdout
    assert status_after == status_before

    # 账本记录与环境变量验证
    row = read_ledger(repo)[-1]
    assert row["snapshot_ref"].startswith("refs/tongchou/T10-")
    assert row["backup"] and Path(row["backup"]).is_file()
    assert row["trash"].endswith(row["snapshot_ref"].removeprefix("refs/tongchou/"))

    env_info = json.loads((env_setup / "env_dump.json").read_text(encoding="utf-8"))
    assert env_info["PATH"].split(os.pathsep)[0] == str(SHIMS.resolve())
    assert env_info["TONGCHOU_SHIM_DIR"] == str(SHIMS.resolve())
    assert env_info["TONGCHOU_TRASH"] == row["trash"]

    # 快照树里包含 tracked(unstaged 内容)、staged、untracked
    readme_snap = subprocess.run(["git", "-C", str(repo), "show", f"{row['snapshot_ref']}:README.md"], capture_output=True, text=True, check=True).stdout
    untracked_snap = subprocess.run(["git", "-C", str(repo), "show", f"{row['snapshot_ref']}:untracked.py"], capture_output=True, text=True, check=True).stdout
    assert readme_snap == "unstaged-edit\n"
    assert untracked_snap == "x = 1\n"

    # 备份压缩包里包含 .env 和 secrets/cert.pem，排除 node_modules 和 .venv
    with tarfile.open(row["backup"], "r:gz") as tf:
        names = set(tf.getnames())
    assert names == {".env", "secrets/cert.pem"}


def test_snapshot_works_on_unborn_repo_and_no_snapshot_flag(env_setup):
    repo = init_git_repo(env_setup / "unborn", initial_commit=False)
    (repo / "draft.txt").write_text("before-first-commit\n", encoding="utf-8")

    res = run_dispatch(repo, "code", "--text", "noop", "--task", "T-unborn")
    assert res.returncode == 0, res.stderr
    row = read_ledger(repo)[-1]
    assert row["snapshot_ref"].startswith("refs/tongchou/T-unborn-")
    # 仓库依然没有 HEAD 提交
    head_check = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"], capture_output=True)
    assert head_check.returncode != 0
    snap_content = subprocess.run(["git", "-C", str(repo), "show", f"{row['snapshot_ref']}:draft.txt"], capture_output=True, text=True, check=True).stdout
    assert snap_content == "before-first-commit\n"

    # --no-snapshot 关闭留底
    res_nosnap = run_dispatch(repo, "code", "--text", "noop", "--task", "T-nosnap", "--no-snapshot")
    assert res_nosnap.returncode == 0, res_nosnap.stderr
    row_nosnap = read_ledger(repo)[-1]
    assert row_nosnap["snapshot_ref"] is None
    assert row_nosnap["backup"] is None
    assert row_nosnap["trash"] is not None


def test_end_to_end_rm_git_reject_dry_run_and_restore_with_undo(env_setup, monkeypatch):
    """完整复现验收场景：假执行者跑 rm -rf src && git reset --hard，再 dry-run 与 restore。"""
    repo = init_git_repo(env_setup / "e2e_repo")
    (repo / ".gitignore").write_text(".env\nnode_modules/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def main():\n    return 'ok'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial src"], check=True)

    # 派活前还有未跟踪文件和被忽略的 .env
    (repo / "notes.md").write_text("local notes\n", encoding="utf-8")
    (repo / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "keep.js").write_text("cached", encoding="utf-8")

    # 假执行者搞破坏：删 src、改 README 和 .env、新建垃圾文件、跑 git reset --hard
    monkeypatch.setenv(
        "FAKE_SHELL_CMD",
        "rm -rf src && echo broken > README.md && rm -f .env && echo junk > rogue.txt && git reset --hard",
    )
    res = run_dispatch(repo, "code", "--text", "break things", "--task", "T-bad")
    assert res.returncode == 0, res.stderr

    # 1) 验证 git reset --hard 被拒绝，且 src 与 .env 都进了本次回收站
    shell_res = json.loads((env_setup / "shell_result.json").read_text(encoding="utf-8"))
    assert shell_res["rc"] == 1
    assert REJECT_MSG in shell_res["stderr"]

    row = read_ledger(repo)[-1]
    trash_dir = Path(row["trash"])
    assert not (repo / "src").exists()
    assert (trash_dir / str((repo / "src" / "app.py").resolve()).lstrip("/")).is_file()
    assert (trash_dir / str((repo / ".env").resolve()).lstrip("/")).is_file()
    assert (repo / "README.md").read_text(encoding="utf-8") == "broken\n"
    assert (repo / "rogue.txt").exists()

    # 2) --dry-run 只列出变化，不修改任何文件
    dry = run_dispatch(repo, "restore", "T-bad", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "src/app.py" in dry.stdout
    assert "README.md" in dry.stdout
    assert ".env" in dry.stdout
    assert "rogue.txt" in dry.stdout
    assert not (repo / "src").exists()
    assert (repo / "rogue.txt").exists()
    assert len(read_ledger(repo)) == 1

    # 3) 正式 restore：恢复 tracked + untracked + ignored，新文件进回收站，node_modules 不动
    restored = run_dispatch(repo, "restore", "T-bad")
    assert restored.returncode == 0, restored.stderr
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "def main():\n    return 'ok'\n"
    assert (repo / "README.md").read_text(encoding="utf-8") == "hello\n"
    assert (repo / "notes.md").read_text(encoding="utf-8") == "local notes\n"
    assert (repo / ".env").read_text(encoding="utf-8") == "TOKEN=secret\n"
    assert (repo / "node_modules" / "keep.js").read_text(encoding="utf-8") == "cached"
    assert not (repo / "rogue.txt").exists()

    # rogue.txt 不是真删，而是进了 restore 的回收站
    restore_row = read_ledger(repo)[-1]
    assert restore_row["type"] == "restore"
    assert restore_row["task"] == "restore-T-bad"
    rogue_in_trash = Path(restore_row["trash"]) / str((repo / "rogue.txt").resolve()).lstrip("/")
    assert rogue_in_trash.read_text(encoding="utf-8") == "junk\n"

    # 4) 恢复本身也能撤销（restore restore-T-bad）
    undo = run_dispatch(repo, "restore", "restore-T-bad")
    assert undo.returncode == 0, undo.stderr
    assert not (repo / "src").exists()
    assert (repo / "README.md").read_text(encoding="utf-8") == "broken\n"
    assert (repo / "rogue.txt").read_text(encoding="utf-8") == "junk\n"


def test_nongit_directory_backup_and_restore(env_setup, monkeypatch):
    plain = env_setup / "plain_project"
    plain.mkdir()
    (plain / "hello.txt").write_text("original\n", encoding="utf-8")
    (plain / "node_modules").mkdir()
    (plain / "node_modules" / "dep.js").write_text("dep", encoding="utf-8")

    monkeypatch.setenv("FAKE_SHELL_CMD", "echo changed > hello.txt && echo extra > added.txt")
    res = run_dispatch(plain, "code", "--text", "edit plain", "--task", "T-plain")
    assert res.returncode == 0, res.stderr
    row = read_ledger(plain)[-1]
    assert row["snapshot_ref"] is None
    assert row["backup"] and Path(row["backup"]).is_file()
    assert (plain / "hello.txt").read_text(encoding="utf-8") == "changed\n"
    assert (plain / "added.txt").exists()

    restored = run_dispatch(plain, "restore", "T-plain")
    assert restored.returncode == 0, restored.stderr
    assert (plain / "hello.txt").read_text(encoding="utf-8") == "original\n"
    assert not (plain / "added.txt").exists()
    assert (plain / "node_modules" / "dep.js").read_text(encoding="utf-8") == "dep"


def test_oversized_ignored_file_writes_manifest_and_warns(env_setup):
    repo = init_git_repo(env_setup / "big_ignored")
    (repo / ".gitignore").write_text("*.bin\n.env\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "gi"], check=True)

    (repo / ".env").write_text("SMALL=1\n", encoding="utf-8")
    big = repo / "huge.bin"
    big.write_bytes(b"0" * (5 * 1024 * 1024 + 10))

    res = run_dispatch(repo, "code", "--text", "noop", "--task", "T-big")
    assert res.returncode == 0, res.stderr
    assert "警告" in res.stderr and "5MB" in res.stderr
    row = read_ledger(repo)[-1]
    # 小文件仍正常备份，超大文件只记清单
    with tarfile.open(row["backup"], "r:gz") as tf:
        assert set(tf.getnames()) == {".env"}
    manifests = list((repo / ".tongchou" / "backup").glob("T-big-*.manifest.txt"))
    assert len(manifests) == 1
    assert "huge.bin" in manifests[0].read_text(encoding="utf-8")


def test_old_trash_cleaned_after_14_days_and_restore_is_reserved_subcommand(env_setup):
    proj = env_setup / "cleanup_proj"
    old_dir = proj / ".tongchou" / "trash" / "old-task"
    fresh_dir = proj / ".tongchou" / "trash" / "fresh-task"
    old_dir.mkdir(parents=True)
    fresh_dir.mkdir(parents=True)
    (old_dir / "a.txt").write_text("old", encoding="utf-8")
    (fresh_dir / "b.txt").write_text("fresh", encoding="utf-8")
    fifteen_days_ago = time.time() - 15 * 86400
    os.utime(old_dir, (fifteen_days_ago, fifteen_days_ago))

    res = run_dispatch(proj, "stats", "--ws", str(proj))
    assert res.returncode == 0, res.stderr
    assert not old_dir.exists()
    assert fresh_dir.exists()

    # restore 作为保留子命令，不能被当成路由名
    bad_routing = yaml.safe_load((env_setup / "routing.yaml").read_text(encoding="utf-8"))
    bad_routing["routes"]["restore"] = "codex"
    (env_setup / "routing.yaml").write_text(yaml.safe_dump(bad_routing), encoding="utf-8")
    bad = run_dispatch(proj, "code", "--text", "x")
    assert bad.returncode != 0
    assert "restore" in bad.stderr


def test_chat_worker_is_unaffected_by_shims_and_snapshot(env_setup, monkeypatch):
    import sys as _sys
    sys.path.insert(0, str(SCRIPTS))
    import dispatch as dispatch_mod
    import common as common_mod

    proj = init_git_repo(env_setup / "chat_proj")
    (env_setup / "keys.env").write_text("MOCK_KEY=sk-test\n", encoding="utf-8")

    class FakeResp:
        status_code = 200
        text = ""
        def json(self):
            return {
                "model": "mock-1",
                "choices": [{"message": {"content": "chat reply"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            }

    monkeypatch.setattr(dispatch_mod.requests, "post", lambda *a, **kw: FakeResp())
    monkeypatch.chdir(proj)
    parser = dispatch_mod.dispatch_parser()
    args = parser.parse_args(["mock-chat", "--text", "hello", "--task", "T-chat"])
    rc = dispatch_mod.dispatch(args, common_mod.load_routing())
    assert rc == 0
    row = read_ledger(proj)[-1]
    assert row["snapshot_ref"] is None
    assert row["backup"] is None
    assert row["trash"] is None
    refs = subprocess.run(["git", "-C", str(proj), "for-each-ref", "refs/tongchou"], capture_output=True, text=True).stdout
    assert refs.strip() == ""


def test_restore_picks_latest_snapshot_of_same_task_and_cli_worker_gets_shims(env_setup, monkeypatch):
    repo = init_git_repo(env_setup / "multi_proj")

    # 第一次派 T-multi（README 为 hello）
    assert run_dispatch(repo, "code", "--text", "round1", "--task", "T-multi").returncode == 0

    # 统筹确认第一轮改动后，工作区变为 round2-base，再派第二次 T-multi（用 cli 执行者 claude-headless）
    (repo / "README.md").write_text("round2-base\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_SHELL_CMD", "rm -f README.md && git clean -fd")
    res2 = run_dispatch(repo, "claude-headless", "--text", "round2", "--task", "T-multi")
    assert res2.returncode == 0, res2.stderr

    # 验证 cli 执行者同样挂了 shims（README 进回收站，git clean -fd 被拒）
    shell_res = json.loads((env_setup / "shell_result.json").read_text(encoding="utf-8"))
    assert shell_res["rc"] == 1
    assert REJECT_MSG in shell_res["stderr"]
    assert not (repo / "README.md").exists()

    # restore T-multi 应恢复到第二次派活前的 round2-base，而不是第一次的 hello
    restored = run_dispatch(repo, "restore", "T-multi")
    assert restored.returncode == 0, restored.stderr
    assert (repo / "README.md").read_text(encoding="utf-8") == "round2-base\n"


def test_ignored_files_exceeding_50mb_total_writes_manifest_only(env_setup):
    repo = init_git_repo(env_setup / "total_50mb")
    (repo / ".gitignore").write_text("*.dat\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "gi"], check=True)

    chunk = b"x" * (4800 * 1024)  # ~4.68MB <= 5MB
    for idx in range(12):  # 12 * 4.68MB > 50MB
        (repo / f"part_{idx:02d}.dat").write_bytes(chunk)

    res = run_dispatch(repo, "code", "--text", "noop", "--task", "T-50m")
    assert res.returncode == 0, res.stderr
    assert "50MB" in res.stderr
    row = read_ledger(repo)[-1]
    assert row["backup"] is None
    manifests = list((repo / ".tongchou" / "backup").glob("T-50m-*.manifest.txt"))
    assert len(manifests) == 1
    assert "part_00.dat" in manifests[0].read_text(encoding="utf-8")



# ---------------------------------------------------------------------------
# T10b 返工：.tongchou 写进 .gitignore 时留底；留底失败时中止派活
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("pattern", [".tongchou", ".tongchou/", "/.tongchou/*"])
def test_snapshot_works_when_tongchou_is_gitignored(env_setup, pattern):
    repo = init_git_repo(env_setup / "ignored")
    (repo / ".gitignore").write_text(f"{pattern}\n.env\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "ignore ws"], check=True)
    (repo / ".tongchou" / "runs").mkdir(parents=True)
    (repo / ".tongchou" / "plan.md").write_text("plan\n", encoding="utf-8")
    (repo / "new.txt").write_text("untracked\n", encoding="utf-8")
    (repo / ".env").write_text("K=1\n", encoding="utf-8")

    res = run_dispatch(repo, "code", "--text", "noop", "--task", "TG")
    assert res.returncode == 0, res.stderr
    assert "Traceback" not in res.stderr
    row = read_ledger(repo)[-1]
    assert row["ok"] and row["snapshot_ref"].startswith("refs/tongchou/TG-")
    files = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "--name-only", row["snapshot_ref"]],
                           capture_output=True, text=True, check=True).stdout.split()
    assert "new.txt" in files and not any(f.startswith(".tongchou") for f in files)
    with tarfile.open(row["backup"], "r:gz") as tf:
        assert set(tf.getnames()) == {".env"}


def test_snapshot_failure_aborts_dispatch_without_starting_worker(env_setup):
    repo = init_git_repo(env_setup / "broken")
    (repo / "change.txt").write_text("needs a new blob\n", encoding="utf-8")
    objects = repo / ".git" / "objects"
    dirs = [objects, *(p for p in objects.rglob("*") if p.is_dir())]
    for d in dirs:
        d.chmod(0o555)  # 写不进新对象 → 留底失败
    try:
        res = run_dispatch(repo, "code", "--text", "noop", "--task", "TF")
    finally:
        for d in dirs:
            d.chmod(0o755)
    assert res.returncode != 0
    assert "留底失败" in res.stderr and "--no-snapshot" in res.stderr
    assert "Traceback" not in res.stderr
    assert not (env_setup / "env_dump.json").exists()  # 执行者没有启动
    ledger = repo / ".tongchou" / "ledger.jsonl"
    assert not ledger.exists() or not [r for r in read_ledger(repo) if r.get("type") == "dispatch"]
