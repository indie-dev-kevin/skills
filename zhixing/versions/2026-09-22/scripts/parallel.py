"""Parallel mode: impl in git worktrees by an external executor, verification serialized.

Scheduling is enabled only when doc/workflow.json has a "parallel" section.
Opted-in serial QA shares the Git and impact-scope helpers.

Ticket pipeline (field `stage` in state.tickets[T]; `status` keeps the legacy meaning):
  None          -> needs acceptance tests            (action item: write_tests)
  tests_locked  -> tests are red-first and hashed   (action item: dispatch)
  impl_running  -> executor is writing code         (occupies one impl slot)
  impl_ready    -> executor reported; waits verify  (action item: verify)
  merged        -> verified and merged; status=done
"""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path
import re
import subprocess

import _legacy_state as base
import workflow_contract as c

STAGES = (None, "tests_locked", "impl_running", "impl_ready", "merged")
START_AFTER = ("qa_passed", "merged")
CLOSED = ("qa_passed", "accepted", "risk_accepted")
SETTLED = ("done", "escalated")


def settings(cfg):
    p = cfg.get("parallel")
    if not p:
        return None
    t = cfg.get("tests") or {}
    return {"max_impl": p.get("max_impl", 1), "executor": p.get("executor", "codex"),
            "worktree_root": p.get("worktree_root", ".zhixing/wt"),
            "accept_root": t.get("accept_root", "qa/accept"),
            "regression_root": t.get("regression_root", "qa/regression"),
            "source_paths": list(cfg.get("source_paths") or [])}


def validate_config(cfg):
    p = cfg.get("parallel")
    if p is None:
        return
    c.require(isinstance(p, dict), "parallel 必须是 object")
    n = p.get("max_impl", 1)
    c.require(type(n) is int and 1 <= n <= 6, "parallel.max_impl 必须是 1–6 的整数")
    c.require(p.get("executor", "codex") in ("codex", "claude"), "parallel.executor 只能是 codex 或 claude")
    t = cfg.get("tests") or {}
    for key in ("accept_root", "regression_root"):
        value = t.get(key, "qa/accept" if key == "accept_root" else "qa/regression")
        c.require(isinstance(value, str) and value.strip() and not value.startswith("/"), f"tests.{key} 必须是项目内相对路径")
        for src in cfg.get("source_paths", []):
            c.require(not (value == src or value.startswith(src.rstrip("/") + "/")),
                      f"tests.{key} 不能放在 source_paths 里：验收测试不是被测源码")


def start_after(ws):
    import yaml
    data = yaml.safe_load((Path(ws) / "phase-plan.yaml").read_text(encoding="utf-8")) or {}
    out = {}
    for p in data.get("phases") or []:
        value = p.get("start_after", "qa_passed")
        c.require(value in START_AFTER, f"phase {p.get('id')} 的 start_after 只能是 qa_passed 或 merged")
        out[str(p["id"])] = value
    return out


def ticket_meta(state, *, check_exclusive=True):
    meta, errors = base.load_tickets(state["tickets_dir"])
    c.require(not errors, f"ticket 读取失败: {errors}")
    for tid, m in meta.items():
        fm = c.ticket_fm(m["path"])
        if check_exclusive:
            ex = fm.get("exclusive") or []
            c.require(isinstance(ex, list) and all(isinstance(x, str) and x for x in ex), f"{tid}.exclusive 必须是字符串列表")
            m["exclusive"] = ex
        m["accept"] = fm.get("accept") or []
    return meta


def conflicts(meta, a, b):
    if base._touches_conflict(meta[a]["touches"], meta[b]["touches"]):
        return "touches"
    if set(meta[a]["exclusive"]) & set(meta[b]["exclusive"]):
        return "exclusive"
    return None


def phase_closed(state, ph):
    return ph["status"] in CLOSED and all(
        v["status"] in SETTLED for v in state["tickets"].values() if v["phase"] == ph["id"])


