"""用本地 Git 仓库验证签名条目和软件案例共用的审核、登记、收尾流程。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from tests.groom_fixtures import (commit_all, copy_inline_prompt, git, init_repo, inline_result,
                                  run_py, snapshot_meta,
                                  write_case, write_draft, write_json)
from tests.test_hardware_p1 import entry, _write
from groom_common import canonical_content_sha, load_assessment
from groom_entry import execute
from groom_recheck import _entry_conflicts, _missing_entries, local_records, submission_delta
from groom_signature import STOP, replay_pairs

KEY = "hardware@hw-link"
PR = "https://github.com/example/fixture/pull/1"


class EntryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="groom-entry-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = init_repo(self.base / "repo")
        copy_inline_prompt(self.repo)
        self.inbox = self.repo / "postmortems/inbox"
        self.inbox.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ROOT / "domain-packs", self.repo / "domain-packs")
        path = self.repo / "docs/spec/case-schema.md"
        path.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "docs/spec/case-schema.md", path)
        self.old = entry("hw-base", sig=r"Optical\s+OverTemp", sample="Optical OverTemp")
        self.original = _write(self.repo, "knowledge/hardware/link/hw-base.yaml", self.old)
        self.commit = commit_all(self.repo)
        self.data = entry("hw-link", sig="LINK_ALARM", sample="LINK_ALARM")
        self.data["draft"] = {"note": "local-only"}
        self.draft = _write(self.inbox, "hw-link.entry.yaml", self.data)
        self.report = self.inbox / "hw-link-postmortem.md"
        self.report.write_text("local-only 现场摘录，LINK_ALARM 后确认链路故障。", encoding="utf-8")
        self.target = self.repo / "knowledge/hardware/link/hw-link.yaml"
        self.meta = write_json(self.base / "meta.json", snapshot_meta(self.repo, ref=self.commit))
        self.orders = self.base / "work.json"
        self.results = self.base / "results"

    def cli(self, script, *args, ok=True):
        p = run_py(self.repo, f"scripts/groom_{script}.py", *map(str, args))
        self.assertEqual(p.returncode == 0, ok, f"{script} {args}\n{p.stdout}\n{p.stderr}")
        return p.stdout if ok else p.stdout + p.stderr

    def generate(self, *args):
        self.cli("candidates", "--snapshot", self.meta, "--out", self.orders, *(args or ["--all"]))
        return json.loads(self.orders.read_text(encoding="utf-8"))["orders"]

    @staticmethod
    def review(order):
        return {"schema": "groom-causal/v2",
                "coverage": {"scope": "full", "checked": "设备、故障时间、换件条件", "omissions": []},
                "links": [{"field": k, "claim_ref": list(range(1, len(v) + 1)), "source_ref": 1,
                           "verdict": "supported", "reason": "同一时段的端口告警和处置记录一致"}
                          for k, v in order["claims"].items()]}

    def assess(self, verdict="supported", ok=True, **extra):
        for order in self.generate():
            d = order["draft"]
            self.assertNotIn("candidates", order)
            write_json(self.results / (d["draft_key"] + ".result.json"), {
                "draft_key": d["draft_key"], "work_order_id": order["work_order_id"],
                "draft_sha256": d["case_sha256"], "snapshot_commit": order["snapshot"]["commit"],
                "reason": "核对设备日志和处置记录", "evidence": ["复盘第 1 行"],
                "verdict": verdict, "causal_review": self.review(order), **extra})
        return self.cli("record", "--snapshot", self.meta, "--work-orders", self.orders,
                        "--results-dir", self.results, "--report", ok=ok)

    def decide(self, action, key=KEY, ok=True, note=""):
        return self.cli("decide", "--draft-key", key, "--decision", action, "--note", note, ok=ok)

    def test_three_levels_scope_check_and_changed_source(self):
        self.report.write_text("有计数换盘，否则换背板。", encoding="utf-8")
        self.data["cases"][0]["actions"] = [
            {"do": "有计数换盘", "severity": "service-affecting"},
            {"do": "否则换背板", "severity": "service-affecting"}]
        _write(self.inbox, self.draft, self.data)
        order = self.generate("--all", "--inline")[0]
        self.assertNotIn("candidates", order)
        review = self.review(order)
        review["links"][0].update(verdict="advisory", reason="可补充计数名")
        self.assertIn("[仅提示]", self.assess(causal_review=review))
        self.assertEqual(load_assessment(self.inbox, KEY)["assessment"]["recommendation"], "add")
        review["links"][1].update(verdict="needs_review", reason="请确认计数周期")
        out = self.assess(causal_review=review)
        self.assertIn("[人工确认]", out)
        self.assertIn("[仅提示]", out)
        pending = load_assessment(self.inbox, KEY)["assessment"]
        self.assertNotIn("target", pending["check"])
        self.decide("add", ok=False, note="按推荐")
        self.decide("confirm_scope", ok=False)
        self.assertIn("新增条目", self.decide("confirm_scope", note="限本次上电周期"))
        self.cli("entry", "--draft-key", KEY, "--apply", ok=False)
        self.decide("add")
        self.assess(causal_review=review)
        self.cli("entry", "--draft-key", KEY)
        review["coverage"]["omissions"] = ["遗漏有计数时换盘的分支"]
        out = self.assess(causal_review=review)
        for label in ("强制拦截", "人工确认", "仅提示"):
            self.assertIn(f"[{label}]", out)
        self.assertEqual(load_assessment(self.inbox, KEY)["assessment"]["causal_level"], "block")
        self.decide("confirm_scope", ok=False, note="不能越过拦截")
        self.decide("add", ok=False)
        self.cli("entry", "--draft-key", KEY, "--apply", ok=False)
        review["coverage"]["omissions"] = []
        self.assess(causal_review=review)
        self.report.write_text("换件条件已更新", encoding="utf-8")
        self.decide("confirm_scope", ok=False, note="原条件")
        self.assertFalse(self.target.exists())

    def test_quote_correction_invalid_response_and_pointer_only(self):
        order = self.generate()[0]
        review = self.review(order)
        review["links"][1]["source_ref"] = 999
        self.assertIn("修正引文", self.assess(causal_review=review))
        a = load_assessment(self.inbox, KEY)["assessment"]
        self.assertTrue(a["quote_issues"])
        self.assertFalse(a["causal_issues"])
        self.decide("add", ok=False)
        self.assertIn("修正审核返回", self.assess(causal_review=None, ok=False))
        self.decide("add", ok=False)
        review["links"][1]["source_ref"] = 1
        self.assertIn("新增条目", self.assess(causal_review=review))
        self.decide("add")
        self.report.write_text("已结单", encoding="utf-8")
        self.assertIn("修正引文", self.assess(causal_review=review))
        self.decide("add", ok=False)
        self.draft.write_text("cases: [", encoding="utf-8")
        row = json.loads(self.cli("status", "--json"))["drafts"][0]
        self.assertTrue(row["stale"])
        self.assertIn("请重评", str(row["stale_reasons"]))
        self.decide("add", ok=False)

    def test_variant_and_secondary_actions_need_own_evidence(self):
        case = self.data["cases"][0]
        case["variants"] = [{"platforms": ["A5"], "actions": [
            {"severity": "service-affecting", "do": "隔离"},
            {"severity": "service-affecting", "do": "更换"}]}]
        _write(self.inbox, self.draft, self.data)
        order = self.generate()[0]
        self.assertEqual(order["claims"]["variants.1.actions"], ["隔离", "更换"])
        review = self.review(order)
        review["links"][-1]["claim_ref"] = [1]
        self.assertIn("分支未核对", self.assess(causal_review=review))
        self.decide("add", ok=False)
        self.assess()
        self.decide("add")
        case["signature"]["primary"] = "NEW_ALARM"
        _write(self.inbox, self.draft, self.data)
        self.cli("entry", "--draft-key", KEY, "--apply", ok=False)

    def test_unmatched_branch_requires_confirmation_and_counts_are_separate(self):
        self.report.write_text("检查 SMART 计数：Reallocated_Sectors_Count、Offline_Uncorrectable。"
                               "有计数换盘，否则换背板。", encoding="utf-8")
        self.data["cases"][0]["actions"][0]["do"] = "换背板"
        _write(self.inbox, self.draft, self.data)
        self.assess()
        args = ["--snapshot", self.meta, "--work-orders", self.orders, "--results-dir", self.results, "--json"]
        summary = json.loads(self.cli("record", *args))
        self.assertEqual(summary["entry_counts"], {"block": 0, "review": 1, "advisory": 0,
                                                  "quote_errors": 0, "invalid_results": 0, "check_failures": 0})
        self.assertIn("分支", str(summary["drafts"][0]["assessment"]["causal_questions"]))
        self.decide("add", ok=False)
        review = self.review(self.generate()[0])
        review["coverage"]["omissions"] = ["缺少有计数时换盘的分支"]
        review["links"][0]["source_ref"] = 999
        self.assess(causal_review=review)
        counts = json.loads(self.cli("record", *args))["entry_counts"]
        self.assertEqual((counts["block"], counts["review"], counts["quote_errors"]), (1, 0, 1))
        self.decide("confirm_scope", ok=False, note="不能跳过关键分支")

    def test_writer_policy_applies_without_groom(self):
        self.old["cases"][0]["verified"] = False
        _write(self.repo, self.original, self.old)
        self.old["cases"][0]["verified"] = True
        draft = _write(self.inbox, "hw-base.entry.yaml", self.old)
        for flags in (["--check"], []):
            p = run_py(self.repo, "scripts/promote_entry_draft.py", str(draft),
                       "--root", str(self.repo), "--update", *flags)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("待核实", p.stderr)
            self.data["cases"][0]["actions"] = [{"severity": "data-loss-risk", "do": "复位"}]
            _write(self.inbox, self.draft, self.data)
            p = run_py(self.repo, "scripts/promote_entry_draft.py", str(self.draft),
                       "--root", str(self.repo), *flags)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(STOP, p.stderr)
            self.assertFalse(self.target.exists())

    def test_add_register_and_close(self):
        self.assess()
        self.assertIn("新增条目", self.cli("status", "--decision-prompt"))
        self.cli("entry", "--draft-key", KEY, "--apply", ok=False)
        self.decide("add")
        self.cli("entry", "--draft-key", KEY)
        self.assertFalse(self.target.exists())
        self.cli("entry", "--draft-key", KEY, "--apply")
        self.assertNotIn("draft", yaml.safe_load(self.target.read_text(encoding="utf-8")))
        head = commit_all(self.repo)
        args = ["--draft-key", KEY, "--base", self.commit, "--head", head]
        brief = self.cli("brief", *args)
        self.assertIn("sample_log", brief)
        self.assertNotIn("local-only", brief)
        self.cli("recheck", *args, "--pr-url", PR)
        ledger = self.inbox / ".groom/pr-state.json"
        pr = json.loads(ledger.read_text(encoding="utf-8"))
        pr["prs"][KEY]["state"] = "merged"
        write_json(ledger, pr)
        self.data.pop("draft")
        self.data["family"] = "审核后篡改"
        _write(self.repo, self.target, self.data)
        bad = commit_all(self.repo)
        self.assertIn("content-mismatch", self.cli("recheck", *args[:-1], bad, ok=False))
        close = ["--draft-key", KEY, "--pr-url", PR, "--pr-head", head, "--apply", "--base-ref", "main"]
        self.cli("close_after_merge", *close, "--merge", bad, ok=False)
        self.assertTrue(self.draft.exists())
        self.cli("close_after_merge", *close, "--merge", head)
        self.assertFalse(self.draft.exists())
        self.assertTrue((self.inbox / ".done" / KEY / self.report.name).exists())

    def test_mixed_and_explicit(self):
        write_case(self.repo, "knowledge/common/interrupt/BASE.yaml", cid="BASE")
        software = write_draft(self.repo, key="hw-link", cid="NEW")
        case = yaml.safe_load(software.read_text(encoding="utf-8"))
        case["cases"][0]["related_entries"] = ["hw-link"]
        _write(self.inbox, software, case)
        p = run_py(self.repo, "scripts/build_index.py")
        self.assertEqual(p.returncode, 0, p.stderr)
        base = commit_all(self.repo)
        write_json(self.meta, snapshot_meta(self.repo, ref=base))
        explicit = self.generate("--draft", self.draft)
        orders = self.generate("--all", "--inline")
        self.assertEqual([o["draft"]["draft_key"] for o in orders], ["hw-link", KEY])
        self.assertIn("candidates", orders[0])
        self.assertNotIn("candidates", orders[1])
        self.assertEqual(explicit, [orders[1]])
        for order in orders:
            d = order["draft"]
            result = {"draft_key": d["draft_key"], "work_order_id": order["work_order_id"],
                      "draft_sha256": d["case_sha256"], "snapshot_commit": base}
            if "candidates" in order:
                result = inline_result(order)
            else:
                result.update(verdict="supported", reason="链路告警有现场记录", causal_review=self.review(order))
            write_json(self.results / (d["draft_key"] + ".result.json"), result)
        self.cli("record", "--snapshot", self.meta, "--work-orders", self.orders, "--results-dir", self.results)
        self.decide("add")
        execute(self.repo, KEY, True)
        self.assertFalse(load_assessment(self.inbox, "hw-link").get("human_decision"))
        self.decide("new_pattern", key="hw-link")
        _write(self.repo, "knowledge/common/interrupt/NEW.yaml", case)
        head = commit_all(self.repo)
        args = ["--base", base, "--head", head, "--draft-key", "hw-link", "--draft-key", KEY]
        self.cli("recheck", *args)
        self.assertIn("hw-link", self.cli("brief", *args))
        case["cases"][0].pop("related_entries")
        _write(self.repo, "knowledge/common/interrupt/NEW.yaml", case)
        other = commit_all(self.repo)
        args[3] = other
        self.assertIn("unrelated-domains", self.cli("recheck", *args, ok=False))

    def test_missing_entry_requires_signal_before_archive(self):
        self.assess("missing_entry", keyword="CHIP_LOG", url="https://example.invalid/ticket/123")
        self.decide("missing_entry")
        var = "ASCEND_SLEUTH_EVOLUTION"
        old = os.environ.get(var)
        try:
            os.environ[var] = "off"
            self.cli("entry", "--draft-key", KEY, "--apply", ok=False)
            self.assertTrue(self.draft.exists())
            os.environ[var] = "signal-only"
            self.cli("entry", "--draft-key", KEY, "--apply")
        finally:
            if old is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = old
        self.assertFalse(self.draft.exists())
        signals = list((self.repo / "proposals/signals").glob("*.yaml"))
        self.assertEqual(len(signals), 1)
        record = signals[0].read_text(encoding="utf-8")
        self.assertIn("CHIP_LOG", record)
        self.assertIn("https://example.invalid/ticket/123", record)

    def test_cross_replay_requires_deliberate_decision(self):
        self.data["cases"][0].update(signature={"primary": r"Optical[ \t]+OverTemp"},
                                     sample_log=["Optical  OverTemp"])
        _write(self.inbox, self.draft, self.data)
        output = self.assess()
        self.assertIn("先核对交叉命中", output)
        self.assertIn("hw-base.primary 命中 hw-link", output)
        self.assertIn("hw-link.primary 命中 hw-base", output)
        self.decide("add", ok=False)
        self.decide("add", note="已核对不同的告警码")
        self.report.write_text("补充证据", encoding="utf-8")
        self.cli("entry", "--draft-key", KEY, "--apply", ok=False)
        self.decide("add", ok=False, note="不能复用旧批准")
        self.assertFalse(self.target.exists())

    def test_insufficient_and_wrong_domain(self):
        for verdict in ("insufficient", "contradicted", "software", "missing_entry"):
            self.assess(verdict)
            self.decide("add", ok=False)
            self.decide("new_pattern", ok=False)
            self.decide("defer")
            self.assertTrue(self.draft.exists())
        self.assess("software")
        self.decide("software", note="next-case")
        self.cli("entry", "--draft-key", KEY, "--apply", ok=False)
        write_draft(self.repo, key="next-case", cid="SOFT")
        self.cli("entry", "--draft-key", KEY, "--apply")
        self.assertTrue((self.inbox / "next-case.case.yaml").exists())
        self.assertFalse(self.draft.exists())

    def test_batch_and_data_loss(self):
        other = entry("hw-other", sig="LINK_ALARM", sample="LINK_ALARM")
        path = _write(self.inbox, "hw-other.entry.yaml", other)
        (self.inbox / "hw-other-postmortem.md").write_text("同一时段出现端口告警。", encoding="utf-8")
        self.assertIn("同批", self.assess())
        self.decide("add", ok=False)
        self.decide("add", "hardware@hw-other", ok=False)
        path.unlink()
        other["cases"][0]["signature"] = self.old["cases"][0]["signature"]
        other["cases"][0]["sample_log"] = self.old["cases"][0]["sample_log"]
        _write(self.inbox, path, other)
        output = self.assess()
        self.assertIn("主签名冲突", output)
        self.assertNotIn("--allow-duplicate", output)
        path.unlink()
        self.data["cases"][0]["actions"] = [{"severity": "data-loss-risk", "do": "复位"}]
        _write(self.inbox, self.draft, self.data)
        output = self.assess(reason="执行复位并重试")
        self.assertIn(STOP, output)
        self.assertNotIn("执行复位", output)
        self.decide("add", ok=False)
        self.data["cases"][0]["actions"][0]["do"] = STOP
        _write(self.inbox, self.draft, self.data)
        self.assess()
        self.decide("add")
        self.data["cases"][0]["actions"][0]["do"] = "复位"
        _write(self.inbox, self.draft, self.data)
        self.cli("entry", "--draft-key", KEY, "--apply", ok=False)

    def test_update_and_unchanged(self):
        self.draft.unlink()
        self.report.rename(self.inbox / "hw-base-postmortem.md")
        old = self.old
        draft = _write(self.inbox, "hw-base.entry.yaml", old)
        key = "hardware@hw-base"
        self.assertIn("目标已存在", self.assess())
        self.decide("update", key, ok=False)
        old["draft"] = {"update": "hw-base"}
        _write(self.inbox, draft, old)
        self.assertIn("无需改动", self.assess())
        self.decide("update", key, ok=False)
        old["cases"][0]["cause"] = "补充故障条件"
        _write(self.inbox, draft, old)
        self.assess()
        self.decide("update", key)
        self.original.write_text("family: changed\n", encoding="utf-8")
        self.cli("entry", "--draft-key", key, "--apply", ok=False)
        git(self.repo, "restore", "--", "knowledge/hardware/link/hw-base.yaml")
        self.cli("entry", "--draft-key", key, "--apply")
        self.assertIn("补充故障条件", self.original.read_text(encoding="utf-8"))
        head = commit_all(self.repo)
        self.cli("recheck", "--base", self.commit, "--head", head, "--draft-key", key)

    def test_one_way_fallback_is_only_a_warning(self):
        a, b = self.data["cases"][0], self.old["cases"][0]
        a["signature"]["fallback"] = "Optical"
        self.assertEqual(list(replay_pairs(a, b)), ["hw-link.fallback 命中 hw-base 的样本 1"])

    def test_two_reviewed_cross_hits_can_land_and_local_reports_cannot(self):
        other = entry("hw-other", sig="OTHER", sample="OTHER")
        for data in (other, self.data):
            case = data["cases"][0]
            case["signature"]["fallback"] = "MINOR_THERMAL"
            case["sample_log"].append("MINOR_THERMAL")
            _write(self.inbox, f"{case['id']}.entry.yaml", data)
            (self.inbox / f"{case['id']}-postmortem.md").write_text("local-only 现场记录", encoding="utf-8")
        self.assess()
        for key in (KEY, "hardware@hw-other"):
            self.decide("add", key, note="现场告警码不同")
            execute(self.repo, key, True)
        args = ["--base", self.commit, "--draft-key", KEY, "--draft-key", "hardware@hw-other"]
        good = commit_all(self.repo)
        self.cli("recheck", *args, "--head", good)
        git(self.repo, "add", "-f", "--", self.report.relative_to(self.repo).as_posix())
        bad = commit_all(self.repo)
        self.assertIn("local-evidence", self.cli("recheck", *args, "--head", bad, ok=False))

    def test_copied_evidence_cannot_be_registered(self):
        self.assess()
        self.decide("add")
        execute(self.repo, KEY, True)
        records = local_records(self.repo, [KEY])
        for path in ("postmortems/hw-link-postmortem.md", "postmortems/2026-Q4/renamed.md", "renamed.md"):
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.report.read_bytes())
            head = commit_all(self.repo)
            output = self.cli("recheck", "--base", self.commit, "--head", head,
                              "--draft-key", KEY, "--pr-url", PR, ok=False)
            self.assertIn("local-evidence", output)
            with self.assertRaisesRegex(ValueError, "复盘"):
                submission_delta(self.repo, self.commit, head, records)
            self.assertFalse((self.inbox / ".groom/pr-state.json").exists())
            target.unlink()

    def test_independent_approvals_do_not_cover_combined_conflicts(self):
        changes = [{"entry": True, "id": cid, "path": f"knowledge/hardware/link/{cid}.yaml",
                    "case": entry(cid, sig=pat, sample="LINK_ALARM")["cases"][0]}
                   for cid, pat in (("hw-a", "LINK_ALARM"), ("hw-b", "LINK_ALARM "))]
        markers = [{"schema": "groom-entry-pr/v1", "target_path": c["path"]} for c in changes]
        self.assertIn("主签名相同", str(list(_entry_conflicts(changes, markers))))
        a, b = (c["case"] for c in changes)
        b["signature"]["primary"] = "LINK_.*"
        markers[0]["reviewed_hits"] = list(replay_pairs(a, b))
        self.assertIn("交叉命中", str(list(_entry_conflicts(changes, markers))))
        markers[1]["reviewed_hits"] = markers[0]["reviewed_hits"]
        self.assertEqual(list(_entry_conflicts(changes, markers)), [])

    def test_invalid_action_cannot_disappear_from_audit(self):
        case = self.data["cases"][0]
        invalid = {"severity": "service-affecting", "do": ["直接换板"]}
        case["actions"].append(invalid)
        _write(self.inbox, self.draft, self.data)
        self.assertIn("非空字符串", self.assess())
        self.decide("add", ok=False)
        case["actions"].pop()
        case["variants"] = [{"platforms": ["A5"], "actions": [case["actions"][0], invalid]}]
        _write(self.inbox, self.draft, self.data)
        self.assertIn("非空字符串", self.assess())
        self.decide("add", ok=False)
        self.assertFalse(self.target.exists())

    def test_high_risk_json_omits_repair_advice(self):
        self.data["cases"][0]["actions"] = [{"severity": "data-loss-risk", "do": STOP}]
        _write(self.inbox, self.draft, self.data)
        review = self.review(self.generate()[0])
        review["links"][1].update(verdict="needs_review", reason="ALERT_391 执行复位")
        report = self.assess(causal_review=review, reason="ALERT_391 执行复位")
        record = self.cli("record", "--snapshot", self.meta, "--work-orders", self.orders,
                          "--results-dir", self.results, "--json")
        self.assertEqual(json.loads(record)["entry_counts"]["review"], 1)
        for out in (report, record, self.cli("status", "--json"), self.cli("status", "--decision-prompt")):
            self.assertNotIn("ALERT_391", out)
            self.assertIn(STOP, out)

    def test_unchanged_only_closes_if_target_still_matches(self):
        self.draft.unlink()
        self.report.rename(self.inbox / "hw-base-postmortem.md")
        self.old["draft"] = {"update": "hw-base"}
        _write(self.inbox, "hw-base.entry.yaml", self.old)
        key = "hardware@hw-base"
        self.assess()
        self.decide("unchanged", key)
        self.original.unlink()
        with self.assertRaises(ValueError):
            execute(self.repo, key, True)
        git(self.repo, "restore", "--", "knowledge/hardware/link/hw-base.yaml")
        execute(self.repo, key, True)
        self.assertEqual(load_assessment(self.inbox, key), {})
        self.assertTrue((self.inbox / ".done" / key / "assessment.yaml").exists())

    def test_dependency_checked_in_commit_and_approval(self):
        a = {"related_entries": ["hw-base"]}
        b = {"related_entries": ["hw-link"]}
        self.assertNotEqual(canonical_content_sha(a), canonical_content_sha(b))
        self.assertEqual(_missing_entries(self.repo, self.commit, [{"case": a}]), [])
        self.assertEqual(_missing_entries(self.repo, self.commit, [{"case": b}]), ["hw-link"])
        _write(self.repo, self.target, entry("hw-link"))
        self.assertEqual(_missing_entries(self.repo, commit_all(self.repo), [{"case": b}]), [])

    def test_unverified_cannot_be_promoted_by_decision(self):
        self.draft.unlink()
        self.report.rename(self.inbox / "hw-base-postmortem.md")
        self.old["cases"][0]["verified"] = False
        _write(self.repo, self.original, self.old)
        commit = commit_all(self.repo)
        write_json(self.meta, snapshot_meta(self.repo, ref=commit))
        self.old["draft"] = {"update": "hw-base"}
        self.old["cases"][0]["verified"] = True
        _write(self.inbox, "hw-base.entry.yaml", self.old)
        self.assertIn("原条目待核实", self.assess())
        self.decide("update", "hardware@hw-base", ok=False)

    def test_snapshot_fetches_rules_for_local_queue(self):
        git(self.repo, "remote", "add", "origin", str(self.repo))
        data = json.loads(self.cli("snapshot", "--remote", "origin", "--require-fresh", "--json",
                                   "--snapshot-dir", self.base / "snapshots"))
        self.assertTrue(data["authoritative"])
        self.assertTrue((Path(data["worktree"]) / "domain-packs/hardware/flow.md").is_file())
        write_json(self.meta, data)
        self.assertIn("新增条目", self.assess())

    def test_snapshot_rule_drift_and_offline_fail_closed(self):
        write_json(self.meta, snapshot_meta(self.repo, fresh=False, authoritative=False))
        self.assess()
        self.decide("add", ok=False)
        write_json(self.meta, snapshot_meta(self.repo, ref=self.commit))
        path = self.repo / "domain-packs/hardware/flow.md"
        path.write_text("评估时规则已变", encoding="utf-8")
        self.assertIn("快照中的域规则或知识已变动", self.assess(ok=False))
        self.decide("add", ok=False)
