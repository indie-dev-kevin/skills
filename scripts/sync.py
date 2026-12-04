#!/usr/bin/env python3
"""把本机在用的 Skill 同步成公开版：白名单导出 → 规则改写 → 三方合并 → 隐私检查。

私有源（本机正在用的 Skill）一个字都不改；公开版是它的脱敏副本，允许手改。
每次导出把「改写后的源」存成基线，下次源头再改时，用 git merge-file 把
「基线 → 新源」的变化合进公开版，公开版里手改过的地方会保留，两边改了同一处就留冲突标记。

文件：
  publish.yaml        （进仓库）公开哪些 Skill，每个 Skill 不公开哪些文件（exclude）、
                      哪些文件只人工整理不自动合并（manual）
  .sync.local.yaml    （不进仓库）源目录、改写规则、含私词的排除规则
  .sync/base/<skill>/ （不进仓库）上次导出的基线

用法：
  python3 scripts/sync.py                     # 同步 publish.yaml 里全部 Skill
  python3 scripts/sync.py xuqiu zhixing       # 只同步这几个
  python3 scripts/sync.py --dry-run           # 只打印会怎么改
  python3 scripts/sync.py --bootstrap-rev <git 提交> tongchou
      # 公开版已存在但还没有基线时：用源仓库某次提交的内容生成基线（不改公开版）

.sync.local.yaml 例子：
  source: ~/my-config/skills
  exclude: ["**/*客户名*"]
  rewrite:
    - ["~/my-config/skills/", "~/.claude/skills/"]
    - ["\\\\bAlice\\\\b", "用户"]      # 正则，按顺序替换

退出码：0 完成；1 有冲突或需要人工看的文件，或隐私检查没过。
"""
from __future__ import annotations

import argparse
import difflib
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / ".sync" / "base"
ALWAYS_EXCLUDE = ["**/__pycache__/**", "**/.pytest_cache/**", "**/*.pyc", "**/.DS_Store"]


def load_config() -> tuple[dict, dict]:
    publish = yaml.safe_load((ROOT / "publish.yaml").read_text(encoding="utf-8")) or {}
    local_file = ROOT / ".sync.local.yaml"
    if not local_file.is_file():
        sys.exit("缺少 .sync.local.yaml（本机源目录和改写规则），见 scripts/sync.py 开头的例子")
    local = yaml.safe_load(local_file.read_text(encoding="utf-8")) or {}
    if not local.get("source"):
        sys.exit(".sync.local.yaml 缺少 source")
    return publish, local


