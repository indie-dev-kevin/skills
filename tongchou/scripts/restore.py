#!/usr/bin/env python3
"""派活前留底（git 临时 index 快照 + 被忽略文件/非 git 目录备份）、回收站清理与一键恢复。"""
from __future__ import annotations

import argparse
import errno
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

TRASH_RETENTION_SECONDS = 14 * 86400
MAX_IGNORED_FILE_BYTES = 5 * 1024 * 1024
MAX_IGNORED_TOTAL_BYTES = 50 * 1024 * 1024
MAX_NONGIT_TOTAL_BYTES = 200 * 1024 * 1024

EXCLUDED_DIRS = {
    "node_modules", ".venv", "venv", "dist", "build", ".next",
    "__pycache__", ".pytest_cache", ".tongchou", "target", ".gradle",
}


def real_git() -> str:
    """查找系统真实 git，跳过 shims/ 目录，避免内部调用被包装拦截。"""
    shim_dir = common.SHIMS_DIR.resolve()
    skip = {shim_dir}
    env_shim = os.environ.get("TONGCHOU_SHIM_DIR")
    if env_shim:
        try:
            skip.add(Path(env_shim).expanduser().resolve())
        except OSError:
            pass
    for part in os.environ.get("PATH", "").split(os.pathsep):
        if not part:
            continue
        try:
            resolved = Path(part).expanduser().resolve()
        except OSError:
            continue
        if resolved in skip:
            continue
        cand = Path(part) / "git"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return "/usr/bin/git"


def cleanup_old_trash(ws: Path, *, max_age_seconds: float = TRASH_RETENTION_SECONDS) -> None:
    """清理 .tongchou/trash/ 下超过 14 天的子目录（真删）。目录不存在时不创建。"""
    trash_root = ws / "trash"
    if not trash_root.is_dir():
        return
    cutoff = time.time() - max_age_seconds
    try:
        entries = list(trash_root.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            mtime = entry.lstat().st_mtime
        except OSError:
            continue
        if mtime < cutoff:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)


