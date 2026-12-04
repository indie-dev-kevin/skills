#!/usr/bin/env python3
"""doc_lint.py —— 现状检查：不管需求怎么改、维护多久，doc/ 里读到的都是"现在的样子"。

实战项目一期维护半年后的教训（2026-11-25 盘点）：
  - 蓝图正文停在上线前，顶上叠了 114 段「as-built 校准」补丁，读一个模块要倒着拼十几段；
  - 规则写着"不改历史正文、只在顶上补校准"，补丁说好下次吸收，一次也没吸收（doc/ 其实在 git 里）；
  - 口径散在 7 种带日期的来源里，靠一张"谁更新"的裁决表判断；
  - 53 条待拍板按 fallback 做了，没有登记日期，没人再问过；
  - 二期另开 doc-phase2/，口径用另一套机制（REQ 的 decided_*），和一期的决策账并存；
  - doc/ 5.2G，其中绝大部分是测试截图、一次性脚本、日报，现状文件被淹没。

本脚本把"现状只有一份"变成可检查的规则。每批变更收尾跑一次，全绿才算这批做完。

    doc_lint.py [--root <项目根>] [--json]

检查（E = 错误，退出码 1；W = 警告，不拦）：
  E1 现状文件里有补丁层（as-built 校准 等）—— 直接改正文，历史靠 git 和决策账
  E2 doc/ 不在项目自己的 git 仓库里 —— 直接改正文的前提是能查历史
  E3 已拍板但没回写现状（decisions.py closing 非空）
  E4 决策账校验不过（decisions.py check）
  W1 待拍板等了 ≥30 天或没有登记日期
  W2 一个项目有多套现状（doc-phase*/ 目录、REQ 上的 decided_* 字段）
  W3 doc/ 里混着过程记录（大文件、脚本、日报目录）
  W4 入口不唯一：AGENTS.md 的「开工先读」没指向 prd.md / decisions-current.md
  W5 requirements.yaml 的 meta.scale 仍用 full / micro，提示按 S / M / L 选档
现状文件 = doc/ 下的 .md / .yaml，排除 doc/archive/（历史稿放这里，不当现状读）、change-log.md、decisions-current.md。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decisions as dec  # noqa: E402
import yaml  # noqa: E402

PATCH_RE = re.compile(r"as-built 校准|🔧\s*校准|以下内容已过时|【已废弃】")
EXCLUDE_NAMES = {"change-log.md", "decisions-current.md", "decisions.yaml"}  # 决策账里写的是回写去向，不是补丁
CLUTTER_DIRS = ("daily", "test", "screenshots", "_audit", "_autopilot", "runs")
BIG = 5 * 1024 * 1024
SCRIPT_EXT = {".py", ".js", ".mjs", ".sh", ".ts"}


def truth_files(doc: Path):
    for p in doc.rglob("*"):
        if not p.is_file() or p.suffix not in (".md", ".yaml", ".yml"):
            continue
        rel = p.relative_to(doc)
        if rel.parts[0] == "archive" or p.name in EXCLUDE_NAMES or any(x in CLUTTER_DIRS for x in rel.parts[:-1]):
            continue
        yield p


def legacy_scale(text: str):
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError):
        return None  # This advisory check does not add a YAML parse gate.
    meta = data.get("meta") if isinstance(data, dict) else None
    scale = meta.get("scale") if isinstance(meta, dict) else None
    return scale if scale in ("full", "micro") else None


def lint(root: Path) -> dict:
    doc = root / "doc"
    E, W = [], []
    if not doc.is_dir():
        return {"errors": [f"没有 {doc}"], "warnings": [], "stats": {}}

    # E1 补丁层
    patched = {}
    for p in truth_files(doc):
        try:
            n = len(PATCH_RE.findall(p.read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            continue
        if n:
            patched[str(p.relative_to(root))] = n
    if patched:
        top = sorted(patched.items(), key=lambda x: -x[1])
        E.append(f"E1 现状文件里有 {sum(patched.values())} 段补丁（{len(patched)} 个文件）：把补丁内容并进正文、删掉补丁；"
                 f"过时的整份稿挪进 doc/archive/。最多的：" + "，".join(f"{k}×{v}" for k, v in top[:6]))

    # E2 git
    # doc/ 本身是仓库、或在项目根仓库里且没被忽略，都算
    r = subprocess.run(["git", "-C", str(doc), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    top = Path(r.stdout.strip()).resolve() if r.returncode == 0 else None
    ignored = top is not None and subprocess.run(["git", "-C", str(top), "check-ignore", "-q", str(doc / "prd.md")]).returncode == 0
    if top is None or ignored:
        E.append("E2 doc/ 不在项目自己的 git 仓库里（或被忽略）：现状文件改了没有历史。项目根 git init 并提交 doc/")

    # E3 / E4 / W1 决策账
    dpath = doc / "decisions.yaml"
    stats = {"patched_files": len(patched), "patches": sum(patched.values())}
    if dpath.exists():
        data = dec.load(str(dpath))
        errs = dec.validate(data, str(doc))
        if errs:
            E.append(f"E4 决策账校验 {len(errs)} 处不过（decisions.py check）：" + "；".join(errs[:5]))
        un = dec.unarchived(data)
        if un:
            E.append(f"E3 已拍板但没回写现状 {len(un)} 条：{', '.join(d['id'] for d in un[:10])}"
                     "（改正文后 decisions.py closing --mark <id> --to <文件或锚>）")
        W += [f"W1 {w}" for w in dec.stale_warnings(data)]
        stats["clarify"] = sum(1 for d in data["decisions"] if d.get("status") == "clarify")
    else:
        W.append("W1 没有 doc/decisions.yaml：口径没有唯一的账")

    # W2 多套现状
    phases = sorted(p.name for p in root.glob("doc-phase*") if p.is_dir())
    if phases:
        W.append(f"W2 一个项目有多套现状目录：{', '.join(phases)}。新一期在同一个 doc/ 里追加（REQ 带 phase 字段），"
                 "旧目录的口径并进 doc/decisions.yaml，范围并进 doc/requirements.yaml")
    for rq in [doc / "requirements.yaml", *[root / p / "requirements.yaml" for p in phases]]:
        if not rq.exists():
            continue
        text = rq.read_text(encoding="utf-8")
        if re.search(r"^\s+decided_(by|at):\s*\S", text, re.M):
            W.append(f"W2 {rq.relative_to(root)} 的 REQ 上还有 decided_* 口径：口径只记 decisions.yaml 一本账")
        if scale := legacy_scale(text):
            W.append(f"W5 {rq.relative_to(root)} 的 meta.scale: {scale} 是旧值，请按 xuqiu §2 改成 S / M / L")

    # W3 过程记录
    size, big, scripts, clutter = 0, [], 0, []
    for p in doc.rglob("*"):
        if p.is_file():
            s = p.stat().st_size
            size += s
            if s > BIG:
                big.append(p)
            if p.suffix in SCRIPT_EXT and "tools" not in p.relative_to(doc).parts:
                scripts += 1
    for name in CLUTTER_DIRS:
        if (doc / name).is_dir():
            clutter.append(name)
    stats["doc_mb"] = round(size / 1024 / 1024, 1)
    if size > 50 * 1024 * 1024 or big or scripts or clutter:
        W.append(f"W3 doc/ {stats['doc_mb']} MB，混着过程记录：大文件 {len(big)} 个、脚本 {scripts} 个、"
                 f"过程目录 {clutter or '无'}。doc/ 只放现状和决策；测试台账和证据放 qa/，日报和一次性脚本放 .work/（不进 git）")

    # W4 入口
    agents = root / "AGENTS.md"
    txt = agents.read_text(encoding="utf-8") if agents.exists() else ""
    if "doc/prd.md" not in txt or "decisions-current.md" not in txt:
        W.append("W4 AGENTS.md 的「开工先读」没有指向 doc/prd.md 和 doc/decisions-current.md：新会话不知道现状在哪")
    if not (doc / "prd.md").exists():
        W.append("W4 没有 doc/prd.md：没有一份完整的「现在系统是什么样」")
    return {"errors": E, "warnings": W, "stats": stats}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="doc_lint.py")
    ap.add_argument("--root", default=".")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = lint(Path(a.root).resolve())
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for e in res["errors"]:
            print(f"❌ {e}")
        for w in res["warnings"]:
            print(f"⚠️ {w}")
        print(f"{'❌' if res['errors'] else '✅'} 现状检查：错误 {len(res['errors'])}，警告 {len(res['warnings'])}  {res['stats']}")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
