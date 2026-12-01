#!/usr/bin/env python3
"""体检：Codex、Claude、agy、模型、密钥和路由配置。

用法：
  doctor.py            只查配置，不花钱
  doctor.py --ping     每个文本模型发一句“回复 OK”，确认密钥和模型名真能用（花极少的钱）
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def check_agy(workers: dict) -> int:
    commands = defaultdict(set)
    for worker in workers.values():
        cmd = worker.get("cmd")
        if cmd and Path(cmd[0]).name == "agy":
            program = str(Path(cmd[0]).expanduser())
            commands[program].add(worker["model"])
    bad = 0
    for program, models in commands.items():
        executable = shutil.which(program)
        if not executable:
            print(f"❌ 找不到 agy 命令：{program}")
            bad += 1
            continue
        print(f"✅ agy 命令 {executable}")
        try:
            result = subprocess.run([executable, "models"], capture_output=True, text=True,
                                    timeout=15, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"❌ agy models 执行失败：{error}")
            bad += 1
            continue
        available = set(re.findall(r"[\w-]+", result.stdout))
        for model in sorted(models):
            if model in available:
                print(f"✅ agy models：{model}")
            else:
                print(f"❌ agy models：缺少 {model}")
                bad += 1
    return bad


def check_routes(routing: dict, pool: str) -> int:
    bad = 0
    for route, spec in common.effective_routes(routing, pool).items():
        primary, fallback = common.route_workers(spec)
        for name, suffix in [(w, "") for w in primary] + [(w, "（兜底）") for w in fallback]:
            edge = f"路由 {route} → {name}{suffix}"
            worker = routing["workers"].get(name)
            if not worker:
                print(f"❌ {edge}：执行者不存在")
                bad += 1
                continue
            status = worker.get("status")
            if status in {"broken", "pending"}:
                print(f"❌ {edge}：status={status}")
                bad += 1
                continue
            if worker["kind"] == "chat":
                key = routing["providers"][worker["provider"]]["key"]
                if common.find_key(key) is None:
                    print(f"❌ {edge}：缺 {key}")
                    bad += 1
                    continue
            model = f"（{worker['model']}）" if worker.get("model") else ""
            print(f"✅ {edge}{model}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ping", action="store_true")
    a = ap.parse_args()
    routing = common.load_routing()
    pool = common.current_pool(routing)
    bad = 0

    codex = shutil.which("codex")
    if codex:
        ver = subprocess.run(["codex", "--version"], capture_output=True, text=True).stdout.strip()
        print(f"✅ codex {ver}")
    else:
        print("❌ 找不到 codex 命令")
        bad += 1
    profile = (routing["workers"].get("codex") or {}).get("profile")
    if profile:
        prof = Path.home() / ".codex" / f"{profile}.config.toml"
        print(("✅" if prof.exists() else "❌") + f" Codex profile {prof}")
        bad += not prof.exists()
    else:
        print("⚠️  routing.yaml 没给 codex 写 profile，Codex 按 ~/.codex/config.toml 跑")

    claude = shutil.which("claude")
    if claude:
        print(f"✅ claude 命令 {claude}")
    else:
        print("❌ 找不到 claude 命令")
        bad += 1
    bad += check_agy(routing["workers"])

    print(f"密钥文件 {common.KEYS_FILE}" + ("" if common.KEYS_FILE.exists() else "（不存在）"))
    for name, p in routing["providers"].items():
        has = common.find_key(p["key"]) is not None
        print(("✅" if has else "⚠️ ") + f" {name}: {p['key']} " + ("有" if has else "没有"))

    print(f"当前池：{pool}")
    ws = common.ws_dir(None)
    if (ws / common.PIN_FILENAME).is_file():
        print(common.pin_status(ws, routing) or "当前点名：无")
    bad += check_routes(routing, pool)

    if a.ping:
        for wname, wk in routing["workers"].items():
            if wk["kind"] != "chat":
                continue
            prov = routing["providers"][wk["provider"]]
            key = common.find_key(prov["key"])
            if not key:
                print(f"⏭  {wname}：没有 {prov['key']}，跳过")
                continue
            try:
                r = requests.post(prov["base_url"].rstrip("/") + "/chat/completions", timeout=60,
                                  headers={"Authorization": f"Bearer {key}"},
                                  json={"model": wk["model"], "max_tokens": 50,
                                        "messages": [{"role": "user", "content": "只回复 OK"}]})
                if r.status_code < 400:
                    print(f"✅ {wname} {wk['model']} → {r.json()['choices'][0]['message']['content']!r}")
                else:
                    print(f"❌ {wname} {wk['model']} HTTP {r.status_code}: {r.text[:200]}")
                    bad += 1
            except requests.RequestException as e:
                print(f"❌ {wname}: {e}")
                bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
