#!/usr/bin/env python3
"""公开前检查：扫仓库里要提交的文件，找个人信息和密钥。有命中就退出 1。

固定检查：本机绝对路径、邮箱、IP、常见密钥格式、私钥。
自己的名字、本机用户名、私有项目名这类词，写进仓库根目录的 .private-patterns
（一行一个正则，# 开头是注释）。这个文件被 .gitignore 忽略，不会公开。

用法：python3 scripts/check-private.py
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()

FIXED = [
    ("本机路径", r"/Users/[A-Za-z0-9._-]+|/home/(?!runner\b)[A-Za-z0-9._-]+|/Volumes/[A-Za-z0-9._-]+"),
    ("邮箱", r"[A-Za-z0-9._%+-]+@(?!(?:anthropic\.com|example\.(?:com|org|net|invalid)|users\.noreply\.github\.com|tianda\.studio)\b)"
             r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    ("IP", r"\b(?!127\.0\.0\.1\b|0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}\b"),
    ("密钥", r"\bsk-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{30,}"),
    ("私钥", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    ).stdout.decode()
    return [ROOT / name for name in out.split("\0") if name]


def patterns() -> list[tuple[str, re.Pattern]]:
    found = [(label, re.compile(rx)) for label, rx in FIXED]
    extra = ROOT / ".private-patterns"
    if extra.is_file():
        for line in extra.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                found.append(("自定义", re.compile(line)))
    return found


def main() -> int:
    pats = patterns()
    hits = 0
    for path in files():
        if path.resolve() == SELF or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel = path.relative_to(ROOT)
        for no, line in enumerate(text.splitlines(), 1):
            for label, rx in pats:
                m = rx.search(line)
                if m:
                    hits += 1
                    print(f"{rel}:{no}: [{label}] {m.group(0)}")
    if hits:
        print(f"\n发现 {hits} 处可能的个人信息或密钥。确认无误再提交。", file=sys.stderr)
        return 1
    print(f"检查了 {len(files())} 个文件，没有发现个人信息或密钥。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
