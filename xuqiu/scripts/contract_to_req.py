#!/usr/bin/env python3
"""contract_to_req.py —— 签约后的合同功能清单 → requirements.yaml 骨架。

    python3 contract_to_req.py --contract biz/contract/contract.json --map "会员月租=MEM,扫码点单=ORD" \
        [--out doc/requirements.yaml] [--project 名称] [--merge]

签约后，合同附件《系统功能清单》就是有法律效力的范围（contract.json 的 features）。
需求拆解从它起步，coverage 检查才对得上合同：
  · features[] 每条 → 一条 REQ（source 指回合同，text 照抄合同里的"功能 + 说明"）
  · excluded[] 每条 → 一条 status=deferred 的 REQ（defer_to: 合同外），以后有人想做会被 coverage_lint 拦下
  · 方案、沟通记录里更细的需求，AI 再逐条追加（不同 source），不覆盖这里生成的
--map：合同里的"模块"→ REQ 域代码（= ticket.track）。没映射的模块会列出来让你补，不猜。
--merge：已有 requirements.yaml 时只追加合同里还没有的条目（按 source 去重），已有 id 不动。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml


def parse_map(s: str) -> dict:
    out = {}
    for part in filter(None, (x.strip() for x in s.split(","))):
        if "=" not in part:
            raise SystemExit(f"--map 写法：模块=域代码，逗号分隔；有问题的是「{part}」")
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip().upper()
    return out


def build(contract: dict, mapping: dict, contract_ref: str, existing: list) -> tuple[list, list]:
    missing = sorted({f["module"] for f in contract.get("features", []) if f["module"] not in mapping})
    if missing:
        return [], missing
    seen = {r.get("source") for r in existing}
    counters: dict = {}
    for r in existing:
        parts = str(r.get("id", "")).split("-")
        if len(parts) == 3 and parts[2].isdigit():
            counters[parts[1]] = max(counters.get(parts[1], 0), int(parts[2]))

    def nid(dom):
        counters[dom] = counters.get(dom, 0) + 1
        return f"REQ-{dom}-{counters[dom]:03d}"

    new = []
    for i, f in enumerate(contract.get("features", [])):
        src = f"{contract_ref}#features[{i}]"
        if src in seen:
            continue
        dom = mapping[f["module"]]
        new.append({"id": nid(dom), "source": src, "module": f["module"],
                    "text": f"{f['feature']}：{f['desc']}", "domain": dom,
                    "priority": "P0", "status": "pending",
                    "note": "合同附件《系统功能清单》原文；验收按这一条", "tickets": []})
    for i, x in enumerate(contract.get("excluded", [])):
        src = f"{contract_ref}#excluded[{i}]"
        if src in seen:
            continue
        new.append({"id": nid("OUT"), "source": src, "module": "合同外", "text": x,
                    "domain": "OUT", "priority": "P2", "status": "deferred", "defer_to": "合同外（需另签）",
                    "note": "合同第一条明确不在范围内；要做须走变更", "tickets": []})
    return new, []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--contract", required=True)
    ap.add_argument("--map", required=True)
    ap.add_argument("--out", default="doc/requirements.yaml")
    ap.add_argument("--project")
    ap.add_argument("--merge", action="store_true")
    a = ap.parse_args(argv)
    cpath = Path(a.contract)
    contract = json.loads(cpath.read_text(encoding="utf-8"))
    out = Path(a.out)
    data = {"meta": {}, "requirements": []}
    if out.exists():
        if not a.merge:
            print(f"❌ {out} 已存在；要在它基础上追加合同条目用 --merge", file=sys.stderr)
            return 1
        data = yaml.safe_load(out.read_text(encoding="utf-8")) or data
    new, missing = build(contract, parse_map(a.map), cpath.name, data.get("requirements") or [])
    if missing:
        print("❌ 这些模块没有映射到域代码，在 --map 里补上：" + "、".join(missing), file=sys.stderr)
        return 1
    meta = data.setdefault("meta", {})
    meta.setdefault("project", a.project or contract.get("project", ""))
    meta.setdefault("mode", "client")
    meta.setdefault("scale", "M")
    meta.setdefault("stack", "none")
    base = meta.setdefault("baseline", [])
    if not any(b.get("file") == cpath.name for b in base):
        base.append({"file": cpath.name, "version": contract.get("version", "V1.0"),
                     "note": "签约合同附件《系统功能清单》——范围基线"})
    doms = meta.setdefault("domains", [])
    for r in new:
        if r["domain"] not in doms:
            doms.append(r["domain"])
    data["requirements"] = (data.get("requirements") or []) + new
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    n_out = sum(1 for r in new if r["status"] == "deferred")
    print(f"✅ {out}：新增 {len(new) - n_out} 条合同内需求、{n_out} 条合同外（deferred）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
