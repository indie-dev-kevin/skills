#!/usr/bin/env python3
"""验收（yanshou）：甲方在在线表格里提问题，AI 批量处理、独立复核、写回三种结论之一。

所有命令输出 JSON。退出码：0 成功；1 被拒绝（stderr 有 [error]）；3 需要处理的停止点。
用法：python3 yanshou.py --root <项目根> <init|check|pull|next|show|ledger|writeback|accept-risk|report> ...
"""
import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import adapters  # noqa: E402
from ledger import (CLOSED, WRITEBACK_KINDS, Ledger, LedgerError, fingerprint, now)  # noqa: E402

CONFIG_REL = "doc/yanshou.json"
RELEASE = "2026-11-24"
NOTE_MAX = 300
DEFAULT_COLUMNS = {"no": "A", "date": "B", "reporter": "C", "module": "D", "desc": "E",
                   "shot": "F", "ai_write": "G", "client_reply": "H", "recheck": "I"}
DEFAULT_HEADER = ["编号", "日期", "提出人", "模块 / 页面", "问题描述", "截图", "处理情况", "甲方答复", "复测"]
DEFAULT_PATHS = {"ledger": "qa/yanshou/ledger.jsonl", "events": "qa/yanshou/events.jsonl",
                 "shots": "qa/yanshou/shots", "work": "qa/yanshou/work"}
CLIENT_KEYS = ("date", "reporter", "module", "desc")
REQUIRED_COLUMNS = ("desc", "ai_write", "client_reply", "recheck")
PULL_STALE_MIN = 60


class Refused(Exception):
    pass


def out(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, indent=1))
    sys.exit(code)


def refuse(msg):
    print(f"[error] {msg}", file=sys.stderr)
    sys.exit(1)


# ── 配置 ──
def load_config(root):
    p = os.path.join(root, CONFIG_REL)
    if not os.path.exists(p):
        raise Refused(f"缺少 {CONFIG_REL}：复制 ~/.claude/skills/yanshou/templates/yanshou.json 填好")
    with open(p, encoding="utf-8") as f:
        cfg = json.load(f)
    return validate_config(cfg)


def validate_config(cfg):
    errs = []
    if cfg.get("release") != RELEASE:
        errs.append(f"release 必须是 {RELEASE}")
    cfg.setdefault("columns", dict(DEFAULT_COLUMNS))
    cfg.setdefault("header", list(DEFAULT_HEADER))
    cfg.setdefault("header_row", 1)
    cfg.setdefault("period", "acceptance")
    cfg["paths"] = {**DEFAULT_PATHS, **cfg.get("paths", {})}
    for k in REQUIRED_COLUMNS:
        if k not in cfg["columns"]:
            errs.append(f"columns 缺 {k}")
    letters = list(cfg["columns"].values())
    if len(set(letters)) != len(letters):
        errs.append("columns 里有两个键用了同一列")
    if cfg.get("period") not in ("acceptance", "maintenance"):
        errs.append("period 只能是 acceptance 或 maintenance")
    if not cfg.get("platform"):
        errs.append("缺 platform（feishu_sheet / kdocs / google_sheet）")
    if not cfg.get("sheet"):
        errs.append("缺 sheet（工作表名）")
    if errs:
        raise Refused("；".join(errs))
    return cfg


def save_config(root, cfg):
    p = os.path.join(root, CONFIG_REL)
    keep = {k: v for k, v in cfg.items() if k != "paths" or v != DEFAULT_PATHS}
    with open(p, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=2)
        f.write("\n")


def regression_root(root):
    wf = os.path.join(root, "doc", "workflow.json")
    if os.path.exists(wf):
        try:
            with open(wf, encoding="utf-8") as f:
                return (json.load(f).get("tests") or {}).get("regression_root") or "qa/regression"
        except (ValueError, OSError):
            pass
    return "qa/regression"


def decisions_text(root):
    for rel in ("doc/decisions.yaml", "doc/decisions-current.md"):
        p = os.path.join(root, rel)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return f.read()
    return None


def state_path(root, cfg):
    return os.path.join(root, cfg["paths"]["work"], "state.json")


def load_state(root, cfg):
    p = state_path(root, cfg)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(root, cfg, st):
    p = state_path(root, cfg)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