def sanitize_label(label: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", label.strip()).strip("._-")
    return cleaned or "task"


def git_toplevel(cd: Path) -> Path | None:
    if not cd.is_dir():
        return None
    proc = subprocess.run(
        [real_git(), "-C", str(cd), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return Path(proc.stdout.strip()).resolve()


def ref_exists(git_root: Path, ref: str) -> bool:
    proc = subprocess.run(
        [real_git(), "-C", str(git_root), "rev-parse", "--verify", "--quiet", ref],
        capture_output=True, text=True,
    )
    return proc.returncode == 0


def make_run_tag(ws: Path, label: str, git_root: Path | None) -> str:
    base = f"{sanitize_label(label)}-{time.strftime('%Y%m%d-%H%M%S')}"
    tag = base
    seq = 2
    while (
        (ws / "trash" / tag).exists()
        or (ws / "backup" / f"{tag}.tar.gz").exists()
        or (ws / "backup" / f"{tag}.manifest.txt").exists()
        or (git_root is not None and ref_exists(git_root, f"refs/tongchou/{tag}"))
    ):
        tag = f"{base}-{seq}"
        seq += 1
    return tag


def prepare_agy_shims(ws: Path, cd: Path) -> Path:
    """把包装放到 agy 沙箱可见的工作区内。"""
    shim_root = ws if cd.is_relative_to(ws.parent) else cd / common.WS_DIRNAME
    shim_dir = shim_root / "shims"
    shim_root.mkdir(exist_ok=True)
    shim_dir.mkdir(exist_ok=True)
    # 同项目的派活可能并行，逐个原子替换，保证执行者读到完整的文件。
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=shim_dir) as staging:
        for source in common.SHIMS_DIR.iterdir():
            if source.is_file():
                copy = Path(staging) / source.name
                shutil.copy2(source, copy)
                copy.replace(shim_dir / source.name)
    return shim_dir


def build_worker_env(ws: Path, cd: Path, trash_dir: Path, *,
                     shim_dir: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    bundled_shims = str(common.SHIMS_DIR.resolve())
    shim_str = str(shim_dir.resolve()) if shim_dir is not None else bundled_shims
    orig_path = env.get("PATH", "")
    if shim_dir is not None:
        inherited_shims = {bundled_shims, shim_str, env.get("TONGCHOU_SHIM_DIR")}
        orig_path = os.pathsep.join(part for part in orig_path.split(os.pathsep)
                                    if part not in inherited_shims)
    env["PATH"] = f"{shim_str}{os.pathsep}{orig_path}" if orig_path else shim_str
    env["TONGCHOU_SHIM_DIR"] = shim_str
    env["TONGCHOU_TRASH"] = str(trash_dir)
    workdirs = list(dict.fromkeys([str(ws.parent.resolve()), str(cd.resolve())]))
    env["TONGCHOU_WORKDIR"] = os.pathsep.join(workdirs)
    return env


def _ws_candidates(git_root: Path, ws: Path) -> list[str]:
    candidates = [".tongchou"]
    try:
        rel = ws.resolve().relative_to(git_root).as_posix()
        if rel and rel not in candidates:
            candidates.append(rel)
    except ValueError:
        pass
    return candidates


def _ws_exclude_specs(git_root: Path, ws: Path) -> list[str]:
    return [f":(exclude){c}" for c in _ws_candidates(git_root, ws)]


def _git_add_exclude_specs(git_bin: str, git_root: Path, ws: Path) -> list[str]:
    specs: list[str] = []
    for cand in _ws_candidates(git_root, ws):
        ci = subprocess.run(
            [git_bin, "-C", str(git_root), "check-ignore", "-q", "--no-index", "--", cand],
            capture_output=True, text=True,
        )
        if ci.returncode != 0:
            specs.append(f":(exclude){cand}")
    return specs


def snapshot_git_repo(git_root: Path, ws: Path, tag: str) -> str:
    git_bin = real_git()
    head_proc = subprocess.run(
        [git_bin, "-C", str(git_root), "rev-parse", "--verify", "--quiet", "HEAD"],
        capture_output=True, text=True,
    )
    head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else None
    ws_cands = _ws_candidates(git_root, ws)

    with tempfile.TemporaryDirectory(prefix="tongchou-idx-") as tmp_dir:
        temp_index = Path(tmp_dir) / "index"
        env = {**os.environ, "GIT_INDEX_FILE": str(temp_index)}
        if head_sha:
            subprocess.run(
                [git_bin, "-C", str(git_root), "read-tree", "HEAD"],
                env=env, check=True, capture_output=True, text=True,
            )
        add_cmd = [
            git_bin, "-c", "core.safecrlf=false", "-C", str(git_root),
            "add", "-A", "--", ".", *_git_add_exclude_specs(git_bin, git_root, ws),
        ]
        subprocess.run(add_cmd, env=env, check=True, capture_output=True, text=True)
        subprocess.run(
            [git_bin, "-C", str(git_root), "rm", "--cached", "-r", "-q", "--ignore-unmatch", "--", *ws_cands],
            env=env, check=True, capture_output=True, text=True,
        )
        tree_proc = subprocess.run(
            [git_bin, "-C", str(git_root), "write-tree"],
            env=env, check=True, capture_output=True, text=True,
        )
        tree_sha = tree_proc.stdout.strip()

    commit_cmd = [
        git_bin, "-c", "user.name=tongchou", "-c", "user.email=tongchou@local",
        "-C", str(git_root), "commit-tree", tree_sha,
    ]
    if head_sha:
        commit_cmd += ["-p", head_sha]
    commit_cmd += ["-m", f"tongchou snapshot {tag}"]
    commit_proc = subprocess.run(commit_cmd, check=True, capture_output=True, text=True)
    commit_sha = commit_proc.stdout.strip()

    ref = f"refs/tongchou/{tag}"
    subprocess.run(
        [git_bin, "-C", str(git_root), "update-ref", ref, commit_sha],
        check=True, capture_output=True, text=True,
    )
    return ref


def _has_excluded_part(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    return any(p in EXCLUDED_DIRS or p == ".git" for p in parts)


def _is_within(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root)
    except ValueError:
        return False


def _item_size(path: Path) -> int:
    st = path.lstat()
    if path.is_symlink():
        return len(os.readlink(path).encode("utf-8", errors="surrogateescape"))
    return st.st_size


def _collect_dir_files(base_root: Path, start_dir: Path, ws_resolved: Path) -> list[tuple[str, Path, int]]:
    collected: list[tuple[str, Path, int]] = []
    for dirpath, dirnames, filenames in os.walk(start_dir, followlinks=False):
        dp = Path(dirpath)
        if _is_within(dp.resolve(), ws_resolved):
            dirnames[:] = []
            continue
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in EXCLUDED_DIRS or d == ".git":
                continue
            sub = dp / d
            if _is_within(sub, ws_resolved):
                continue
            if sub.is_symlink():
                try:
                    rel = sub.relative_to(base_root).as_posix()
                    collected.append((rel, sub, _item_size(sub)))
                except OSError:
                    pass
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fn in sorted(filenames):
            if fn == ".git":
                continue
            fp = dp / fn
            if _is_within(fp, ws_resolved):
                continue
            try:
                rel = fp.relative_to(base_root).as_posix()
                collected.append((rel, fp, _item_size(fp)))
            except OSError:
                continue
    return collected


def _write_tar(tar_path: Path, items: list[tuple[str, Path, int]], *, empty_dirs: list[tuple[str, Path]] | None = None) -> None:
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w:gz") as tf:
        for rel, dir_path in (empty_dirs or []):
            try:
                tf.add(dir_path, arcname=rel, recursive=False)
            except FileNotFoundError:
                continue
        for rel, full_path, _ in items:
            try:
                tf.add(full_path, arcname=rel, recursive=False)
            except FileNotFoundError:
                continue


def backup_git_ignored(ws: Path, git_root: Path, tag: str) -> str | None:
    proc = subprocess.run(
        [
            real_git(), "-C", str(git_root), "ls-files", "-z",
            "--others", "--ignored", "--exclude-standard", "--directory",
        ],
        capture_output=True, text=True, check=True,
    )
    if not proc.stdout:
        return None

    ws_resolved = ws.resolve()
    seen: dict[str, tuple[str, Path, int]] = {}
    for raw in proc.stdout.split("\0"):
        if not raw:
            continue
        rel = raw.rstrip("/")
        if not rel or _has_excluded_part(rel):
            continue
        full = git_root / rel
        if not os.path.lexists(full) or _is_within(full, ws_resolved):
            continue
        if full.is_dir() and not full.is_symlink():
            for item in _collect_dir_files(git_root, full, ws_resolved):
                seen[item[0]] = item
        else:
            try:
                seen[rel] = (rel, full, _item_size(full))
            except OSError:
                continue

    if not seen:
        return None

    items = [seen[k] for k in sorted(seen)]
    oversize = [(rel, p, sz) for rel, p, sz in items if not p.is_symlink() and sz > MAX_IGNORED_FILE_BYTES]
    eligible = [(rel, p, sz) for rel, p, sz in items if p.is_symlink() or sz <= MAX_IGNORED_FILE_BYTES]
    eligible_total = sum(sz for _, _, sz in eligible)

    backup_dir = ws / "backup"
    if eligible_total > MAX_IGNORED_TOTAL_BYTES:
        backup_dir.mkdir(parents=True, exist_ok=True)
        manifest = backup_dir / f"{tag}.manifest.txt"
        manifest.write_text(
            "".join(f"{sz}\t{rel}\n" for rel, _, sz in items),
            encoding="utf-8",
        )
        print(
            f"警告：被 git 忽略的文件总量 {eligible_total / 1048576:.1f}MB 超过 50MB，仅记录清单：{manifest}",
            file=sys.stderr,
        )
        return None

    if oversize:
        backup_dir.mkdir(parents=True, exist_ok=True)
        manifest = backup_dir / f"{tag}.manifest.txt"
        manifest.write_text(
            "".join(f"{sz}\t{rel}\n" for rel, _, sz in oversize),
            encoding="utf-8",
        )
        print(
            f"警告：{len(oversize)} 个被 git 忽略的文件超过 5MB 未打包，清单：{manifest}",
            file=sys.stderr,
        )

    if not eligible:
        return None

    tar_path = backup_dir / f"{tag}.tar.gz"
    _write_tar(tar_path, eligible)
    return str(tar_path)


def backup_nongit_dir(ws: Path, cd: Path, tag: str) -> str | None:
    if not cd.is_dir():
        return None
    ws_resolved = ws.resolve()
    items = _collect_dir_files(cd, cd, ws_resolved)
    empty_dirs: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(cd, followlinks=False):
        dp = Path(dirpath)
        if _is_within(dp.resolve(), ws_resolved):
            dirnames[:] = []
            continue
        dirnames[:] = [
            d for d in sorted(dirnames)
            if d not in EXCLUDED_DIRS and d != ".git"
            and not _is_within(dp / d, ws_resolved)
            and not (dp / d).is_symlink()
        ]
        if dp != cd and not dirnames and not filenames:
            try:
                empty_dirs.append((dp.relative_to(cd).as_posix(), dp))
            except ValueError:
                pass

    total = sum(sz for _, _, sz in items)
    if total > MAX_NONGIT_TOTAL_BYTES:
        print(
            f"警告：工作目录不在 git 仓库且总大小 {total / 1048576:.1f}MB 超过 200MB，跳过留底备份",
            file=sys.stderr,
        )
        return None

    tar_path = ws / "backup" / f"{tag}.tar.gz"
    _write_tar(tar_path, items, empty_dirs=empty_dirs)
    return str(tar_path)


def _format_snapshot_error(err: BaseException) -> str:
    if isinstance(err, subprocess.CalledProcessError):
        detail = (err.stderr or err.stdout or "").strip()
        if detail:
            return detail
    return str(err)


def create_snapshot(ws: Path, cd: Path, label: str, *, skip_snapshot: bool = False) -> dict:
    """创建留底快照与回收站路径配置。返回 dict(tag, snapshot_ref, backup, trash)。"""
    try:
        git_root = git_toplevel(cd)
        tag = make_run_tag(ws, label, git_root)
        trash_dir = ws / "trash" / tag
        if skip_snapshot:
            return dict(tag=tag, snapshot_ref=None, backup=None, trash=str(trash_dir))

        if not cd.is_dir():
            raise OSError(f"工作目录不存在：{cd}")

        if git_root is not None:
            snapshot_ref = snapshot_git_repo(git_root, ws, tag)
            backup = backup_git_ignored(ws, git_root, tag)
            return dict(tag=tag, snapshot_ref=snapshot_ref, backup=backup, trash=str(trash_dir))

        backup = backup_nongit_dir(ws, cd, tag)
        return dict(tag=tag, snapshot_ref=None, backup=backup, trash=str(trash_dir))
    except (subprocess.SubprocessError, OSError, tarfile.TarError) as err:
        raise SystemExit(
            f"派活前留底失败：{_format_snapshot_error(err)}\n"
            "已中止本次派活（不能在未留底的情况下启动执行者；如确认跳过留底可加 --no-snapshot）"
        ) from None


def move_path_to_trash(src: Path, trash_dir: Path) -> Path:
    abs_src = Path(os.path.abspath(src))
    dest = trash_dir / str(abs_src).lstrip("/")
    if os.path.lexists(dest):
        idx = 1
        while True:
            cand = dest.with_name(f"{dest.name}.{idx}")
            if not os.path.lexists(cand):
                dest = cand
                break
            idx += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(abs_src, dest)
    except OSError as err:
        if err.errno != errno.EXDEV:
            raise
        if abs_src.is_symlink():
            os.symlink(os.readlink(abs_src), dest)
            os.unlink(abs_src)
        elif abs_src.is_dir():
            shutil.copytree(abs_src, dest, symlinks=True)
            shutil.rmtree(abs_src)
        else:
            shutil.copy2(abs_src, dest, follow_symlinks=False)
            os.unlink(abs_src)
    return dest


def _prune_empty_parents(path: Path, stop_root: Path) -> None:
    cur = path.parent
    stop = stop_root.resolve()
    while cur != stop and _is_within(cur, stop):
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _git_blob_sha(path: Path) -> str:
    h = hashlib.sha1()
    size = path.stat().st_size
    h.update(f"blob {size}\0".encode())
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _matches_git_entry(git_root: Path, rel: str, mode: str, sha: str) -> bool:
    full = git_root / rel
    if not os.path.lexists(full):
        return False
    if mode == "120000":
        if not full.is_symlink():
            return False
        expected = subprocess.run(
            [real_git(), "-C", str(git_root), "cat-file", "blob", sha],
            capture_output=True, check=True,
        ).stdout
        actual = os.readlink(full).encode("utf-8", errors="surrogateescape")
        return actual == expected
    if mode in ("100644", "100755"):
        if full.is_symlink() or full.is_dir():
            return False
        is_exec = bool(full.stat().st_mode & 0o111)
        if is_exec != (mode == "100755"):
            return False
        return _git_blob_sha(full) == sha
    return True


def _read_snapshot_tree(git_root: Path, snapshot_ref: str, ws: Path) -> dict[str, tuple[str, str]]:
    proc = subprocess.run(
        [real_git(), "-C", str(git_root), "ls-tree", "-r", "-z", snapshot_ref],
        capture_output=True, text=True, check=True,
    )
    ws_resolved = ws.resolve()
    entries: dict[str, tuple[str, str]] = {}
    for record in proc.stdout.split("\0"):
        if not record:
            continue
        meta, _, rel = record.partition("\t")
        if not rel or rel == ".tongchou" or rel.startswith(".tongchou/"):
            continue
        if _is_within(git_root / rel, ws_resolved):
            continue
        parts = meta.split()
        if len(parts) >= 3:
            entries[rel] = (parts[0], parts[2])
    return entries


def _safe_tar_rel(name: str) -> str | None:
    if not name or name.startswith("/"):
        return None
    norm = Path(os.path.normpath(name)).as_posix()
    if not norm or norm == "." or norm == ".." or norm.startswith("../") or "/../" in f"/{norm}/":
        return None
    return norm


def _tar_differs(base_root: Path, tar_path: Path | None) -> tuple[set[str], list[str]]:
    """返回 (tar 内所有路径集合, 需要从 tar 恢复的路径列表)。"""
    if not tar_path or not tar_path.is_file():
        return set(), []
    all_paths: set[str] = set()
    changed: list[str] = []
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            rel = _safe_tar_rel(member.name)
            if not rel:
                continue
            all_paths.add(rel)
            full = base_root / rel
            if member.isdir():
                if not full.is_dir() or full.is_symlink():
                    changed.append(rel)
                continue
            if member.issym():
                if not full.is_symlink() or os.readlink(full) != member.linkname:
                    changed.append(rel)
                continue
            if member.isfile():
                if not full.is_file() or full.is_symlink():
                    changed.append(rel)
                    continue
                st = full.stat()
                if st.st_size != member.size or bool(st.st_mode & 0o111) != bool(member.mode & 0o111):
                    changed.append(rel)
                    continue
                src_f = tf.extractfile(member)
                if src_f is None:
                    continue
                h_tar = hashlib.sha256()
                while chunk := src_f.read(65536):
                    h_tar.update(chunk)
                h_disk = hashlib.sha256()
                with full.open("rb") as df:
                    while chunk := df.read(65536):
                        h_disk.update(chunk)
                if h_tar.digest() != h_disk.digest():
                    changed.append(rel)
    return all_paths, changed


def _extract_selected_tar(base_root: Path, tar_path: Path, selected: set[str], trash_dir: Path) -> None:
    if not selected or not tar_path.is_file():
        return
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            rel = _safe_tar_rel(member.name)
            if not rel or rel not in selected:
                continue
            dest = base_root / rel
            if member.isdir():
                if os.path.lexists(dest) and (dest.is_symlink() or not dest.is_dir()):
                    move_path_to_trash(dest, trash_dir)
                dest.mkdir(parents=True, exist_ok=True)
                continue
            # 确保父路径上没有同名普通文件阻挡目录创建
            for parent in reversed(list(dest.relative_to(base_root).parents)[:-1]):
                p_full = base_root / parent
                if os.path.lexists(p_full) and (p_full.is_symlink() or not p_full.is_dir()):
                    move_path_to_trash(p_full, trash_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(dest):
                if dest.is_dir() and not dest.is_symlink():
                    move_path_to_trash(dest, trash_dir)
                else:
                    dest.unlink()
            if member.issym():
                os.symlink(member.linkname, dest)
            elif member.isfile():
                src_f = tf.extractfile(member)
                if src_f is not None:
                    with dest.open("wb") as out_f:
                        shutil.copyfileobj(src_f, out_f)
                    os.chmod(dest, member.mode & 0o777)


def find_snapshot_row(ws: Path, task: str) -> dict | None:
    for row in reversed(common.read_ledger(ws)):
        if row.get("type", "dispatch") not in ("dispatch", "restore"):
            continue
        if row.get("task") != task and row.get("snapshot_tag") != task:
            continue
        if row.get("snapshot_ref") or row.get("backup"):
            return row
    return None


def _unstage_trashed_files(git_root: Path, rel_paths: list[str]) -> None:
    if not rel_paths:
        return
    git_bin = real_git()
    head_ok = ref_exists(git_root, "HEAD")
    if head_ok:
        head_tree = subprocess.run(
            [git_bin, "-C", str(git_root), "ls-tree", "-r", "--name-only", "-z", "HEAD"],
            capture_output=True, text=True,
        )
        in_head = set(head_tree.stdout.split("\0")) if head_tree.returncode == 0 else set()
        only_staged = [p for p in rel_paths if p not in in_head]
        if only_staged:
            subprocess.run(
                [git_bin, "-C", str(git_root), "rm", "--cached", "-q", "--ignore-unmatch", "--", *only_staged],
                capture_output=True, text=True,
            )
    else:
        subprocess.run(
            [git_bin, "-C", str(git_root), "rm", "--cached", "-q", "--ignore-unmatch", "--", *rel_paths],
            capture_output=True, text=True,
        )


def restore_task(ws: Path, task: str, *, dry_run: bool = False) -> int:
    row = find_snapshot_row(ws, task)
    if row is None:
        raise SystemExit(f"账本中没有找到任务 {task} 的留底记录")

    cd = Path(row.get("cd") or ws.parent).expanduser().resolve()
    snapshot_ref = row.get("snapshot_ref")
    backup_path = Path(row["backup"]) if row.get("backup") else None

    if snapshot_ref:
        git_root = git_toplevel(cd)
        if git_root is None:
            raise SystemExit(f"目录 {cd} 当前不在 git 仓库中，无法按 {snapshot_ref} 恢复")
        if not ref_exists(git_root, f"{snapshot_ref}^{{tree}}"):
            raise SystemExit(f"找不到留底 git 引用：{snapshot_ref}")

        snap_files = _read_snapshot_tree(git_root, snapshot_ref, ws)
        cur_proc = subprocess.run(
            [
                real_git(), "-C", str(git_root), "ls-files", "-z",
                "--cached", "--others", "--exclude-standard",
                "--", ".", *_ws_exclude_specs(git_root, ws),
            ],
            capture_output=True, text=True, check=True,
        )
        ws_resolved = ws.resolve()
        cur_on_disk = sorted({
            rel for rel in cur_proc.stdout.split("\0")
            if rel and os.path.lexists(git_root / rel) and not _is_within(git_root / rel, ws_resolved)
        })

        _, backup_changed = _tar_differs(git_root, backup_path)
        to_trash = [rel for rel in cur_on_disk if rel not in snap_files]
        to_restore_git = sorted(
            rel for rel, (mode, sha) in snap_files.items()
            if not _matches_git_entry(git_root, rel, mode, sha)
        )

        if dry_run:
            for rel in to_restore_git:
                print(f"恢复: {rel}")
            for rel in backup_changed:
                print(f"恢复(忽略文件): {rel}")
            for rel in to_trash:
                print(f"移入回收站: {rel}")
            if not (to_restore_git or backup_changed or to_trash):
                print("工作区与留底一致，无需恢复")
            return 0

        undo_task = f"restore-{task}"
        pre = create_snapshot(ws, cd, undo_task)
        restore_trash = Path(pre["trash"])
        common.record(
            ws, type="restore", task=undo_task, restored_from=task, cd=str(cd),
            snapshot_tag=pre["tag"], snapshot_ref=pre["snapshot_ref"],
            backup=pre["backup"], trash=pre["trash"],
        )

        for rel in to_trash:
            full = git_root / rel
            if os.path.lexists(full):
                move_path_to_trash(full, restore_trash)
                _prune_empty_parents(full, git_root)
        _unstage_trashed_files(git_root, to_trash)

        if to_restore_git:
            for rel in to_restore_git:
                full = git_root / rel
                # 清理路径上可能阻挡文件写回的冲突目录/符号链接
                for parent in reversed(list(Path(rel).parents)[:-1]):
                    p_full = git_root / parent
                    if os.path.lexists(p_full) and (p_full.is_symlink() or not p_full.is_dir()):
                        move_path_to_trash(p_full, restore_trash)
                if os.path.lexists(full) and (full.is_dir() and not full.is_symlink()):
                    move_path_to_trash(full, restore_trash)
            with tempfile.TemporaryDirectory(prefix="tongchou-restore-") as tmp_dir:
                temp_index = Path(tmp_dir) / "index"
                env = {**os.environ, "GIT_INDEX_FILE": str(temp_index)}
                subprocess.run(
                    [real_git(), "-C", str(git_root), "read-tree", snapshot_ref],
                    env=env, check=True, capture_output=True, text=True,
                )
                payload = ("\0".join(to_restore_git) + "\0").encode("utf-8", errors="surrogateescape")
                subprocess.run(
                    [real_git(), "-C", str(git_root), "checkout-index", "-f", "--stdin", "-z"],
                    input=payload, env=env, check=True, capture_output=True,
                )

        if backup_path and backup_changed:
            _extract_selected_tar(git_root, backup_path, set(backup_changed), restore_trash)

        restored_count = len(to_restore_git) + len(backup_changed)
        print(
            f"已恢复任务 {task}（恢复 {restored_count} 项，新文件移入回收站 {len(to_trash)} 项）。"
            f"如需撤销本次恢复：dispatch.py restore {undo_task}"
        )
        return 0

    # 非 git 目录恢复
    if not backup_path or not backup_path.is_file():
        raise SystemExit(f"找不到任务 {task} 的备份文件：{backup_path}")

    ws_resolved = ws.resolve()
    tar_all, backup_changed = _tar_differs(cd, backup_path)
    cur_items = [rel for rel, _, _ in _collect_dir_files(cd, cd, ws_resolved)]
    to_trash = [rel for rel in cur_items if rel not in tar_all]

    if dry_run:
        for rel in backup_changed:
            print(f"恢复: {rel}")
        for rel in to_trash:
            print(f"移入回收站: {rel}")
        if not (backup_changed or to_trash):
            print("工作区与留底一致，无需恢复")
        return 0

    undo_task = f"restore-{task}"
    pre = create_snapshot(ws, cd, undo_task)
    restore_trash = Path(pre["trash"])
    common.record(
        ws, type="restore", task=undo_task, restored_from=task, cd=str(cd),
        snapshot_tag=pre["tag"], snapshot_ref=pre["snapshot_ref"],
        backup=pre["backup"], trash=pre["trash"],
    )

    for rel in to_trash:
        full = cd / rel
        if os.path.lexists(full):
            move_path_to_trash(full, restore_trash)
            _prune_empty_parents(full, cd)

    if backup_changed:
        _extract_selected_tar(cd, backup_path, set(backup_changed), restore_trash)

    print(
        f"已恢复任务 {task}（恢复 {len(backup_changed)} 项，新文件移入回收站 {len(to_trash)} 项）。"
        f"如需撤销本次恢复：dispatch.py restore {undo_task}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="恢复指定任务最近一次派活前的留底状态")
    ap.add_argument("task", help="任务号")
    ap.add_argument("--dry-run", action="store_true", help="只列出将要变化的文件，不实际修改")
    ap.add_argument("--ws", help="项目根或 .tongchou 目录")
    a = ap.parse_args(argv)
    ws = common.ws_dir(a.ws)
    cleanup_old_trash(ws)
    return restore_task(ws, a.task, dry_run=a.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
