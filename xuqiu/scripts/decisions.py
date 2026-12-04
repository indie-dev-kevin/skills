#!/usr/bin/env python3
"""decisions.py —— 项目决策账（doc/decisions.yaml）：一本账管从售前到验收的全部口径。

为什么只有一本账
────────────────────────────────────────────────────────────
以前口径散在 5 处：REQ 的 decided_* 字段、ADR、_oq.md、验收期的 decisions.yaml、change-log。
同一个口径改过几次以后，人和 AI 都分不清哪个是最新的。实战项目一期维护期把它收敛成
一本 decisions.yaml（148 条，带 decisions.py）之后才真正管住——这里把那套做法提升成所有项目通用。

规则（check 硬校验）
  1. decided_by / decided_at / decision 只准人填（meta.deciders，默认用户、甲方）。
     AI 只能 add-clarify：写清问题 + fallback（先按什么做），不停机。
  2. 新口径覆盖旧口径走 supersede：旧条 status=superseded + superseded_by，不改旧条正文。
  3. 同一个 topic 同时只能有一条生效（clarify 或 decided）。
  4. affects 里写的锚（REQ-/FIELD:/FLOW:/UI:/ROLE:/API:/INT:/METRIC:/STATE:/ADR-）必须真实存在。
  5. 新鲜度只看 decided_at，不凭印象判断哪个更新。
  6. 待拍板要有登记日期 asked_at（add-clarify 自动写）。超过 STALE_DAYS 天没人拍板 = 口径悬空，
     check 报警告，pending 按等待天数排序——攒一批发甲方，别让 fallback 默默变成永久口径。

命令
  decisions.py check                         校验 + 汇总
  decisions.py current [--out PATH]          生成「当前口径」视图 doc/decisions-current.md（AI 开工先读它）
  decisions.py search <文本> [--domain D]     按 topic / keywords / 问题 / 口径搜生效条目
  decisions.py add-clarify --topic .. --keywords a,b --domain D --question .. --fallback .. [--source ..] [--affects a,b]
  decisions.py decide <id> --by 用户|甲方 --decision .. [--at YYYY-MM-DD] [--source ..]
  decisions.py supersede <id> --by .. --decision .. [--at ..] [--source ..] [--topic ..] [--keywords ..] [--affects ..]
  decisions.py pending [--md] [--stale N]     待拍板清单，按等待天数从久到近（--md = 发给甲方的待答表；--stale 只列等了 ≥N 天的）
  decisions.py closing [--mark <id> --to <锚或文档>]   已拍板但还没回写蓝图的清单 / 标记已回写
  decisions.py clusters [--min 5]            同一 domain 下仍 clarify 的条目过多 → 该升级成需求级重新拆
路径：--file 显式 > $XUQIU_WORKDIR/decisions.yaml > ./doc/decisions.yaml > ./decisions.yaml
退出码：0 正常 / 1 用法或校验错 / 2 门禁（closing 有未回写、clusters 有过热）
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("需要 PyYAML：pip install pyyaml")

SCHEMA = "decisions-v1"
STATUSES = ("clarify", "decided", "superseded")
DEFAULT_DECIDERS = ("用户", "甲方")
ID_RE = re.compile(r"^D-\d{4}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STALE_DAYS = 30
# 只把"整串就是一个锚"的写法当锚校验；"ADR-0020 §2.4"、"admin 门店管理→需求下单"这类说明文字不校验
ANCHOR_LIKE = re.compile(r"^(REQ-[A-Za-z0-9]+-\d+|(FIELD|FLOW|UI|OWN|ROLE|API|INT|METRIC|STATE):\S+|ADR-\d{3,4})$")
ORDER = ("id", "topic", "keywords", "domain", "status", "question", "fallback", "asked_at", "decision",
         "decided_by", "decided_at", "source", "affects", "supersedes", "superseded_by",
         "archived_to", "note")


class DecisionError(Exception):
    pass


# ---------------------------------------------------------------- 读写

def resolve_path(explicit: str | None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("XUQIU_WORKDIR")
    if env:
        return os.path.join(env, "decisions.yaml")
    for cand in ("doc/decisions.yaml", "decisions.yaml"):
        if os.path.exists(cand):
            return cand
    return "doc/decisions.yaml" if os.path.isdir("doc") else "decisions.yaml"


def empty() -> dict:
    return {"meta": {"schema": SCHEMA, "deciders": list(DEFAULT_DECIDERS)}, "decisions": []}


def load(path: str) -> dict:
    if not os.path.exists(path):
        return empty()
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("meta", {"schema": SCHEMA})
    data.setdefault("decisions", [])
    for d in data["decisions"]:
        for k in ("decided_at", "asked_at"):
            if isinstance(d.get(k), date):
                d[k] = d[k].isoformat()
    return data


def save(data: dict, path: str) -> None:
    data["decisions"] = [{k: d[k] for k in ORDER if k in d and d[k] not in (None, "", [])}
                         | {k: v for k, v in d.items() if k not in ORDER}
                         for d in data["decisions"]]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False, width=1000)
    os.replace(tmp, path)


def deciders(data: dict) -> tuple:
    return tuple(data.get("meta", {}).get("deciders") or DEFAULT_DECIDERS)


def get(data: dict, id_: str) -> dict:
    for d in data["decisions"]:
        if d.get("id") == id_:
            return d
    raise DecisionError(f"找不到 {id_}")


def next_id(data: dict) -> str:
    nums = [int(d["id"][2:]) for d in data["decisions"] if ID_RE.match(str(d.get("id", "")))]
    return f"D-{(max(nums) if nums else 0) + 1:04d}"


def live(data: dict) -> list:
    return [d for d in data["decisions"] if d.get("status") in ("clarify", "decided")]


def _list(v) -> list:
    if not v:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return [str(x).strip() for x in v if str(x).strip()]


# ---------------------------------------------------------------- 校验

def known_anchors(ws: str) -> set | None:
    """从 requirements.yaml + authority/*.yaml + _adr 收集已有锚；拿不到 authority_lint 就跳过。"""
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    try:
        import authority_lint as al  # noqa: WPS433
    except Exception:
        return None
    anchors = set()
    recs, _ = al.load_authority(os.path.join(ws, "authority"))
    anchors |= set(recs)
    req = os.path.join(ws, "requirements.yaml")
    if os.path.exists(req):
        r2, _ = al.load_requirements(req)
        anchors |= set(r2)
        anchors |= {k.split(":", 1)[1] for k in r2 if k.startswith("REQ:")}
    r3, _ = al.load_adrs(os.path.join(ws, "_adr"))
    anchors |= set(r3)
    return anchors


def validate(data: dict, ws: str | None = None) -> list:
    errs = []
    ids = [d.get("id") for d in data["decisions"]]
    by_id = {d.get("id"): d for d in data["decisions"]}
    whos = deciders(data)
    for d in data["decisions"]:
        i = d.get("id", "?")
        if not ID_RE.match(str(i)):
            errs.append(f"{i}: id 应形如 D-0001")
        if ids.count(i) > 1:
            errs.append(f"{i}: id 重复")
        st = d.get("status")
        if st not in STATUSES:
            errs.append(f"{i}: status 应为 {STATUSES} 之一")
            continue
        if not d.get("topic"):
            errs.append(f"{i}: 缺 topic")
        if st == "clarify":
            if len(str(d.get("question") or "")) < 5 or len(str(d.get("fallback") or "")) < 5:
                errs.append(f"{i}: clarify 必须写清 question 和 fallback（先按什么做）")
            for k in ("decided_by", "decided_at", "decision"):
                if d.get(k):
                    errs.append(f"{i}: clarify 不能有 {k}——拍板只准人填，拍了就改 decided")
        else:
            if d.get("decided_by") not in whos:
                errs.append(f"{i}: decided_by 必须是 {whos} 之一（AI 不能给自己署名）")
            if not DATE_RE.match(str(d.get("decided_at") or "")):
                errs.append(f"{i}: decided_at 必须是 YYYY-MM-DD")
            if len(str(d.get("decision") or "")) < 4:
                errs.append(f"{i}: decision 太短，写清口径本身")
        if st == "superseded":
            nxt = d.get("superseded_by")
            if not nxt or nxt not in by_id:
                errs.append(f"{i}: superseded 必须指向存在的 superseded_by")
        for old in _list(d.get("supersedes")):
            o = by_id.get(old)
            if not o:
                errs.append(f"{i}: supersedes 指向不存在的 {old}")
            elif o.get("status") != "superseded" or o.get("superseded_by") != i:
                errs.append(f"{i}: 取代了 {old}，但 {old} 没有标 superseded + superseded_by={i}")
    topics: dict = {}
    for d in live(data):
        topics.setdefault(str(d.get("topic", "")).strip(), []).append(d["id"])
    for t, xs in topics.items():
        if t and len(xs) > 1:
            errs.append(f"主题「{t}」同时有 {len(xs)} 条生效 {xs}——新口径要 supersede 旧的")
    if ws:
        anchors = known_anchors(ws)
        if anchors is not None:
            for d in live(data):
                for a in _list(d.get("affects")):
                    if ANCHOR_LIKE.match(a) and a not in anchors:
                        errs.append(f"{d['id']}: affects 里的锚 {a} 不存在")
    return errs


# ---------------------------------------------------------------- 写操作

def add_clarify(data, *, topic, keywords, domain, question, fallback, source="", affects=None, note=""):
    d = {"id": next_id(data), "topic": topic.strip(), "keywords": _list(keywords),
         "domain": domain, "status": "clarify", "question": question.strip(),
         "fallback": fallback.strip(), "asked_at": date.today().isoformat(),
         "source": source, "affects": _list(affects), "note": note}
    data["decisions"].append(d)
    return d


def decide(data, id_, *, by, decision, at=None, source=""):
    d = get(data, id_)
    if d.get("status") == "superseded":
        raise DecisionError(f"{id_} 已被 {d.get('superseded_by')} 取代，改那一条")
    if by not in deciders(data):
        raise DecisionError(f"--by 必须是 {deciders(data)} 之一")
    d.update(status="decided", decided_by=by, decision=decision.strip(),
             decided_at=at or date.today().isoformat())
    if source:
        d["source"] = source
    return d


def supersede(data, old_id, *, by, decision, at=None, source="", topic=None, keywords=None, affects=None):
    old = get(data, old_id)
    if old.get("status") == "superseded":
        raise DecisionError(f"{old_id} 已经被 {old.get('superseded_by')} 取代")
    if by not in deciders(data):
        raise DecisionError(f"--by 必须是 {deciders(data)} 之一")
    new = {"id": next_id(data), "topic": topic or old.get("topic"),
           "keywords": _list(keywords) or old.get("keywords", []), "domain": old.get("domain"),
           "status": "decided", "decision": decision.strip(), "decided_by": by,
           "decided_at": at or date.today().isoformat(), "source": source,
           "affects": _list(affects) or old.get("affects", []), "supersedes": [old_id]}
    old.update(status="superseded", superseded_by=new["id"])
    data["decisions"].append(new)
    return new


# ---------------------------------------------------------------- 读视图

def search(data, text, domain=None):
    t = text.lower()
    hits = []
    for d in live(data):
        if domain and d.get("domain") != domain:
            continue
        hay = " ".join([str(d.get("topic", "")), " ".join(d.get("keywords") or []),
                        str(d.get("question", "")), str(d.get("decision", ""))]).lower()
        score = sum(1 for k in (d.get("keywords") or []) if k.lower() in t) + (2 if t in hay else 0)
        if score:
            hits.append((score, d))
    hits.sort(key=lambda x: (-x[0], x[1].get("status") != "decided"))
    return [d for _, d in hits]


def render_current(data) -> str:
    rows = sorted(live(data), key=lambda d: (str(d.get("domain") or ""), d["id"]))
    n_dec = sum(1 for d in rows if d["status"] == "decided")
    L = ["# 当前生效的口径",
         "",
         f"> 由 `decisions.py current` 从 `decisions.yaml` 生成，**不要手改**。生效 {len(rows)} 条"
         f"（已拍板 {n_dec}，待拍板 {len(rows) - n_dec}）。被取代的旧口径不在这里，要追溯看 decisions.yaml。",
         "> 读法：**已拍板** 直接照做；**待拍板** 先按「先按此做」实现，并在交付说明里注明「请确认」。",
         ""]
    cur = None
    for d in rows:
        dom = d.get("domain") or "通用"
        if dom != cur:
            L += ["", f"## {dom}", "", "| 编号 | 主题 | 现行口径 | 状态 | 拍板 |", "|---|---|---|---|---|"]
            cur = dom
        if d["status"] == "decided":
            val, st, who = d["decision"], "已拍板", f"{d['decided_by']} {d['decided_at']}"
        else:
            val, st, who = f"先按此做：{d['fallback']}（问题：{d['question']}）", "待拍板", ""
        val = str(val).replace("|", "／").replace("\n", " ")
        L.append(f"| {d['id']} | {d.get('topic', '')} | {val} | {st} | {who} |")
    return "\n".join(L).rstrip() + "\n"


def waited(d, today=None) -> int | None:
    """待拍板等了多少天；没有 asked_at（老账）返回 None。"""
    a = str(d.get("asked_at") or "")
    if not DATE_RE.match(a):
        return None
    return ((today or date.today()) - date.fromisoformat(a)).days


def pending_rows(data, stale: int | None = None, today=None) -> list:
    """待拍板条目，等得最久的在前；没有登记日期的排最前（不知道等了多久，最该问）。"""
    rows = [d for d in data["decisions"] if d.get("status") == "clarify"]
    if stale is not None:
        rows = [d for d in rows if (waited(d, today) is None or waited(d, today) >= stale)]
    return sorted(rows, key=lambda d: -(waited(d, today) if waited(d, today) is not None else 10**6))


def stale_warnings(data, today=None) -> list:
    rows = pending_rows(data, STALE_DAYS, today)
    if not rows:
        return []
    undated = sum(1 for d in rows if waited(d, today) is None)
    return [f"{len(rows)} 条待拍板已等 ≥{STALE_DAYS} 天或没有登记日期（其中无日期 {undated} 条）："
            f"{', '.join(d['id'] for d in rows[:12])}{' …' if len(rows) > 12 else ''}"
            "——用 pending --md 攒一批发甲方"]


def render_pending_md(data, stale=None) -> str:
    rows = pending_rows(data, stale)
    L = ["# 待贵方确认的事项", "",
         "> 下列事项在您确认之前，我们先按「暂按此做」推进，不影响进度；您确认后如有不同，我们按您的意见调整。", "",
         "| 序号 | 事项 | 需要您确认的问题 | 暂按此做 | 您的意见 |", "|---|---|---|---|---|"]
    for n, d in enumerate(rows, 1):
        L.append(f"| {n} | {d.get('topic', '')} | {d.get('question', '')} | {d.get('fallback', '')} |  |")
    return "\n".join(L) + "\n"


def unarchived(data) -> list:
    return [d for d in data["decisions"] if d.get("status") == "decided" and not d.get("archived_to")]


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="decisions.py")
    ap.add_argument("--file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    c = sub.add_parser("current"); c.add_argument("--out")
    s = sub.add_parser("search"); s.add_argument("text"); s.add_argument("--domain")
    a = sub.add_parser("add-clarify")
    for k in ("topic", "domain", "question", "fallback"):
        a.add_argument(f"--{k}", required=True)
    a.add_argument("--keywords", default="")
    a.add_argument("--source", default="")
    a.add_argument("--affects", default="")
    a.add_argument("--note", default="")
    dc = sub.add_parser("decide"); dc.add_argument("id")
    sp = sub.add_parser("supersede"); sp.add_argument("id")
    for p in (dc, sp):
        p.add_argument("--by", required=True); p.add_argument("--decision", required=True)
        p.add_argument("--at"); p.add_argument("--source", default="")
    sp.add_argument("--topic"); sp.add_argument("--keywords"); sp.add_argument("--affects")
    pe = sub.add_parser("pending"); pe.add_argument("--md", action="store_true"); pe.add_argument("--stale", type=int)
    cl = sub.add_parser("closing"); cl.add_argument("--mark"); cl.add_argument("--to")
    cu = sub.add_parser("clusters"); cu.add_argument("--min", type=int, default=5)
    args = ap.parse_args(argv)

    path = resolve_path(args.file)
    ws = os.path.dirname(os.path.abspath(path))
    data = load(path)
    try:
        if args.cmd == "check":
            errs = validate(data, ws)
            for e in errs:
                print(f"❌ {e}")
            n = {s_: sum(1 for d in data["decisions"] if d.get("status") == s_) for s_ in STATUSES}
            print(f"{'❌' if errs else '✅'} {path}：已拍板 {n['decided']} / 待拍板 {n['clarify']} / 已取代 {n['superseded']}"
                  f"；已拍板未回写蓝图 {len(unarchived(data))}")
            for w in stale_warnings(data):
                print(f"⚠️ {w}")
            return 1 if errs else 0
        if args.cmd == "current":
            errs = validate(data, ws)
            if errs:
                for e in errs:
                    print(f"❌ {e}")
                print("决策账校验没过，先修再生成当前视图")
                return 1
            out = args.out or os.path.join(ws, "decisions-current.md")
            with open(out, "w", encoding="utf-8") as f:
                f.write(render_current(data))
            print(f"✅ 已生成 {out}")
            return 0
        if args.cmd == "search":
            for d in search(data, args.text, args.domain):
                val = d.get("decision") if d["status"] == "decided" else f"[待拍板] 先按：{d.get('fallback')}"
                print(f"{d['id']}  {d.get('topic')}  →  {val}")
            return 0
        if args.cmd == "pending":
            if args.md:
                print(render_pending_md(data, args.stale), end="")
            else:
                for d in pending_rows(data, args.stale):
                    w = waited(d)
                    print(f"{d['id']}  [{'无日期' if w is None else f'{w} 天'}]  {d.get('topic')}：{d.get('question')}  （先按：{d.get('fallback')}）")
            return 0
        if args.cmd == "closing":
            if args.mark:
                if not args.to:
                    raise DecisionError("--mark 需要 --to <回写到的锚或文档>")
                get(data, args.mark)["archived_to"] = args.to
                save(data, path)
                print(f"✅ {args.mark} 已标记回写到 {args.to}")
                return 0
            rows = unarchived(data)
            for d in rows:
                print(f"{d['id']}  {d.get('topic')}  affects={d.get('affects') or []}")
            print(f"已拍板但没回写蓝图：{len(rows)} 条")
            return 2 if rows else 0
        if args.cmd == "clusters":
            by: dict = {}
            for d in data["decisions"]:
                if d.get("status") == "clarify":
                    by.setdefault(d.get("domain") or "通用", []).append(d["id"])
            hot = {k: v for k, v in by.items() if len(v) >= args.min}
            for k, v in sorted(by.items(), key=lambda x: -len(x[1])):
                print(f"{'🔥' if k in hot else '  '} {k}: {len(v)} 条待拍板 {v}")
            if hot:
                print(f"同一块待拍板 ≥{args.min} 条：别再逐条修，把这一块升级成需求级，回 /xuqiu 追加拆解")
            return 2 if hot else 0
        # 写操作
        if args.cmd == "add-clarify":
            d = add_clarify(data, topic=args.topic, keywords=args.keywords, domain=args.domain,
                            question=args.question, fallback=args.fallback, source=args.source,
                            affects=args.affects, note=args.note)
        elif args.cmd == "decide":
            d = decide(data, args.id, by=args.by, decision=args.decision, at=args.at, source=args.source)
        else:
            d = supersede(data, args.id, by=args.by, decision=args.decision, at=args.at, source=args.source,
                          topic=args.topic, keywords=args.keywords, affects=args.affects)
        errs = validate(data)
        if errs:
            raise DecisionError("写入后校验不通过：" + "；".join(errs))
        save(data, path)
        print(f"✅ {d['id']} {d.get('topic')}（{d['status']}）")
        return 0
    except DecisionError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