# ── init / check ──
def cmd_init(args, root):
    cfg = load_config(root)
    ad = adapters.get(cfg["platform"])
    if cfg.get("url"):
        out({"status": "exists", "url": cfg["url"], "hint": "已有表格；要换表先清空 url"})
    title = args.title or f"{os.path.basename(os.path.abspath(root))} 验收问题"
    url = ad.create(cfg, title)
    cfg["url"] = url
    save_config(root, cfg)
    out({"status": "created", "url": url, "sheet": cfg["sheet"],
         "next": "把链接发给甲方；共享权限在飞书里设置"})


def cmd_check(args, root):
    cfg = load_config(root)
    adapters.get(cfg["platform"])
    if not cfg.get("url"):
        raise Refused("还没有表格：先 init")
    out({"status": "ok", "platform": cfg["platform"], "url": cfg["url"], "sheet": cfg["sheet"],
         "ai_write": cfg["columns"]["ai_write"], "period": cfg["period"]})


# ── pull ──
def cmd_pull(args, root):
    cfg = load_config(root)
    ad = adapters.get(cfg["platform"])
    led = Ledger(root, cfg["paths"])
    shots = os.path.join(root, cfg["paths"]["shots"], datetime.date.today().isoformat())
    rows = ad.read_rows(cfg, root, shots)
    seen_fps = set()
    result = {"new": [], "moved": [], "changed": [], "reopened": [], "confirmed": [], "reply_new": []}
    live = []
    for r in rows:
        cells = r["cells"]
        if not cells.get("desc") and not r["images"]:
            continue
        live.append(r)
    fps_in_sheet = {fingerprint(r["cells"]) for r in live}
    for r in live:
        cells, rownum = r["cells"], r["row"]
        fp = fingerprint(cells)
        seen_fps.add(fp)
        client = {k: cells.get(k, "") for k in CLIENT_KEYS}
        entries = led.by_fp(fp)
        if not entries:
            # 甲方改了描述：同一行原来的条目指纹已不在表里 → 视为同一条，标 changed
            old = [e for e in led.by_row(rownum) if e["fp"] not in fps_in_sheet]
            if old:
                for e in old:
                    ch = {"fp": fp, "cells": client, "changed": True}
                    if e["stage"] in ("written_back", "confirmed"):
                        ch.update(stage="reopened", reopen_count=e["reopen_count"] + 1)
                        result["reopened"].append(e["key"])
                    led.machine_update(e["key"], ch, "changed")
                    result["changed"].append(e["key"])
                entries = led.by_fp(fp)
            else:
                e = led.create(rownum, fp, client, r["images"], cfg["period"])
                result["new"].append(e["key"])
                entries = [e]
        for e in entries:
            changes = {}
            if e["row"] != rownum:
                changes["row"] = rownum
                result["moved"].append(e["key"])
            recheck = cells.get("recheck", "")
            reply = cells.get("client_reply", "")
            wb = e.get("writeback") or {}
            if recheck == "确认" and e["stage"] in ("written_back", "wont_do", "not_a_bug") and wb:
                changes["stage"] = "confirmed"
                result["confirmed"].append(e["key"])
            elif recheck == "仍有问题" and e["stage"] in ("written_back", "confirmed", "wont_do", "not_a_bug") and wb:
                fresh = wb.get("recheck_at") != "仍有问题" or reply != wb.get("reply_at", "")
                if fresh:
                    changes.update(stage="reopened", reopen_count=e["reopen_count"] + 1)
                    result["reopened"].append(e["key"])
            if reply and reply != (e.get("seen") or {}).get("reply", "") and e["stage"] in ("clarify", "reopened", "written_back", "triaged", "fixing"):
                changes["reply_new"] = True
                result["reply_new"].append(e["key"])
            changes["seen"] = {"recheck": recheck, "reply": reply, "at": now()}
            if r["images"] and not e["shots"]:
                changes["shots"] = [{"path": os.path.relpath(p, root), "sha8": __import__("ledger").sha8(p)} for p in r["images"]]
            led.machine_update(e["key"], changes, "pull")
    st = load_state(root, cfg)
    st["last_pull"] = now()
    st["rows"] = len(live)
    save_state(root, cfg, st)
    out({"status": "ok", "rows": len(live), **{k: v for k, v in result.items()}})


