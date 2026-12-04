"""交接脚本的 CLI 行为测试，只用临时目录。"""
import io
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _run(cwd, script, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=cwd, text=True, capture_output=True,
    )


def _write_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def _write_ticket(ws, **refs):
    prompt = ws / "tickets/T-001/prompt.md"
    prompt.parent.mkdir(parents=True)
    frontmatter = yaml.safe_dump({"ticket": "T-001", **refs})
    prompt.write_text(f"---\n{frontmatter}---\n读取订单。\n", encoding="utf-8")


def test_authority_check_accepts_field_from_ssot(tmp_path):
    _write_yaml(tmp_path / "authority/field-ssot.yaml", {
        "tables": [{"table": "orders", "fields": [{"name": "id", "type": "bigint"}]}],
    })
    _write_ticket(tmp_path, blueprint_refs=["FIELD:orders.id"])

    result = _run(tmp_path, "authority_lint.py", "--ws", ".", "check")

    assert result.returncode == 0, result.stdout + result.stderr


def test_authority_check_rejects_superseded_blueprint(tmp_path):
    _write_yaml(tmp_path / "authority/flows.yaml", {
        "kind": "flow",
        "records": [
            {"id": "FLOW:legacy", "status": "superseded", "superseded_by": "FLOW:current"},
            {"id": "FLOW:current", "title": "查询订单", "status": "active"},
        ],
    })
    _write_ticket(tmp_path, blueprint_refs=["FLOW:legacy"])

    result = _run(tmp_path, "authority_lint.py", "--ws", ".", "check")

    assert result.returncode != 0
    assert "blueprint_refs 锚到已被取代的 FLOW:legacy" in result.stdout
    assert "FLOW:current" in result.stdout


def test_coverage_writes_back_ticket_claim(tmp_path):
    requirements = tmp_path / "requirements.yaml"
    requirements.write_text(
        "requirements:\n"
        "  - id: REQ-ORD-001\n"
        "    text: 查询订单\n"
        "    domain: ORD\n"
        "    priority: P0\n"
        "    status: pending\n"
        "    tickets: []\n",
        encoding="utf-8",
    )
    before = requirements.read_text(encoding="utf-8")
    _write_ticket(tmp_path, req_refs=["REQ-ORD-001"])

    result = _run(tmp_path, "coverage_lint.py", "--ws", ".", "--write-back")

    assert result.returncode == 0, result.stdout + result.stderr
    after = requirements.read_text(encoding="utf-8")
    assert "更新了 1 条 REQ" in result.stdout
    assert after == before.replace("    tickets: []", "    tickets: [T-001]")
    assert yaml.safe_load(after)["requirements"][0]["tickets"] == ["T-001"]


def test_coverage_inserts_missing_tickets_after_id(tmp_path):
    requirements = tmp_path / "requirements.yaml"
    id_line = '- id: "REQ-ORD-001" # 需求编号\r\n'
    before = (
        "requirements:\r\n"
        f"{id_line}"
        "  text: >- # 保留块标量\r\n"
        "    查询订单\r\n"
        "  priority: P0\r\n"
        "  note: {tickets: [参考]} # 无关字段"
    )
    requirements.write_bytes(before.encode("utf-8"))
    _write_ticket(tmp_path, req_refs=["REQ-ORD-001"])

    result = _run(tmp_path, "coverage_lint.py", "--ws", ".", "--write-back")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "更新了 1 条 REQ" in result.stdout
    after = requirements.read_bytes().decode("utf-8")
    assert after == before.replace(id_line, id_line + "  tickets: [T-001]\r\n")
    assert yaml.safe_load(after)["requirements"][0]["tickets"] == ["T-001"]


def test_coverage_rejects_unpersisted_write_back(tmp_path, monkeypatch, capsys):
    requirements = tmp_path / "requirements.yaml"
    _write_yaml(requirements, {"requirements": [
        {"id": "REQ-ORD-001", "priority": "P0", "tickets": []},
    ]})
    _write_ticket(tmp_path, req_refs=["REQ-ORD-001"])
    main = runpy.run_path(str(SCRIPTS / "coverage_lint.py"))["main"]

    def drop_requirements_write(path, mode="r", **kwargs):
        if Path(path) == requirements and mode == "w":
            return io.StringIO()
        return open(path, mode, **kwargs)

    monkeypatch.setitem(main.__globals__, "open", drop_requirements_write)

    assert main(["--ws", str(tmp_path), "--write-back"]) == 1
    output = capsys.readouterr()
    assert "tickets 与认领结果不一致" in output.err
    assert "可交 ②zhixing" not in output.out


