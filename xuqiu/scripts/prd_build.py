#!/usr/bin/env python3
"""prd_build.py —— 把 PRD 里的清单块从结构化文件重新生成，让 PRD 一直是"当前真相"。

    python3 prd_build.py [--ws <工作区>] [--check]

doc/prd.md 是项目的当前真相（AI 和人开工先读它）。叙述部分（背景、目标、非功能、初始数据……）
手写；清单部分用标记包起来，由本脚本从 requirements.yaml / authority/*.yaml / decisions.yaml
重新生成，避免 PRD 和蓝图各说各的：

    <!-- gen:scope -->      需求清单（按模块，本期要做的）
    <!-- gen:deferred -->   明确不做 / 推到以后的
    <!-- gen:roles -->      角色与权限（authority 里的 ROLE: 记录）
    <!-- gen:states -->     状态机（STATE: 记录）
    <!-- gen:apis -->       接口清单（API: 记录）
    <!-- gen:integrations --> 外部集成（INT: 记录）
    <!-- gen:metrics -->    统计口径（METRIC: 记录）
    <!-- gen:decisions -->  当前生效的口径（decisions.yaml）
    <!-- gen:open -->       还没定的事（decisions.yaml 里待拍板的）

每个块写成 `<!-- gen:名字 -->` … `<!-- /gen:名字 -->`，中间的内容会被整体替换。
--check：PRD 和结构化文件不一致时退出 1（不写文件），交接前跑。
"""
from __future__ import annotations

import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import authority_lint as al  # noqa: E402
import decisions as dec  # noqa: E402

BLOCK = re.compile(r"(<!-- gen:(\w+) -->)(.*?)(<!-- /gen:\2 -->)", re.S)


def cell(v, n: int = 0) -> str:
    s = str(v if v is not None else "").replace("|", "／").replace("\n", " ").strip()
    return (s[:n] + "…") if n and len(s) > n else s


