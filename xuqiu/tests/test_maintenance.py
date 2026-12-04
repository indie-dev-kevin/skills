"""维护期规则：决策账待拍板登记日期 + doc_lint 现状检查。只用临时目录。"""
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import decisions as dec  # noqa: E402
import doc_lint  # noqa: E402


def _ledger(rows):
    return {"meta": {"schema": dec.SCHEMA}, "decisions": rows}


def test_add_clarify_records_asked_at_and_pending_sorts_by_age():
    data = _ledger([])
    a = dec.add_clarify(data, topic="甲", keywords="", domain="X", question="问甲？", fallback="先按甲")
    assert a["asked_at"] == date.today().isoformat()
    a["asked_at"] = (date.today() - timedelta(days=40)).isoformat()
    b = dec.add_clarify(data, topic="乙", keywords="", domain="X", question="问乙？", fallback="先按乙")
    old = {"id": "D-0099", "topic": "丙", "status": "clarify", "question": "问丙？", "fallback": "先按丙"}  # 老账无日期
    data["decisions"].append(old)
    assert [d["id"] for d in dec.pending_rows(data)] == ["D-0099", a["id"], b["id"]]
    assert [d["id"] for d in dec.pending_rows(data, stale=30)] == ["D-0099", a["id"]]
    w = dec.stale_warnings(data)
    assert w and "2 条" in w[0] and "无日期 1 条" in w[0]


def _project(tmp_path, git=True):
    root = tmp_path / "p"
    (root / "doc" / "authority").mkdir(parents=True)
    (root / "doc" / "prd.md").write_text("# PRD\n现在的样子", encoding="utf-8")
    (root / "doc" / "decisions.yaml").write_text(yaml.safe_dump(_ledger([]), allow_unicode=True), encoding="utf-8")
    (root / "AGENTS.md").write_text("开工先读 doc/prd.md、doc/decisions-current.md", encoding="utf-8")
    if git:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def test_doc_lint_clean_project_passes(tmp_path):
    res = doc_lint.lint(_project(tmp_path))
    assert res["errors"] == [] and res["warnings"] == []


def test_doc_lint_flags_patches_git_and_unarchived(tmp_path):
    root = _project(tmp_path, git=False)
    (root / "doc" / "14-仓库.md").write_text("> 🔧 as-built 校准（2026-11-08）\n> - x\n正文", encoding="utf-8")
    (root / "doc" / "archive").mkdir()
    (root / "doc" / "archive" / "old.md").write_text("> 🔧 as-built 校准", encoding="utf-8")  # 历史稿不查
    data = _ledger([{"id": "D-0001", "topic": "t", "status": "decided", "decision": "到店量小于需求量也允许确认到店",
                     "decided_by": "甲方", "decided_at": "2026-11-01"}])
    (root / "doc" / "decisions.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    res = doc_lint.lint(root)
    codes = [e[:2] for e in res["errors"]]
    assert codes == ["E1", "E2", "E3"], res["errors"]
    assert "14-仓库.md×1" in res["errors"][0] and "old.md" not in res["errors"][0]


def test_doc_lint_warns_multi_tree_and_clutter(tmp_path):
    root = _project(tmp_path)
    (root / "doc-phase2").mkdir()
    (root / "doc-phase2" / "requirements.yaml").write_text("requirements:\n  - id: REQ-A-001\n    decided_by: 甲方\n", encoding="utf-8")
    (root / "doc" / "daily").mkdir()
    (root / "doc" / "fix.py").write_text("print(1)", encoding="utf-8")
    res = doc_lint.lint(root)
    assert res["errors"] == []
    w = " ".join(res["warnings"])
    assert "doc-phase2" in w and "decided_*" in w and "脚本 1 个" in w and "daily" in w