def schedule(state, ws, cfg):
    """Return what can happen now. Pure function of state + files; never mutates."""
    s = settings(cfg)
    meta = ticket_meta(state)
    after = start_after(ws)
    ts = state["tickets"]
    phases = state["phases"]
    idx = next((i for i, p in enumerate(phases) if not phase_closed(state, p)), None)
    if idx is None:
        return None
    cur = phases[idx]
    cur_settled = all(v["status"] in SETTLED for v in ts.values() if v["phase"] == cur["id"])
    qa_busy = bool(cur.get("active_run")) or cur_settled
    writable = [cur["id"]]
    for j in range(idx + 1, len(phases)):
        earlier = {p["id"] for p in phases[:j]}
        if after.get(phases[j]["id"]) != "merged":
            break
        if not all(v["status"] in SETTLED for v in ts.values() if v["phase"] in earlier):
            break
        writable.append(phases[j]["id"])

    def stage(t):
        return ts[t].get("stage")

    running = sorted(t for t in ts if stage(t) == "impl_running")
    waiting = sorted(t for t in ts if stage(t) == "impl_ready")
    verify = [] if qa_busy else [t for t in waiting if ts[t]["phase"] == cur["id"]][:1]

    def ready(t):
        return (ts[t]["status"] in ("pending", "failed", "stale") and ts[t]["phase"] in writable
                and all(ts.get(d, {}).get("status") == "done" for d in meta[t]["depends_on"]))

    candidates = sorted((t for t in ts if t in meta and ready(t)),
                        key=lambda t: (writable.index(ts[t]["phase"]), len(meta[t]["depends_on"]), t))
    write_tests = [t for t in candidates if stage(t) is None]
    slots = s["max_impl"] - len(running)
    picked, deferred = [], []
    for t in (x for x in candidates if stage(x) == "tests_locked"):
        in_cur = ts[t]["phase"] == cur["id"]
        # Current-phase work is never blocked by look-ahead tickets that only wait for verify.
        holders = running + picked + [w for w in waiting if in_cur is False or ts[w]["phase"] == cur["id"]]
        clash = next(((h, conflicts(meta, t, h)) for h in holders if h != t and conflicts(meta, t, h)), None)
        if clash:
            deferred.append({"ticket": t, "conflict_with": clash[0], "reason": clash[1]})
        elif len(picked) >= slots:
            deferred.append({"ticket": t, "reason": "no_free_slot"})
        else:
            picked.append(t)
    item = lambda t: {"ticket": t, "phase": ts[t]["phase"], "prompt": meta[t]["path"],
                      "worktree": ts[t].get("worktree") or str(Path(s["worktree_root"]) / t),
                      "branch": ts[t].get("branch") or f"t/{t}", "retry": ts[t].get("fix_attempts", 0),
                      "accept_dir": str(Path(s["accept_root"]) / t)}
    return {"current_phase": cur["id"], "writable_phases": writable, "qa_busy": qa_busy,
            "running": running, "waiting_verify": waiting,
            "verify": [item(t) for t in verify], "dispatch": [item(t) for t in picked],
            "write_tests": [item(t) for t in write_tests], "deferred": deferred,
            "free_slots": max(0, slots - len(picked))}


def git(root, *args, check=True, strip=True):
    p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=strip)
    c.require(not check or p.returncode == 0, f"git {' '.join(args)} 失败: {os.fsdecode(p.stderr).strip()}")
    return p.stdout.strip() if strip else os.fsdecode(p.stdout)


def head(root):
    p = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None


def tests_hash(root, s, ticket):
    path = c.inside(Path(root), str(Path(s["accept_root"]) / ticket))
    c.require(path.is_dir() and any(f.is_file() for f in path.rglob("*")), f"缺验收测试目录或为空: {path}")
    return c.tree_hash(Path(root), [str(Path(s["accept_root"]) / ticket)])


def relative_glob(glob):
    glob = glob.strip()
    while glob.startswith("./"):
        glob = glob[2:]
    return glob


def fixed_prefix(glob):
    return re.split(r"[*?\[]", relative_glob(glob), maxsplit=1)[0]


