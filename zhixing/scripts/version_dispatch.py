"""Route only opted-in workspaces. Existing unversioned states always stay legacy."""
import json
import os
from pathlib import Path
import sys

RELEASE = "2026-09-22"


def option(argv, key):
    for index, value in enumerate(argv):
        if value == key and index + 1 < len(argv):
            return argv[index + 1]
        if value.startswith(key + "="):
            return value.split("=", 1)[1]
    return None


def ws_default():
    explicit = os.environ.get("ZHIXING_WORKDIR")
    if explicit:
        return Path(explicit)
    for root in (Path("doc"), Path(".")):
        if any((root / x).exists() for x in ("authority", "tickets", "requirements.yaml", "phase-plan.yaml")):
            return root
    return Path("doc")


def dispatch(script, argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        return
    explicit_state = option(args, "--state")
    explicit_ws = option(args, "--ws")
    if script == "dag_lint.py" and args and not args[0].startswith("-"):
        ws = Path(args[0]).resolve().parent
    elif explicit_ws:
        ws = Path(explicit_ws).resolve()
    elif explicit_state:
        ws = Path(explicit_state).resolve().parent.parent
    else:
        ws = ws_default().resolve()
    state_path = Path(explicit_state) if explicit_state else ws / "waves/state.json"
    try:
        if state_path.exists():
            state = json.loads(state_path.read_text())
            version = state.get("workflow_version", 1)
            if version == 1:
                return
            if version != 2 or state.get("release") != RELEASE:
                raise ValueError("不支持的工作流版本，不自动降级")
        else:
            profile = ws / "workflow.json"
            if not profile.exists():
                return
            cfg = json.loads(profile.read_text())
            if cfg.get("schema_version") != 2 or cfg.get("release") != RELEASE:
                raise ValueError("不支持的 workflow.json，不自动降级")
    except (OSError, ValueError) as exc:
        print(f"[error] 工作流版本选择失败: {exc}", file=sys.stderr)
        sys.exit(1)
    target = Path(__file__).resolve().parents[1] / "versions" / RELEASE / "scripts" / script
    if not target.is_file():
        print(f"[error] 固定版本缺失: {target}", file=sys.stderr)
        sys.exit(1)
    # Preserve argv; use a new interpreter process so legacy module globals cannot leak.
    if script == "task_state.py" and not explicit_ws:
        args = ["--ws", str(ws), *args]
    os.execv(sys.executable, [sys.executable, str(target), *args])