def load_reqs(ws: str) -> list:
    p = os.path.join(ws, "requirements.yaml")
    if not os.path.exists(p):
        return []
    yaml = al._need_yaml()
    with open(p, encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("requirements") or []


def gen_scope(ctx) -> list:
    rows = [r for r in ctx["reqs"] if r.get("status") not in ("deferred", "dropped")]
    if not rows:
        return ["（还没有需求清单）"]
    L = ["| 模块 | 编号 | 需求 | 优先级 | 状态 |", "|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (str(r.get("module", "")), str(r["id"]))):
        st = {"clarify": "待澄清", "covered": "已拆", "pending": "待拆"}.get(r.get("status"), r.get("status", ""))
        L.append(f"| {cell(r.get('module'))} | {r['id']} | {cell(r.get('text'), 60)} | {r.get('priority', '')} | {st} |")
    return L


def gen_deferred(ctx) -> list:
    rows = [r for r in ctx["reqs"] if r.get("status") in ("deferred", "dropped")]
    if not rows:
        return ["（无）"]
    L = ["| 编号 | 内容 | 处理 |", "|---|---|---|"]
    for r in rows:
        how = f"推到 {r.get('defer_to')}" if r.get("status") == "deferred" else "甲方撤销"
        L.append(f"| {r['id']} | {cell(r.get('text'), 60)} | {how} |")
    return L


def gen_kind(prefix: str, cols: list):
    def f(ctx) -> list:
        rows = [(k, v) for k, v in sorted(ctx["auth"].items())
                if k.startswith(prefix) and v.get("status", "active") == "active" and not v.get("_parent")]
        if not rows:
            return ["（无）"]
        L = ["| 编号 | " + " | ".join(h for h, _ in cols) + " |", "|---" * (len(cols) + 1) + "|"]
        for k, v in rows:
            L.append(f"| {k} | " + " | ".join(cell(getter(v), 80) for _, getter in cols) + " |")
        return L
    return f


def _join(v):
    if isinstance(v, list) and v and all(isinstance(x, dict) and "from" in x for x in v):
        return "；".join(f"{x.get('from')}→{x.get('to')}（{x.get('by', '')}：{x.get('when', '')}）" for x in v)
    if isinstance(v, list):
        return "、".join(str(x) for x in v)
    if isinstance(v, dict):
        return "；".join(f"{k}: {_join(x)}" for k, x in v.items())
    return v


def gen_decisions(ctx) -> list:
    rows = [d for d in dec.live(ctx["dec"]) if d["status"] == "decided"]
    if not rows:
        return ["（还没有拍板的口径）"]
    L = ["| 编号 | 主题 | 口径 | 拍板 |", "|---|---|---|---|"]
    for d in sorted(rows, key=lambda d: d["id"]):
        L.append(f"| {d['id']} | {cell(d.get('topic'))} | {cell(d.get('decision'), 80)} | {d['decided_by']} {d['decided_at']} |")
    return L


def gen_open(ctx) -> list:
    rows = [d for d in ctx["dec"]["decisions"] if d.get("status") == "clarify"]
    if not rows:
        return ["（无）"]
    L = ["| 编号 | 问题 | 先按此做 |", "|---|---|---|"]
    for d in rows:
        L.append(f"| {d['id']} | {cell(d.get('question'), 60)} | {cell(d.get('fallback'), 60)} |")
    return L


GENERATORS = {
    "scope": gen_scope,
    "deferred": gen_deferred,
    "roles": gen_kind("ROLE:", [("角色", lambda v: v.get("title")), ("能做什么", lambda v: _join(v.get("permissions") or v.get("body"))),
                                ("数据范围", lambda v: v.get("scope", ""))]),
    "states": gen_kind("STATE:", [("对象", lambda v: v.get("title")), ("状态", lambda v: _join(v.get("states"))),
                                  ("流转", lambda v: _join(v.get("transitions") or v.get("body")))]),
    "apis": gen_kind("API:", [("接口", lambda v: f"{v.get('method', '')} {v.get('path', '')}".strip() or v.get("title")),
                              ("用途", lambda v: v.get("title")), ("错误码", lambda v: _join(v.get("errors", "")))]),
    "integrations": gen_kind("INT:", [("服务", lambda v: v.get("title")), ("提供方", lambda v: v.get("provider", "")),
                                      ("账号谁提供", lambda v: v.get("account_owner", "")),
                                      ("费用谁付", lambda v: v.get("cost_owner", ""))]),
    "metrics": gen_kind("METRIC:", [("指标", lambda v: v.get("title")), ("算法", lambda v: v.get("formula") or v.get("body")),
                                    ("取数", lambda v: v.get("data_source", ""))]),
    "decisions": gen_decisions,
    "open": gen_open,
}


def build(text: str, ctx) -> tuple[str, list]:
    unknown = []

    def repl(m):
        name = m.group(2)
        g = GENERATORS.get(name)
        if not g:
            unknown.append(name)
            return m.group(0)
        return m.group(1) + "\n" + "\n".join(g(ctx)) + "\n" + m.group(4)
    return BLOCK.sub(repl, text), unknown


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    ws = al.resolve_ws(a.ws)
    prd = os.path.join(ws, "prd.md")
    if not os.path.exists(prd):
        print(f"❌ 找不到 {prd}（先按 templates/prd.md 建）", file=sys.stderr)
        return 1
    auth, errs = al.load_authority(os.path.join(ws, "authority"))
    if errs:
        for e in errs:
            print(f"[error] {e}", file=sys.stderr)
        return 1
    ctx = {"reqs": load_reqs(ws), "auth": auth, "dec": dec.load(os.path.join(ws, "decisions.yaml"))}
    old = open(prd, encoding="utf-8").read()
    new, unknown = build(old, ctx)
    for u in unknown:
        print(f"[warn] 不认识的生成块 gen:{u}（可用：{', '.join(GENERATORS)}）", file=sys.stderr)
    if a.check:
        if new != old:
            print("❌ prd.md 的生成块和结构化文件不一致——跑 prd_build.py 重新生成")
            return 1
        print("✅ prd.md 与结构化文件一致")
        return 0
    if new != old:
        with open(prd, "w", encoding="utf-8") as f:
            f.write(new)
        print(f"✅ 已更新 {prd}")
    else:
        print("✅ prd.md 已是最新")
    return 0


if __name__ == "__main__":
    sys.exit(main())