def test_coverage_reports_unclaimed_requirement(tmp_path):
    _write_yaml(tmp_path / "requirements.yaml", {"requirements": [
        {"id": "REQ-ORD-001", "text": "查询订单", "priority": "P0", "status": "pending"},
        {"id": "REQ-ORD-002", "text": "取消订单", "priority": "P0", "status": "pending"},
    ]})
    _write_ticket(tmp_path, req_refs=["REQ-ORD-001"])

    result = _run(tmp_path, "coverage_lint.py", "--ws", ".", "--json", "coverage.json")

    assert result.returncode != 0
    assert "漏拆" in result.stdout
    report = json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))
    assert report["missing"] == ["REQ-ORD-002"]


@pytest.mark.parametrize("scale", ["S", "M", "L", "full", "micro", None])
def test_handoff_accepts_scale_and_documented_blueprint_omissions(tmp_path, scale):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    ws = tmp_path / "doc"
    meta = {"blueprint_omissions": ["不需要 states：订单只读，没有状态流转"]}
    if scale is not None:
        meta["scale"] = scale
    _write_yaml(ws / "requirements.yaml", {"meta": meta, "requirements": [
        {"id": "REQ-ORD-001", "text": "查询订单", "status": "pending", "priority": "P0"},
    ]})
    _write_yaml(ws / "authority/field-ssot.yaml", {
        "tables": [{"table": "orders", "fields": [{"name": "id", "type": "bigint"}]}],
    })
    _write_yaml(ws / "decisions.yaml", {"decisions": []})
    _write_ticket(ws, req_refs=["REQ-ORD-001"], blueprint_refs=["FIELD:orders.id"])
    prd = ws / "prd.md"
    prd.write_text("# PRD\n\n- 不需要 flows：只有一步查询\n\n"
                   "<!-- gen:states -->\n<!-- /gen:states -->\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("doc/prd.md、doc/decisions-current.md", encoding="utf-8")

    for script, args in (("coverage_lint.py", ("--ws", "doc")),
                         ("authority_lint.py", ("--ws", "doc", "check")),
                         ("prd_build.py", ("--ws", "doc")),
                         ("prd_build.py", ("--ws", "doc", "--check"))):
        result = _run(tmp_path, script, *args)
        assert result.returncode == 0, result.stdout + result.stderr
    assert "不需要 flows：只有一步查询" in prd.read_text(encoding="utf-8")

    result = _run(tmp_path, "doc_lint.py", "--root", ".", "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["errors"] == []
    if scale in ("full", "micro"):
        assert len(report["warnings"]) == 1
        assert f"meta.scale: {scale}" in report["warnings"][0] and "S / M / L" in report["warnings"][0]
    else:
        assert report["warnings"] == []


def _write_stale_prd(ws):
    _write_yaml(ws / "requirements.yaml", {"requirements": [{
        "id": "REQ-ORD-001", "module": "订单", "text": "查询订单", "priority": "P0", "status": "pending",
    }]})
    prd = ws / "prd.md"
    prd.write_text(
        "# PRD\n\n供店员查询订单。\n\n"
        "<!-- gen:scope -->\n旧的范围清单\n<!-- /gen:scope -->\n",
        encoding="utf-8",
    )
    return prd


def test_prd_build_refreshes_scope_and_preserves_prose(tmp_path):
    prd = _write_stale_prd(tmp_path)

    result = _run(tmp_path, "prd_build.py", "--ws", ".")

    assert result.returncode == 0, result.stdout + result.stderr
    built = prd.read_text(encoding="utf-8")
    assert built.startswith("# PRD\n\n供店员查询订单。\n\n")
    assert "| 订单 | REQ-ORD-001 | 查询订单 | P0 | 待拆 |" in built
    assert "旧的范围清单" not in built
    checked = _run(tmp_path, "prd_build.py", "--ws", ".", "--check")
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_prd_check_rejects_stale_scope_without_writing(tmp_path):
    prd = _write_stale_prd(tmp_path)
    before = prd.read_bytes()

    result = _run(tmp_path, "prd_build.py", "--ws", ".", "--check")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "生成块和结构化文件不一致" in result.stdout
    assert prd.read_bytes() == before


@pytest.mark.parametrize("args", [("--check",), ()], ids=["check", "build"])
def test_prd_rejects_invalid_apis_yaml_without_writing(tmp_path, args):
    apis = tmp_path / "authority/apis.yaml"
    apis.parent.mkdir()
    apis.write_text("records: [\n", encoding="utf-8")
    prd = tmp_path / "prd.md"
    rows = "（无）" if args else "| API:orders.list | GET /orders | 查询订单 | |"
    prd.write_text(f"# PRD\n\n<!-- gen:apis -->\n{rows}\n<!-- /gen:apis -->\n", encoding="utf-8")
    before = prd.read_bytes()

    result = _run(tmp_path, "prd_build.py", "--ws", ".", *args)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "[error]" in result.stderr
    assert "authority/apis.yaml" in result.stderr and "YAML 解析失败" in result.stderr
    assert prd.read_bytes() == before


def test_prd_check_accepts_valid_apis_yaml(tmp_path):
    _write_yaml(tmp_path / "authority/apis.yaml", {"records": [
        {"id": "API:orders.list", "title": "查询订单", "method": "GET", "path": "/orders"},
    ]})
    prd = tmp_path / "prd.md"
    before = (
        "# PRD\n\n<!-- gen:apis -->\n"
        "| 编号 | 接口 | 用途 | 错误码 |\n"
        "|---|---|---|---|\n"
        "| API:orders.list | GET /orders | 查询订单 |  |\n"
        "<!-- /gen:apis -->\n"
    ).encode("utf-8")
    prd.write_bytes(before)

    result = _run(tmp_path, "prd_build.py", "--ws", ".", "--check")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "prd.md 与结构化文件一致" in result.stdout
    assert prd.read_bytes() == before


def _write_contract(ws):
    (ws / "contract.json").write_text(json.dumps({
        "project": "订单管理",
        "features": [{"module": "订单", "feature": "查询订单", "desc": "按编号查询"}],
        "excluded": ["批量导出"],
    }, ensure_ascii=False), encoding="utf-8")


def test_coverage_writes_back_contract_requirements(tmp_path):
    _write_contract(tmp_path)
    generated = _run(tmp_path, "contract_to_req.py", "--contract", "contract.json", "--map", "订单=ORD")
    assert generated.returncode == 0, generated.stdout + generated.stderr
    ws = tmp_path / "doc"
    requirements = ws / "requirements.yaml"
    before = requirements.read_text(encoding="utf-8")
    _write_ticket(ws, req_refs=["REQ-ORD-001"])

    result = _run(tmp_path, "coverage_lint.py", "--ws", "doc", "--write-back")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "更新了 1 条 REQ" in result.stdout
    after = requirements.read_text(encoding="utf-8")
    assert after == before.replace("  tickets: []", "  tickets: [T-001]", 1)
    assert [req["tickets"] for req in yaml.safe_load(after)["requirements"]] == [["T-001"], []]


def test_contract_to_req_maps_scope_and_exclusions(tmp_path):
    _write_contract(tmp_path)

    result = _run(tmp_path, "contract_to_req.py", "--contract", "contract.json", "--map", "订单=ORD")

    assert result.returncode == 0, result.stdout + result.stderr
    data = yaml.safe_load((tmp_path / "doc/requirements.yaml").read_text(encoding="utf-8"))
    included, excluded = data["requirements"]
    assert included["domain"] == "ORD"
    assert included["source"] == "contract.json#features[0]"
    assert included["text"] == "查询订单：按编号查询"
    assert included["status"] == "pending"
    assert excluded["source"] == "contract.json#excluded[0]"
    assert excluded["text"] == "批量导出"
    assert excluded["status"] == "deferred"
    assert "合同外" in excluded["defer_to"]


def test_contract_to_req_reports_unmapped_module(tmp_path):
    _write_contract(tmp_path)

    result = _run(tmp_path, "contract_to_req.py", "--contract", "contract.json", "--map", "库存=STOCK")

    assert result.returncode != 0
    assert "没有映射到域代码" in result.stderr and "订单" in result.stderr
    assert not (tmp_path / "doc/requirements.yaml").exists()


def test_contract_to_req_defaults_to_scale_m(tmp_path):
    _write_contract(tmp_path)

    result = _run(tmp_path, "contract_to_req.py", "--contract", "contract.json", "--map", "订单=ORD")

    assert result.returncode == 0, result.stdout + result.stderr
    data = yaml.safe_load((tmp_path / "doc/requirements.yaml").read_text(encoding="utf-8"))
    assert data["meta"]["scale"] == "M"
