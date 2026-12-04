#!/usr/bin/env python3
"""yanshou 自测：只用临时目录和 fake 适配器。python3 test_yanshou.py -q"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(HERE, "yanshou.py")


class Project:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "doc"))
        os.makedirs(os.path.join(self.root, "qa", "regression"))
        self.sheet = os.path.join(self.root, "fake-sheet.json")
        self.img = os.path.join(self.root, "src.png")
        with open(self.img, "wb") as f:
            f.write(b"\x89PNG fake image bytes")
        cfg = {"release": "2026-11-24", "platform": "fake", "sheet": "验收问题", "fake_path": self.sheet}
        self.write("doc/yanshou.json", json.dumps(cfg, ensure_ascii=False))
        self.write("doc/decisions.yaml", "- id: D-007\n  topic: 存栏口径\n")
        r = self.run("init", "--title", "测试")
        assert r["status"] == "created", r

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def sheet_data(self):
        with open(self.sheet, encoding="utf-8") as f:
            return json.load(f)

    def set_row(self, row, images=None, **cells):
        d = self.sheet_data()
        letters = {"date": "B", "reporter": "C", "module": "D", "desc": "E", "client_reply": "H", "recheck": "I", "ai_write": "G"}
        r = d["rows"].setdefault(str(row), {})
        for k, v in cells.items():
            r[letters[k]] = v
        if images is not None:
            d["images"][str(row)] = images
        with open(self.sheet, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)

    def raw(self, *args):
        return subprocess.run([sys.executable, CLI, "--root", self.root] + list(args), capture_output=True, text=True)

    def run(self, *args, code=None):
        r = self.raw(*args)
        if code is not None:
            assert r.returncode == code, (args, r.returncode, r.stdout, r.stderr)
        elif r.returncode not in (0, 3):
            raise AssertionError(f"{args} exit {r.returncode}: {r.stderr}")
        return json.loads(r.stdout) if r.stdout.strip() else {}

    def refused(self, *args):
        r = self.raw(*args)
        assert r.returncode == 1, (args, r.returncode, r.stdout)
        return r.stderr

    def restate(self, text, shot=""):
        return self.write("work/restate.json", json.dumps({"text": text, "shot_details": shot}, ensure_ascii=False))

    def ev(self, name, text="ok"):
        return self.write(f"qa/yanshou/evidence/{name}", text)

    def key_of(self, row):
        return self.run("show", "--row", str(row))["entries"][0]["key"]


RESTATE = "在入栏页面提交一头猪后，列表没有刷新，需要手动下拉才看到新记录；期望提交后立即出现在列表顶部"


class T(unittest.TestCase):
    def setUp(self):
        self.p = Project()

    def tearDown(self):
        self.p.tmp.cleanup()

    def triage(self, key, cls, shot="截图里右上角显示红色提示网络超时，且列表停在第二页"):
        self.p.run("ledger", "set", "--key", key, "--class", cls, "--restate-file", self.p.restate(RESTATE, shot),
                   "--stage", "triaged", code=0)

    def to_deployed(self, key, cls="bug"):
        self.triage(key, cls)
        self.p.run("ledger", "set", "--key", key, "--stage", "fixing", code=0)
        self.p.run("ledger", "set", "--key", key, "--stage", "fixed", "--evidence", self.p.ev("merge.txt"), code=0)
        extra = ["--regression", self.p.write("qa/regression/test_r.py", "def test(): pass")] if cls == "bug" else []
        self.p.run("ledger", "set", "--key", key, "--stage", "verified", "--evidence", self.p.ev("accept.txt"), *extra, code=0)
        self.p.run("ledger", "set", "--key", key, "--audit", "PASS", "--audit-report", self.p.ev("qa.txt"), code=0)
        self.p.run("ledger", "set", "--key", key, "--stage", "deployed", "--deploy-log", self.p.ev("deploy.txt"), code=0)

    def test_pull_creates_entries_and_fetches_images(self):
        self.p.set_row(2, desc="入栏后列表不刷新", reporter="张三", images=[self.p.img])
        self.p.set_row(3, desc="")  # 空行跳过
        r = self.p.run("pull")
        self.assertEqual(len(r["new"]), 1)
        e = self.p.run("show", "--row", "2")["entries"][0]
        self.assertEqual(e["stage"], "new")
        self.assertEqual(len(e["shots"]), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.p.root, e["shots"][0]["path"])))
        self.assertEqual(self.p.run("next")["action"], "triage")

    def test_next_asks_pull_first(self):
        self.assertEqual(self.p.run("next")["action"], "pull")

    def test_triage_needs_restate_and_shot_details(self):
        self.p.set_row(2, desc="入栏后列表不刷新", images=[self.p.img])
        self.p.run("pull")
        k = self.p.key_of(2)
        err = self.p.refused("ledger", "set", "--key", k, "--class", "bug", "--restate-file",
                             self.p.restate(RESTATE, ""), "--stage", "triaged")
        self.assertIn("shot_details", err)
        err = self.p.refused("ledger", "set", "--key", k, "--class", "bug", "--restate-file",
                             self.p.restate("入栏后列表不刷新入栏后列表不刷新入栏后列表不刷新入栏后列表不刷新", "截图右上角红色网络超时提示"), "--stage", "triaged")
        self.assertIn("照抄", err)
        self.triage(k, "bug")

    def test_stage_and_class_enum_enforced(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.assertIn("class 只能是", self.p.refused("ledger", "set", "--key", k, "--class", "大概是bug"))
        self.assertIn("stage 只能是", self.p.refused("ledger", "set", "--key", k, "--stage", "已改已验(本机)"))
        self.assertIn("不能用 ledger set", self.p.refused("ledger", "set", "--key", k, "--stage", "confirmed"))
        self.assertIn("不允许 new → fixing", self.p.refused("ledger", "set", "--key", k, "--stage", "fixing"))

    def test_bug_needs_regression_and_audit_before_deploy(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.triage(k, "bug")
        self.p.run("ledger", "set", "--key", k, "--stage", "fixing", code=0)
        self.assertIn("evidence", self.p.refused("ledger", "set", "--key", k, "--stage", "fixed"))
        self.p.run("ledger", "set", "--key", k, "--stage", "fixed", "--evidence", self.p.ev("m.txt"), code=0)
        self.assertIn("regression", self.p.refused("ledger", "set", "--key", k, "--stage", "verified", "--evidence", self.p.ev("a.txt")))
        outside = self.p.write("tests/test_x.py", "x")
        self.assertIn("qa/regression", self.p.refused("ledger", "set", "--key", k, "--regression", outside))
        self.p.run("ledger", "set", "--key", k, "--stage", "verified",
                   "--regression", self.p.write("qa/regression/test_r.py", "x"), code=0)
        self.assertEqual(self.p.run("next")["action"], "audit")
        self.assertIn("PASS", self.p.refused("ledger", "set", "--key", k, "--stage", "deployed", "--deploy-log", self.p.ev("d.txt")))
        self.p.run("ledger", "set", "--key", k, "--audit", "FAIL", "--audit-report", self.p.ev("q.txt"), code=0)
        self.assertIn("PASS", self.p.refused("ledger", "set", "--key", k, "--stage", "deployed", "--deploy-log", self.p.ev("d.txt")))
        self.p.run("ledger", "set", "--key", k, "--audit", "PASS", "--audit-report", self.p.ev("q2.txt"), code=0)
        self.assertEqual(self.p.run("next")["action"], "deploy")
        self.p.run("ledger", "set", "--key", k, "--stage", "deployed", "--deploy-log", self.p.ev("d.txt"), code=0)
        n = self.p.run("next")
        self.assertEqual((n["action"], n["items"][0]["kind"]), ("writeback", "已处理"))

    def test_writeback_three_kinds_only(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.to_deployed(k)
        self.assertIn("现在不能写「未解决」", self.p.refused("writeback", "--row", "2", "--kind", "未解决", "--text", "未解决：因为某某原因还没有完成修复工作"))
        self.assertIn("kind 只能是", self.p.refused("writeback", "--row", "2", "--kind", "已收到", "--text", "已收到：处理中"))
        self.assertIn("开头", self.p.refused("writeback", "--row", "2", "--kind", "已处理", "--text", "修好了，请复测入栏页面"))
        self.assertIn("换行", self.p.refused("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：提交后列表自动刷新\n请复测"))
        self.assertIn("进度", self.p.refused("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：处理中，提交后列表会自动刷新"))
        r = self.p.run("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：提交后列表自动刷新到顶部；请在入栏页提交一头后看列表", code=0)
        self.assertTrue(r["readback_ok"])
        self.assertEqual(self.p.sheet_data()["writes"][-1][1], "G")
        self.assertEqual(self.p.run("show", "--key", k)["stage"], "written_back")

    def test_readback_mismatch_fails(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.to_deployed(k)
        d = self.p.sheet_data()
        d["drop_writes"] = True
        with open(self.p.sheet, "w") as f:
            json.dump(d, f)
        err = self.p.refused("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：提交后列表自动刷新到顶部；请复测")
        self.assertIn("回读不一致", err)
        self.assertFalse(self.p.run("show", "--key", k)["writeback"]["readback_ok"])

    def test_recheck_confirm_and_reopen(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.to_deployed(k)
        self.p.run("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：提交后列表自动刷新到顶部；请复测", code=0)
        self.p.set_row(2, recheck="仍有问题")
        r = self.p.run("pull")
        self.assertEqual(r["reopened"], [k])
        e = self.p.run("show", "--key", k)
        self.assertEqual((e["stage"], e["reopen_count"]), ("reopened", 1))
        self.assertIsNotNone(e["audit"])
        self.p.run("ledger", "set", "--key", k, "--stage", "triaged", code=0)
        self.assertIsNone(self.p.run("show", "--key", k)["audit"])  # 旧复核作废
        self.p.run("ledger", "set", "--key", k, "--stage", "fixing", code=0)
        self.p.run("ledger", "set", "--key", k, "--stage", "fixed", "--evidence", self.p.ev("m2.txt"), code=0)
        self.p.run("ledger", "set", "--key", k, "--stage", "verified", "--evidence", self.p.ev("a2.txt"), code=0)
        self.p.run("ledger", "set", "--key", k, "--audit", "PASS", "--audit-report", self.p.ev("q3.txt"), code=0)
        self.p.run("ledger", "set", "--key", k, "--stage", "deployed", "--deploy-log", self.p.ev("d2.txt"), code=0)
        self.p.run("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：改为提交成功后强制重新查询；请复测", code=0)
        r = self.p.run("pull")  # 甲方没动"复测"列：不算再提
        self.assertEqual(r["reopened"], [])
        self.p.set_row(2, recheck="确认")
        r = self.p.run("pull")
        self.assertEqual(r["confirmed"], [k])
        self.assertEqual(self.p.run("next")["action"], "acceptance_complete")

    def test_second_reopen_forces_root_cause(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        for i in range(2):
            if i:
                self.p.run("ledger", "set", "--key", k, "--stage", "triaged", code=0)
                for st, extra in (("fixing", []), ("fixed", ["--evidence", self.p.ev(f"m{i}.txt")]),
                                  ("verified", ["--evidence", self.p.ev(f"a{i}.txt")])):
                    self.p.run("ledger", "set", "--key", k, "--stage", st, *extra, code=0)
                self.p.run("ledger", "set", "--key", k, "--audit", "PASS", "--audit-report", self.p.ev(f"q{i}.txt"), code=0)
                self.p.run("ledger", "set", "--key", k, "--stage", "deployed", "--deploy-log", self.p.ev(f"d{i}.txt"), code=0)
            else:
                self.to_deployed(k)
            self.p.set_row(2, recheck="")
            self.p.run("pull")
            self.p.run("writeback", "--row", "2", "--kind", "已处理", "--text", f"已处理：第{i + 1}次修复，提交后刷新列表；请复测", code=0)
            self.p.set_row(2, recheck="仍有问题", client_reply=f"还是不行{i}")
            self.p.run("pull")
        self.assertEqual(self.p.run("next")["action"], "root_cause")

    def test_clarify_flow(self):
        self.p.set_row(2, desc="存栏数和报表对不上")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.triage(k, "clarify", shot="截图里报表显示 158，首页卡片显示 162，差 4 头")
        self.assertIn("决策账", self.p.refused("ledger", "set", "--key", k, "--stage", "clarify", "--decision", "D-999",
                                             "--question", "死淘是否计入期末存栏？两种做法结果不同"))
        self.p.run("ledger", "set", "--key", k, "--stage", "clarify", "--decision", "D-007",
                   "--question", "死淘是否计入期末存栏？计入=158，不计入=162；先按不计入做", code=0)
        n = self.p.run("next")
        self.assertEqual((n["action"], n["items"][0]["kind"]), ("writeback", "待您确认"))
        self.p.run("writeback", "--row", "2", "--kind", "待您确认",
                   "--text", "待您确认：死淘是否计入期末存栏？计入是 158，不计入是 162；目前先按不计入显示", code=0)
        self.assertEqual(self.p.run("next")["action"], "wait_client")
        self.p.set_row(2, client_reply="计入")
        r = self.p.run("pull")
        self.assertEqual(r["reply_new"], [k])
        self.assertEqual(self.p.run("next")["action"], "answer")
        self.assertIn("class 要定为", self.p.refused("ledger", "set", "--key", k, "--reply-seen", "--stage", "fixing"))
        self.p.run("ledger", "set", "--key", k, "--reply-seen", "--class", "bug", "--stage", "fixing", code=0)
        self.assertEqual(self.p.run("next")["action"], "fix")

    def test_wont_do_writes_unresolved_with_reason(self):
        self.p.set_row(2, desc="希望支持蓝牙秤自动读数")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.triage(k, "device", shot="截图是一台蓝牙电子秤的产品照片和型号")
        self.assertIn("blocked-reason", self.p.refused("ledger", "set", "--key", k, "--stage", "wont_do"))
        self.p.run("ledger", "set", "--key", k, "--stage", "wont_do",
                   "--blocked-reason", "该型号秤不开放蓝牙协议，厂商未提供 SDK", code=0)
        self.assertIn("太短", self.p.refused("writeback", "--row", "2", "--kind", "未解决", "--text", "未解决：没有SDK"))
        self.p.run("writeback", "--row", "2", "--kind", "未解决",
                   "--text", "未解决：这款秤不开放蓝牙协议，厂商也没有提供开发包；如果能换成支持开放协议的型号可以接入", code=0)
        self.p.set_row(2, recheck="确认")
        self.p.run("pull")
        self.assertEqual(self.p.run("next")["action"], "acceptance_complete")

    def test_not_a_bug_needs_repro_and_audit(self):
        self.p.set_row(2, desc="看不到删除按钮")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.triage(k, "not_a_bug", shot="截图登录账号是普通饲养员，页面右上角没有删除按钮")
        self.assertIn("复现证据", self.p.refused("ledger", "set", "--key", k, "--stage", "not_a_bug"))
        self.p.run("ledger", "set", "--key", k, "--stage", "not_a_bug", "--evidence", self.p.ev("perm.txt"), code=0)
        self.assertEqual(self.p.run("next")["action"], "audit")
        self.assertIn("不能写", self.p.refused("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：普通饲养员没有删除权限，这是设计如此"))
        self.p.run("ledger", "set", "--key", k, "--audit", "PASS", "--audit-report", self.p.ev("q.txt"), code=0)
        self.p.run("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：删除只开放给场长角色，饲养员账号看不到是设计如此；请用场长账号复测", code=0)

    def test_split_row_needs_all_parts_done(self):
        self.p.set_row(2, desc="列表不刷新，另外按钮颜色太浅")
        self.p.run("pull")
        k = self.p.key_of(2)
        k2 = self.p.run("ledger", "split", "--key", k, code=0)["key"]
        self.to_deployed(k)
        self.triage(k2, "ui")
        self.assertIn("还在处理", self.p.refused("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：列表已刷新，按钮颜色已加深"))
        self.to_deployed_from_triaged(k2, "ui")
        self.p.run("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：列表提交后自动刷新；按钮改为主色；请复测", code=0)
        stages = {e["key"]: e["stage"] for e in self.p.run("show", "--row", "2")["entries"]}
        self.assertEqual(stages, {k: "written_back", k2: "written_back"})

    def to_deployed_from_triaged(self, key, cls):
        self.p.run("ledger", "set", "--key", key, "--stage", "fixing", code=0)
        self.p.run("ledger", "set", "--key", key, "--stage", "fixed", "--evidence", self.p.ev(key + "m.txt"), code=0)
        self.p.run("ledger", "set", "--key", key, "--stage", "verified", "--evidence", self.p.ev(key + "a.png"), code=0)
        self.p.run("ledger", "set", "--key", key, "--audit", "PASS", "--audit-report", self.p.ev(key + "q.txt"), code=0)
        self.p.run("ledger", "set", "--key", key, "--stage", "deployed", "--deploy-log", self.p.ev(key + "d.txt"), code=0)

    def test_tweak_needs_cr_and_ticket(self):
        self.p.set_row(2, desc="出栏单希望加一个备注字段")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.triage(k, "tweak", shot="截图是出栏单表单，红框圈出了表单底部的空白区域")
        self.assertIn("--decision", self.p.refused("ledger", "set", "--key", k, "--stage", "fixing"))
        self.p.run("ledger", "set", "--key", k, "--cr", "CR-20261124-01", "--stage", "fixing", code=0)
        self.p.run("ledger", "set", "--key", k, "--stage", "fixed", "--evidence", self.p.ev("m.txt"), code=0)
        self.assertIn("--ticket", self.p.refused("ledger", "set", "--key", k, "--stage", "verified", "--evidence", self.p.ev("a.txt")))
        self.p.run("ledger", "set", "--key", k, "--ticket", "T-031", "--stage", "verified", code=0)

    def test_client_edits_description(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.to_deployed(k)
        self.p.run("writeback", "--row", "2", "--kind", "已处理", "--text", "已处理：提交后列表自动刷新到顶部；请复测", code=0)
        self.p.set_row(2, desc="入栏后列表不刷新，出栏也一样")
        r = self.p.run("pull")
        self.assertEqual(r["changed"], [k])
        self.assertEqual(r["new"], [])
        e = self.p.run("show", "--key", k)
        self.assertEqual(e["stage"], "reopened")
        self.assertEqual(self.p.run("next")["action"], "triage")

    def test_row_moved_keeps_identity(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        d = self.p.sheet_data()
        d["rows"]["5"] = d["rows"].pop("2")
        with open(self.p.sheet, "w") as f:
            json.dump(d, f, ensure_ascii=False)
        r = self.p.run("pull")
        self.assertEqual((r["moved"], r["new"]), ([k], []))
        self.assertEqual(self.p.run("show", "--key", k)["row"], 5)

    def test_accept_risk_and_report(self):
        self.p.set_row(2, desc="入栏后列表不刷新")
        self.p.run("pull")
        k = self.p.key_of(2)
        self.triage(k, "bug")
        self.p.run("ledger", "set", "--key", k, "--ticket", "T-004", "--req", "REQ-PIG-003.a", code=0)
        self.assertIn("30 字", self.p.refused("accept-risk", "--key", k, "--by", "用户", "--note", "先这样"))
        self.p.run("accept-risk", "--key", k, "--by", "用户", "--note", "甲方同意二期再做实时刷新，本期手动下拉刷新可以接受，已在群里确认", code=0)
        rep = self.p.run("report")
        self.assertEqual(rep["escapes_by_ticket"]["T-004"][0]["req"], "REQ-PIG-003.a")
        self.assertEqual(self.p.run("next")["action"], "acceptance_complete")

    def test_config_validation(self):
        self.p.write("doc/yanshou.json", json.dumps({"release": "2026-11-24", "platform": "kdocs", "sheet": "x",
                                                    "url": "https://www.kdocs.cn/l/abc"}))
        self.assertIn("金山", self.p.refused("check"))
        self.p.write("doc/yanshou.json", json.dumps({"release": "2026-11-24", "platform": "fake", "sheet": "x",
                                                    "columns": {"desc": "E", "ai_write": "E", "client_reply": "H", "recheck": "I"}}))
        self.assertIn("同一列", self.p.refused("check"))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a != "-q"], verbosity=1 if "-q" in sys.argv else 2)