# ── next ──
def _items(entries, fields=("key", "row", "stage", "class")):
    return [{k: e.get(k) for k in fields} | {"desc": (e["cells"].get("desc") or "")[:80]} for e in entries]


def _row_groups(led):
    groups = {}
    for e in led.all():
        groups.setdefault(e["fp"], []).append(e)
    return groups


def writeback_ready(group):
    """一行（可能拆成多条）现在能写哪种结论。返回 (kind, 原因) 或 (None, 原因)。"""
    stages = [e["stage"] for e in group]
    if any(s in ("new", "reopened") for s in stages):
        return None, "还有条目没分类"
    if any(e["stage"] == "clarify" for e in group):
        q = [e for e in group if e["stage"] == "clarify"]
        if all((e.get("writeback") or {}).get("kind") == "待您确认" and e["writeback"].get("question") == e["question"] for e in q):
            return None, "已问过，等甲方答复"
        return "待您确认", "有口径要甲方确认"
    if any(e["stage"] == "wont_do" for e in group):
        if all((e.get("writeback") or {}).get("kind") == "未解决" for e in group if e["stage"] == "wont_do"):
            return None, "已写未解决"
        return "未解决", "有条目做不了"
    done = ("deployed", "not_a_bug", "written_back", "confirmed", "risk_accepted")
    if all(s in done for s in stages) and any(s in ("deployed", "not_a_bug") for s in stages):
        bad = [e["key"] for e in group if e["stage"] in ("deployed", "not_a_bug")
               and not (e.get("audit") and e["audit"]["verdict"] == "PASS")]
        if bad:
            return None, f"缺独立复核 PASS：{bad}"
        return "已处理", "全部已部署并复核通过"
    return None, "还在处理"


