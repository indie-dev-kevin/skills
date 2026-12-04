"""验收台账。全部写入只经过 apply()，在这里校验 stage、class、证据和状态转移。

台账：<root>/<paths.ledger>（JSON Lines，一行一条，整文件原子重写）。
事件：<root>/<paths.events>（追加，审计用）。
"""
import datetime
import hashlib
import json
import os
import re
import tempfile

STAGES = (
    "new", "triaged", "fixing", "fixed", "verified", "deployed", "written_back", "confirmed",
    "clarify", "wont_do", "not_a_bug", "reopened", "risk_accepted",
)
CLASSES = ("bug", "ui", "tweak", "clarify", "not_a_bug", "device")
VERDICTS = ("PASS", "FAIL", "PARTIAL", "NEEDS_VISUAL", "NEEDS_CLARIFY")
WRITEBACK_KINDS = ("已处理", "待您确认", "未解决")
CLOSED = ("confirmed", "risk_accepted")

# ledger set 能做的转移。reopened / confirmed 只由 pull 根据甲方"复测"列产生；
# written_back 只由 writeback 产生；risk_accepted 只由 accept-risk 产生。
TRANSITIONS = {
    "new": {"triaged"},
    "reopened": {"triaged"},
    "triaged": {"fixing", "clarify", "not_a_bug", "wont_do", "triaged"},
    "fixing": {"fixed", "clarify", "wont_do", "triaged"},
    "fixed": {"verified", "fixing"},
    "verified": {"deployed", "fixing"},
    "deployed": {"fixing"},
    "clarify": {"triaged", "fixing", "not_a_bug", "wont_do", "clarify"},
    "not_a_bug": {"triaged"},
    "wont_do": {"triaged", "fixing"},
    "written_back": set(),
    "confirmed": set(),
    "risk_accepted": set(),
}
MACHINE_ONLY = {"reopened", "confirmed", "written_back", "risk_accepted"}


class LedgerError(Exception):
    pass


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def sha8(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:8]