def module_prefix(glob):
    directory, slash, _ = fixed_prefix(glob).rpartition("/")
    parts = directory.split("/")
    return directory + slash if len(parts) >= 2 and all(p not in ("", ".", "..") for p in parts) else ""


def same_module(path, globs):
    """A module is the fixed parent directory of a touches glob, at least two levels deep."""
    return any(prefix and path.startswith(prefix) for prefix in map(module_prefix, globs))


def touches_overlap(left, right):
    """For widen, also catch wildcards starting partway through a path segment."""
    if base._touches_conflict([left], [right]):
        return True
    left, right = relative_glob(left).lower(), relative_glob(right).lower()
    a, b = fixed_prefix(left), fixed_prefix(right)
    if a == left:
        return matches(left, [right], legacy=False)
    if b == right:
        return matches(right, [left], legacy=False)
    return a.startswith(b) or b.startswith(a)


def matches(path, globs, *, legacy=True):
    for g in globs or []:
        g = str(g).strip().lstrip("./") if legacy else relative_glob(str(g))
        if fnmatch.fnmatch(path, g) or (g.endswith("/**") and (path == g[:-3] or path.startswith(g[:-2]))):
            return True
    return False


def changed_files(root, base_sha, branch, *, exact_paths=False):
    mb = git(root, "merge-base", base_sha, branch)
    if exact_paths:
        # Both sides of a rename count; Git's quoted display paths are unsuitable for matching.
        out = git(root, "diff", "--name-only", "--no-renames", "-z", f"{mb}..{branch}", strip=False)
        return [path for path in out.split("\0") if path]
    out = git(root, "diff", "--name-only", f"{mb}..{branch}")
    return [x for x in out.splitlines() if x.strip()]


def under(path, root_dir):
    root_dir = root_dir.rstrip("/")
    return path == root_dir or path.startswith(root_dir + "/")


def dirty_sources(root, source_paths):
    paths = [c.inside(root, src).relative_to(root).as_posix() for src in source_paths]
    status = git(root, "--literal-pathspecs", "status", "--porcelain=v1", "-z", "--untracked-files=all",
                 "--no-renames", "--ignore-submodules=none", "--", *paths, strip=False)
    return sorted({record[3:] for record in status.split("\0") if record})


def recheck_scope(state, root, source_paths, since, *, include_worktree=False, full_dirty_sources=()):
    """Files changed since the last completed full round -> tickets whose touches cover them."""
    c.require(since, "上一轮没有记录 git_head，无法计算复测范围；跑 full")
    if include_worktree:
        # Serial builds can include staged, unstaged and new source files.
        source_paths = [str(c.inside(root, src).relative_to(root)) for src in source_paths]
        committed = git(root, "diff", "--name-only", "--no-renames", "-z", f"{since}..HEAD", strip=False)
        tracked = git(root, "--literal-pathspecs", "diff", "--name-only", "--no-renames", "-z", since, "--", *source_paths, strip=False)
        untracked = git(root, "--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--", *source_paths, strip=False)
        changed = {path for output in (committed, tracked, untracked) for path in output.split("\0") if path}
        files = sorted(changed.union(full_dirty_sources))
    else:
        files = [x for x in git(root, "diff", "--name-only", f"{since}..HEAD").splitlines() if x.strip()]
        source_paths = [src.strip("./") for src in source_paths]
    meta = ticket_meta(state, check_exclusive=not include_worktree)
    # Only product source matters; spec/doc changes are guarded separately by spec_hash.
    code = [f for f in files if any(under(f, src) for src in source_paths)]
    hit, orphan = set(), []
    for f in code:
        owners = [t for t, m in meta.items() if matches(f, m["touches"])]
        hit.update(owners)
        if not owners:
            orphan.append(f)
    c.require(not orphan, f"这些改动不属于任何 ticket 的 touches，影响范围算不出，必须跑 full: {orphan[:10]}")
    return files, sorted(hit), meta