def cmd_next(args, root):
    cfg = load_config(root)
    if not cfg.get("url"):
        out({"action": "init_required", "hint": "yanshou.py init 建表，或在 doc/yanshou.json 填 url"}, 3)
    st = load_state(root, cfg)
    last = st.get("last_pull")
    age = None
    if last:
        age = int((datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(last)).total_seconds() // 60)
    if age is None or age > PULL_STALE_MIN:
        out({"action": "pull", "last_pull_minutes_ago": age})
    led = Ledger(root, cfg["paths"])
    es = led.all()
    by = lambda *stages: [e for e in es if e["stage"] in stages]  # noqa: E731
    counts = {}
    for e in es:
        counts[e["stage"]] = counts.get(e["stage"], 0) + 1

    stubborn = [e for e in by("reopened") if e["reopen_count"] >= 2]
    if stubborn:
        out({"action": "root_cause", "items": _items(stubborn, ("key", "row", "reopen_count", "class")), "counts": counts})
    triage = by("new", "reopened") + [e for e in es if e.get("changed") and e["stage"] not in ("new", "reopened")]
    if triage:
        out({"action": "triage", "items": _items(triage, ("key", "row", "stage", "reopen_count", "shots")), "counts": counts})
    answers = [e for e in es if e.get("reply_new")]
    if answers:
        out({"action": "answer", "items": [{"key": e["key"], "row": e["row"], "stage": e["stage"],
                                            "question": e.get("question"), "reply": (e.get("seen") or {}).get("reply")}
                                           for e in answers], "counts": counts})
    groups = _row_groups(led)
    ask = []
    for fp, g in groups.items():
        kind, why = writeback_ready(g)
        if kind == "待您确认":
            ask.append({"row": g[0]["row"], "kind": kind, "keys": [e["key"] for e in g]})
    if ask:
        out({"action": "writeback", "items": ask, "counts": counts})
    fix = by("triaged", "fixing")
    if fix:
        groups_by_class = {}
        for e in fix:
            groups_by_class.setdefault(e["class"], []).append({"key": e["key"], "row": e["row"], "stage": e["stage"],
                                                                "desc": (e["cells"].get("desc") or "")[:80]})
        out({"action": "fix", "by_class": groups_by_class, "counts": counts})
    audit = [e for e in es if e["stage"] == "fixed" or (e["stage"] == "not_a_bug" and not (e.get("audit") and e["audit"]["verdict"] == "PASS"))]
    if audit:
        out({"action": "audit", "items": _items(audit), "counts": counts})
    verified = by("verified")
    if verified:
        need = [e for e in verified if not (e.get("audit") and e["audit"]["verdict"] == "PASS")]
        if need:
            out({"action": "audit", "items": _items(need), "counts": counts})
        out({"action": "deploy", "items": _items(verified), "counts": counts})
    ready = []
    for fp, g in groups.items():
        kind, why = writeback_ready(g)
        if kind:
            ready.append({"row": g[0]["row"], "kind": kind, "keys": [e["key"] for e in g]})
    if ready:
        out({"action": "writeback", "items": ready, "counts": counts})
    if es and all(e["stage"] in CLOSED for e in es):
        out({"action": "acceptance_complete", "rows": len(groups), "counts": counts,
             "hint": "满足退出条件：进入交付结款" if cfg["period"] == "acceptance" else "维护期本批全部关闭"})
    waiting = [{"row": g[0]["row"], "why": writeback_ready(g)[1]} for g in groups.values()
               if not all(e["stage"] in CLOSED for e in g)]
    out({"action": "wait_client", "waiting": waiting, "counts": counts,
         "hint": "等甲方复测或答复；之后 pull"})


# ── show ──
def cmd_show(args, root):
    cfg = load_config(root)
    led = Ledger(root, cfg["paths"])
    if args.key:
        out(led.get(args.key))
    out({"row": args.row, "entries": led.by_row(args.row)})


# ── ledger set / split ──
def cmd_ledger(args, root):
    cfg = load_config(root)
    led = Ledger(root, cfg["paths"])
    if args.ledger_cmd == "split":
        e = led.split(args.key)
        out({"status": "ok", "key": e["key"], "row": e["row"]})
    a = {k: getattr(args, k) for k in ("stage", "class_", "restate_file", "evidence", "regression", "ticket", "req",
                                       "cr", "decision", "question", "blocked_reason", "deploy_log", "audit",
                                       "audit_report", "note", "reply_seen", "changed_seen")}
    a["class"] = a.pop("class_")
    e = led.apply(args.key, a, decisions_text(root), regression_root(root))
    out({"status": "ok", "key": e["key"], "stage": e["stage"], "class": e["class"]})


# ── writeback ──
def cmd_writeback(args, root):
    cfg = load_config(root)
    ad = adapters.get(cfg["platform"])
    led = Ledger(root, cfg["paths"])
    group = led.by_row(args.row)
    if not group:
        raise Refused(f"台账里没有第 {args.row} 行（先 pull）")
    fps = {e["fp"] for e in group}
    if len(fps) != 1:
        raise Refused(f"第 {args.row} 行对应多个指纹，先 pull 一次")
    group = led.by_fp(fps.pop())
    kind, why = writeback_ready(group)
    if args.kind not in WRITEBACK_KINDS:
        raise Refused(f"kind 只能是 {WRITEBACK_KINDS}")
    if kind != args.kind:
        raise Refused(f"第 {args.row} 行现在不能写「{args.kind}」：{why}" + (f"（现在能写的是「{kind}」）" if kind else ""))
    text = args.text.strip()
    prefix = args.kind + "："
    if not text.startswith(prefix):
        raise Refused(f"必须以「{prefix}」开头")
    if "\n" in text or "\r" in text:
        raise Refused("不能带换行（飞书会事后吞掉这一格）；用分号连接")
    if len(text) > NOTE_MAX:
        raise Refused(f"{len(text)} 字，超过 {NOTE_MAX}")
    body = text[len(prefix):].strip()
    if len(body) < (15 if args.kind == "未解决" else 8):
        raise Refused("结论正文太短：写清改了什么 / 问什么 / 为什么没解决")
    for w in ("已收到", "处理中", "正在处理"):
        if w in text:
            raise Refused(f"不写进度说法「{w}」")
    col = cfg["columns"]["ai_write"]
    ad.write_cell(cfg, args.row, col, text)
    back = ad.read_cell(cfg, args.row, col)
    ok = back.strip() == text
    seen_recheck = {e["key"]: (e.get("seen") or {}).get("recheck", "") for e in group}
    seen_reply = {e["key"]: (e.get("seen") or {}).get("reply", "") for e in group}
    for e in group:
        wb = {"kind": args.kind, "text": text, "at": now(), "readback_ok": ok,
              "recheck_at": seen_recheck[e["key"]], "reply_at": seen_reply[e["key"]]}
        if e["stage"] == "clarify":
            wb["question"] = e.get("question")
        ch = {"writeback": wb}
        if args.kind == "已处理" and e["stage"] in ("deployed", "not_a_bug"):
            ch["stage"] = "written_back"
        led.machine_update(e["key"], ch, "writeback")
    if not ok:
        print(f"[error] 回读不一致：写入「{text[:40]}」，读到「{back[:40]}」。检查表格后重写", file=sys.stderr)
        sys.exit(1)
    out({"status": "ok", "row": args.row, "kind": args.kind, "readback_ok": True})


# ── accept-risk ──
def cmd_accept_risk(args, root):
    cfg = load_config(root)
    led = Ledger(root, cfg["paths"])
    if len(args.note.strip()) < 30:
        raise Refused("--note 至少 30 字：接受了什么残留、为什么")
    e = led.get(args.key)
    if e["stage"] in CLOSED:
        raise Refused("已经关闭")
    led.machine_update(args.key, {"stage": "risk_accepted",
                                  "risk": {"by": args.by, "note": args.note.strip(), "at": now()}}, "accept_risk")
    out({"status": "ok", "key": args.key, "stage": "risk_accepted"})


# ── report ──
def cmd_report(args, root):
    cfg = load_config(root)
    led = Ledger(root, cfg["paths"])
    es = [e for e in led.all() if not args.period or e["period"] == args.period]
    stage, cls = {}, {}
    for e in es:
        stage[e["stage"]] = stage.get(e["stage"], 0) + 1
        cls[e["class"] or "unclassified"] = cls.get(e["class"] or "unclassified", 0) + 1
    escapes = {}
    for e in es:
        if e["class"] == "bug":
            t = e["links"].get("ticket") or "（未关联 ticket）"
            escapes.setdefault(t, []).append({"key": e["key"], "req": e["links"].get("req"),
                                              "desc": (e["cells"].get("desc") or "")[:60]})
    reopened = [{"key": e["key"], "reopen_count": e["reopen_count"]} for e in es if e["reopen_count"]]
    out({"entries": len(es), "by_stage": stage, "by_class": cls, "escapes_by_ticket": escapes,
         "reopened": reopened, "tweaks": [e["links"].get("cr") for e in es if e["class"] == "tweak"]})


def main():
    p = argparse.ArgumentParser(prog="yanshou.py")
    p.add_argument("--root", default=".")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init")
    s.add_argument("--title")
    sub.add_parser("check")
    sub.add_parser("pull")
    sub.add_parser("next")
    s = sub.add_parser("show")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--key")
    g.add_argument("--row", type=int)
    s = sub.add_parser("ledger")
    ls = s.add_subparsers(dest="ledger_cmd", required=True)
    sp = ls.add_parser("split")
    sp.add_argument("--key", required=True)
    st = ls.add_parser("set")
    st.add_argument("--key", required=True)
    st.add_argument("--stage")
    st.add_argument("--class", dest="class_")
    st.add_argument("--restate-file")
    st.add_argument("--evidence", action="append")
    st.add_argument("--regression")
    for k in ("ticket", "req", "cr", "decision", "question", "blocked-reason", "deploy-log", "audit-report", "note"):
        st.add_argument(f"--{k}")
    st.add_argument("--audit")
    st.add_argument("--reply-seen", action="store_true")
    st.add_argument("--changed-seen", action="store_true")
    s = sub.add_parser("writeback")
    s.add_argument("--row", type=int, required=True)
    s.add_argument("--kind", required=True)
    s.add_argument("--text", required=True)
    s = sub.add_parser("accept-risk")
    s.add_argument("--key", required=True)
    s.add_argument("--by", required=True)
    s.add_argument("--note", required=True)
    s = sub.add_parser("report")
    s.add_argument("--period")
    args = p.parse_args()
    root = os.path.abspath(args.root)
    fn = {"init": cmd_init, "check": cmd_check, "pull": cmd_pull, "next": cmd_next, "show": cmd_show,
          "ledger": cmd_ledger, "writeback": cmd_writeback, "accept-risk": cmd_accept_risk,
          "report": cmd_report}[args.cmd]
    try:
        fn(args, root)
    except (Refused, LedgerError, RuntimeError) as e:
        refuse(str(e))


if __name__ == "__main__":
    main()
