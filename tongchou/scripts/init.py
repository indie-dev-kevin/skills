#!/usr/bin/env python3
"""在项目里建统筹工作目录 .tongchou/（目标卡、计划、进度、runs/）。已有的文件不覆盖。

用法：init.py [项目根，默认当前目录]
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def main() -> int:
    ws = common.ws_dir(sys.argv[1] if len(sys.argv) > 1 else None)
    (ws / "runs").mkdir(parents=True, exist_ok=True)
    tpl = common.SKILL_ROOT / "templates"
    for name in ["goal.md", "plan.md", "state.md"]:
        dst = ws / name
        if dst.exists():
            print(f"已有 {dst}")
        else:
            shutil.copy(tpl / name, dst)
            print(f"新建 {dst}")
    gi = ws / ".gitignore"
    if not gi.exists():
        gi.write_text("runs/*.log\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