def match(rel: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch("/" + rel, "*/" + pat.lstrip("*/")):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(rel, pat[3:]):
            return True
    return False


def source_files(src: Path, excludes: list[str]) -> list[str]:
    out = []
    for path in sorted(src.rglob("*")):
        if path.is_file() or (path.is_symlink() and path.exists()):
            rel = path.relative_to(src).as_posix()
            if not match(rel, excludes):
                out.append(rel)
    return out


class Rewriter:
    def __init__(self, rules: list[list[str]]):
        self.rules = [(re.compile(old), new) for old, new in rules]

    def __call__(self, data: bytes) -> bytes:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return data
        for rx, new in self.rules:
            text = rx.sub(new, text)
        return text.encode("utf-8")


def merge(pub: bytes, base: bytes, new: bytes) -> tuple[bytes, bool]:
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, data in (("public", pub), ("base", base), ("new", new)):
            p = Path(tmp) / name
            p.write_bytes(data)
            paths.append(str(p))
        r = subprocess.run(
            ["git", "merge-file", "-p", "-L", "公开版", "-L", "基线", "-L", "源头新版", *paths],
            capture_output=True,
        )
        if r.returncode < 0 or r.returncode > 127:
            sys.exit(f"git merge-file 失败：{r.stderr.decode(errors='replace')}")
        return r.stdout, r.returncode != 0


def sync_skill(name: str, spec: dict, local: dict, rewrite: Rewriter, dry: bool) -> list[str]:
    src = Path(os.path.expanduser(local["source"])) / name
    if not src.is_dir():
        return [f"{name}: 源目录不存在 {src}"]
    excludes = ALWAYS_EXCLUDE + list(spec.get("exclude") or []) + list(local.get("exclude") or [])
    pub_dir, base_dir = ROOT / name, BASE / name
    problems: list[str] = []
    new_base: dict[str, bytes] = {}

    def write(rel: str, data: bytes, note: str) -> None:
        print(f"  {note:6} {name}/{rel}")
        if not dry:
            target = pub_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            mode = (src / rel).stat().st_mode
            if mode & 0o111:
                target.chmod(target.stat().st_mode | 0o111)

    manual = list(spec.get("manual") or [])
    for rel in source_files(src, excludes):
        new = rewrite((src / rel).read_bytes())
        new_base[rel] = new
        pub_path, base_path = pub_dir / rel, base_dir / rel
        base = base_path.read_bytes() if base_path.is_file() else None
        if match(rel, manual) and pub_path.is_file():
            # 公开版是人工整理的（个人记录提炼成通用条目），不自动合并，只把源头的变化存成 diff
            if base is not None and new != base:
                diff = "".join(difflib.unified_diff(
                    base.decode("utf-8", "replace").splitlines(keepends=True),
                    new.decode("utf-8", "replace").splitlines(keepends=True),
                    f"上次导出/{rel}", f"源头新版/{rel}",
                )).encode("utf-8")
                pending = ROOT / ".sync" / "pending" / name / (rel + ".diff")
                if not dry:
                    pending.parent.mkdir(parents=True, exist_ok=True)
                    pending.write_bytes(diff)
                problems.append(f"{name}/{rel}: 人工整理的文件，源头有新内容，看 {pending.relative_to(ROOT)} 再手动提炼")
            continue
        if not pub_path.is_file():
            if base is not None:
                print(f"  跳过   {name}/{rel}（公开版删掉了它；要恢复就删掉基线里的同名文件）")
            else:
                write(rel, new, "新增")
            continue
        pub = pub_path.read_bytes()
        if pub == new:
            continue
        if base is None:
            problems.append(f"{name}/{rel}: 没有基线，公开版和源头不同，保留公开版。先用 --bootstrap-rev 建基线")
            continue
        if pub == base:
            write(rel, new, "更新")
        elif new == base:
            continue  # 只有公开版手改过
        else:
            merged, conflict = merge(pub, base, new)
            write(rel, merged, "冲突" if conflict else "合并")
            if conflict:
                problems.append(f"{name}/{rel}: 合并冲突，搜 <<<<<<< 手动解决")

    if base_dir.is_dir():
        for path in sorted(base_dir.rglob("*")):
            rel = path.relative_to(base_dir).as_posix()
            if not path.is_file() or rel in new_base:
                continue
            pub_path = pub_dir / rel
            if pub_path.is_file() and pub_path.read_bytes() == path.read_bytes():
                print(f"  删除   {name}/{rel}（源头删了或改成不公开）")
                if not dry:
                    pub_path.unlink()
            elif pub_path.is_file():
                problems.append(f"{name}/{rel}: 源头删了，但公开版手改过，留给人决定")

    if not dry:
        if base_dir.exists():
            shutil.rmtree(base_dir)
        for rel, data in new_base.items():
            p = base_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
    return problems


def bootstrap(names: list[str], rev: str, publish: dict, local: dict, rewrite: Rewriter) -> None:
    src_root = Path(os.path.expanduser(local["source"])).resolve()
    top = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=src_root,
                              capture_output=True, text=True, check=True).stdout.strip())
    for name in names:
        spec = publish["skills"][name] or {}
        excludes = ALWAYS_EXCLUDE + list(spec.get("exclude") or []) + list(local.get("exclude") or [])
        prefix = (src_root / name).relative_to(top).as_posix()
        listing = subprocess.run(["git", "ls-tree", "-r", "--name-only", rev, "--", prefix], cwd=top,
                                 capture_output=True, text=True, check=True).stdout.split()
        base_dir = BASE / name
        if base_dir.exists():
            shutil.rmtree(base_dir)
        count = 0
        for path in listing:
            rel = path[len(prefix) + 1:]
            if match(rel, excludes):
                continue
            data = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=top, capture_output=True,
                                  check=True).stdout
            target = base_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(rewrite(data))
            count += 1
        print(f"{name}: 用 {rev} 建了基线，{count} 个文件")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("skills", nargs="*")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--bootstrap-rev")
    args = ap.parse_args()

    publish, local = load_config()
    rewrite = Rewriter(local.get("rewrite") or [])
    all_skills = publish.get("skills") or {}
    names = args.skills or list(all_skills)
    unknown = [n for n in names if n not in all_skills]
    if unknown:
        sys.exit(f"publish.yaml 里没有：{', '.join(unknown)}")

    if args.bootstrap_rev:
        bootstrap(names, args.bootstrap_rev, publish, local, rewrite)
        return 0

    problems: list[str] = []
    for name in names:
        print(f"== {name}")
        problems += sync_skill(name, all_skills[name] or {}, local, rewrite, args.dry_run)

    if problems:
        print("\n需要人工处理：")
        for p in problems:
            print(f"  - {p}")
    if args.dry_run:
        return 1 if problems else 0
    print("\n隐私检查：")
    check = subprocess.run([sys.executable, str(ROOT / "scripts" / "check-private.py")], cwd=ROOT)
    return 1 if problems or check.returncode else 0


if __name__ == "__main__":
    raise SystemExit(main())