def fingerprint(cells):
    """一行的内容指纹：日期 + 提出人 + 模块 + 描述。截图不参与（导出的字节可能变）。"""
    raw = "\x1f".join((cells.get(k) or "").strip() for k in ("date", "reporter", "module", "desc"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def bigrams(s):
    s = re.sub(r"\s+", "", s or "")
    return {s[i:i + 2] for i in range(len(s) - 1)}


def overlap(a, b):
    """a 的二元组有多少比例出现在 b 里（0–1）。用来判断复述是不是照抄描述。"""
    ga, gb = bigrams(a), bigrams(b)
    if not ga:
        return 1.0
    return len(ga & gb) / len(ga)


class Ledger:
    def __init__(self, root, paths):
        self.root = root
        self.path = os.path.join(root, paths["ledger"])
        self.events_path = os.path.join(root, paths["events"])
        self.entries = {}
        self.order = []
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    e = json.loads(line)
                    self.entries[e["key"]] = e
                    self.order.append(e["key"])

    # ── 读 ──
    def all(self):
        return [self.entries[k] for k in self.order]

    def get(self, key):
        if key not in self.entries:
            raise LedgerError(f"台账里没有 key={key}")
        return self.entries[key]

    def by_fp(self, fp):
        return [e for e in self.all() if e["fp"] == fp]

    def by_row(self, row):
        return [e for e in self.all() if e.get("row") == row]

    # ── 写（唯一出口）──
    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for k in self.order:
                f.write(json.dumps(self.entries[k], ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(tmp, self.path)

    def _event(self, kind, key, data):
        os.makedirs(os.path.dirname(self.events_path), exist_ok=True)
        with open(self.events_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": now(), "event": kind, "key": key, **data}, ensure_ascii=False) + "\n")

    def _rel(self, path):
        p = path if os.path.isabs(path) else os.path.join(self.root, path)
        if not os.path.isfile(p):
            raise LedgerError(f"文件不存在：{path}")
        return os.path.relpath(os.path.realpath(p), os.path.realpath(self.root))

    def create(self, row, fp, cells, images, period):
        key = fp
        if key in self.entries:
            raise LedgerError(f"key 已存在：{key}")
        e = {
            "key": key, "fp": fp, "row": row, "split": 1, "period": period,
            "stage": "new", "class": None, "cells": cells,
            "shots": [{"path": self._rel(p), "sha8": sha8(p)} for p in images],
            "restate": None, "evidence": [], "audit": None, "links": {},
            "regression": None, "question": None, "blocked_reason": None,
            "deploy_log": None, "writeback": None, "seen": {}, "reopen_count": 0,
            "changed": False, "reply_new": False, "notes": [], "created_at": now(), "updated_at": now(),
        }
        self.entries[key] = e
        self.order.append(key)
        self._event("create", key, {"row": row})
        self._save()
        return e

    def split(self, key):
        base = self.get(key)
        siblings = self.by_fp(base["fp"])
        n = max(s["split"] for s in siblings) + 1
        new = json.loads(json.dumps(base))
        new.update({"key": f"{base['fp']}.{n}", "split": n, "stage": "new", "class": None,
                    "evidence": [], "audit": None, "links": {}, "regression": None, "question": None,
                    "blocked_reason": None, "deploy_log": None, "writeback": None, "notes": [],
                    "created_at": now(), "updated_at": now()})
        self.entries[new["key"]] = new
        idx = self.order.index(key)
        self.order.insert(idx + len(siblings), new["key"])
        self._event("split", new["key"], {"from": key})
        self._save()
        return new

    def machine_update(self, key, changes, event):
        """pull / writeback / accept-risk 专用：不走 ledger set 的转移表。"""
        e = self.get(key)
        e.update(changes)
        e["updated_at"] = now()
        self._event(event, key, {k: v for k, v in changes.items() if k in ("stage", "row", "reopen_count", "fp")})
        self._save()
        return e

    def apply(self, key, args, decisions_text=None, regression_root=None):
        """ledger set 的全部逻辑。args 是 dict（见 yanshou.py ledger set 的参数）。"""
        e = json.loads(json.dumps(self.get(key)))
        if args.get("class"):
            if args["class"] not in CLASSES:
                raise LedgerError(f"class 只能是 {CLASSES}，收到 {args['class']}")
            e["class"] = args["class"]
        if args.get("restate_file"):
            with open(args["restate_file"], encoding="utf-8") as f:
                card = json.load(f)
            e["restate"] = {"text": (card.get("text") or "").strip(),
                            "shot_details": (card.get("shot_details") or "").strip()}
        for ev in args.get("evidence") or []:
            rel = self._rel(ev)
            if rel not in e["evidence"]:
                e["evidence"].append(rel)
        if args.get("regression"):
            rel = self._rel(args["regression"])
            if regression_root and not (rel + "/").startswith(regression_root.rstrip("/") + "/"):
                raise LedgerError(f"回归测试必须放在 {regression_root}/ 下：{rel}")
            e["regression"] = rel
        for k in ("ticket", "req", "cr", "decision"):
            if args.get(k):
                e["links"][k] = args[k]
        if args.get("question"):
            e["question"] = args["question"].strip()
        if args.get("blocked_reason"):
            e["blocked_reason"] = args["blocked_reason"].strip()
        if args.get("deploy_log"):
            e["deploy_log"] = self._rel(args["deploy_log"])
        if args.get("audit"):
            if args["audit"] not in VERDICTS:
                raise LedgerError(f"audit 只能是 {VERDICTS}")
            if not args.get("audit_report"):
                raise LedgerError("--audit 需要 --audit-report（独立复核的原始输出）")
            e["audit"] = {"verdict": args["audit"], "report": self._rel(args["audit_report"]), "at": now()}
        if args.get("note"):
            e["notes"].append({"at": now(), "text": args["note"]})
        if args.get("reply_seen"):
            e["reply_new"] = False
        if args.get("changed_seen"):
            e["changed"] = False

        target = args.get("stage")
        if target:
            if target not in STAGES:
                raise LedgerError(f"stage 只能是 {STAGES}，收到 {target}")
            if target in MACHINE_ONLY:
                raise LedgerError(f"{target} 不能用 ledger set 设置（由 pull / writeback / accept-risk 产生）")
            cur = e["stage"]
            if target not in TRANSITIONS[cur]:
                raise LedgerError(f"不允许 {cur} → {target}；{cur} 只能去 {sorted(TRANSITIONS[cur]) or '（机器管理）'}")
            if target in ("fixing", "triaged") and cur in ("fixed", "verified", "deployed", "wont_do", "clarify", "reopened", "not_a_bug"):
                e["audit"] = None
                e["deploy_log"] = None
            self._require(e, target, decisions_text)
            e["stage"] = target
            if target == "triaged":
                e["changed"] = False

        e["updated_at"] = now()
        self.entries[key] = e
        self._event("set", key, {k: v for k, v in args.items() if v not in (None, [], False)})
        self._save()
        return e

    def _require(self, e, target, decisions_text):
        errs = []
        cls = e.get("class")
        if target == "triaged":
            r = e.get("restate") or {}
            if not cls:
                errs.append("先定 --class")
            if len(r.get("text", "")) < 30:
                errs.append("复述卡 text 至少 30 字：用自己的话写清在哪、做了什么、看到什么、期望什么")
            elif overlap(r.get("text", ""), e["cells"].get("desc", "")) > 0.85:
                errs.append("复述卡 text 基本是照抄甲方描述，重写")
            if e["shots"]:
                for s in e["shots"]:
                    if not os.path.isfile(os.path.join(self.root, s["path"])):
                        errs.append(f"截图文件不在了：{s['path']}，重新 pull")
                sd = r.get("shot_details", "")
                if len(sd) < 10:
                    errs.append("这一行有截图：复述卡 shot_details 至少 10 字，写截图里有、描述里没写的内容")
                elif overlap(sd, e["cells"].get("desc", "")) > 0.6:
                    errs.append("shot_details 和描述重复太多：要写截图里额外看到的东西")
        elif target == "fixing":
            if cls not in ("bug", "ui", "tweak", "device"):
                errs.append(f"fixing 前 class 要定为 bug / ui / tweak / device（现在是 {cls}）")
            if cls == "tweak" and not (e["links"].get("cr") or e["links"].get("decision")):
                errs.append("tweak 开工前要有 --decision（决策账 D 号，小调整）或 --cr（change-log 的 CR 编号，范围级变更），见 xuqiu §6.1")
        elif target == "fixed":
            if not e["evidence"]:
                errs.append("fixed 需要 --evidence（合并记录、构建或测试输出）")
        elif target == "verified":
            if not e["evidence"]:
                errs.append("verified 需要 --evidence")
            if cls == "bug" and not e.get("regression"):
                errs.append("bug 需要 --regression（修复前是红的回归测试）")
            if cls == "tweak" and not ((e["links"].get("cr") or e["links"].get("decision")) and e["links"].get("ticket")):
                errs.append("tweak 需要 --decision 或 --cr，以及 --ticket")
        elif target == "deployed":
            if not (e.get("audit") and e["audit"]["verdict"] == "PASS"):
                errs.append("deployed 需要独立复核 PASS（--audit PASS --audit-report <文件>）")
            if not e.get("deploy_log"):
                errs.append("deployed 需要 --deploy-log（部署到测试环境的输出）")
        elif target == "not_a_bug":
            if not e["evidence"]:
                errs.append("not_a_bug 需要复现证据 --evidence（真实接口、数据库或真机；读代码不算）")
        elif target == "clarify":
            d = e["links"].get("decision")
            if not d:
                errs.append("clarify 需要 --decision（决策账里的 id）")
            elif decisions_text is not None and d not in decisions_text:
                errs.append(f"决策账里找不到 {d}：先在 doc/decisions.yaml 登记")
            if len(e.get("question") or "") < 10:
                errs.append("clarify 需要 --question：有哪几种做法、各自结果、先按哪种做")
        elif target == "wont_do":
            if len(e.get("blocked_reason") or "") < 10:
                errs.append("wont_do 需要 --blocked-reason（为什么做不了或做不好，至少 10 字）")
        if errs:
            raise LedgerError("；".join(errs))
