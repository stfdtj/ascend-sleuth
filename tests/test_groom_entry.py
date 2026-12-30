"""用本地 Git 仓库验证签名条目和软件案例共用的审核、登记、收尾流程。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from tests.groom_fixtures import (commit_all, git, init_repo, run_py, snapshot_meta,
                                  write_case, write_draft, write_json)
from tests.test_hardware_p1 import entry, _write
from groom_common import canonical_content_sha, load_assessment
from groom_entry import execute
from groom_recheck import _missing_entries
from groom_signature import STOP, replay_pairs

KEY = "hardware@hw-link"
PR = "https://github.com/example/fixture/pull/1"


class EntryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="groom-entry-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = init_repo(self.base / "repo")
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
        self.report.write_text("local-only 现场摘录", encoding="utf-8")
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

    def assess(self, verdict="supported", ok=True, **extra):
        for order in self.generate():
            d = order["draft"]
            self.assertNotIn("candidates", order)
            write_json(self.results / (d["draft_key"] + ".result.json"), {
                "draft_key": d["draft_key"], "work_order_id": order["work_order_id"],
                "draft_sha256": d["case_sha256"], "snapshot_commit": order["snapshot"]["commit"],
                "reason": "核对设备日志和处置记录", "evidence": ["复盘第 1 行"],
                "verdict": verdict, **extra})
        return self.cli("record", "--snapshot", self.meta, "--work-orders", self.orders,
                        "--results-dir", self.results, "--report", ok=ok)

    def decide(self, action, key=KEY, ok=True, note=""):
        return self.cli("decide", "--draft-key", key, "--decision", action, "--note", note, ok=ok)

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
        orders = self.generate()
        self.assertEqual([o["draft"]["draft_key"] for o in orders], ["hw-link", KEY])
        self.assertIn("candidates", orders[0])
        self.assertNotIn("candidates", orders[1])
        self.assertEqual(explicit, [orders[1]])
        for order in orders:
            d = order["draft"]
            result = {"draft_key": d["draft_key"], "work_order_id": order["work_order_id"],
                      "draft_sha256": d["case_sha256"], "snapshot_commit": base}
            if "candidates" in order:
                ids = [item["id"] for item in order["candidates"]]
                result.update(candidate_ids=ids, comparisons=[
                    {"candidate_case": cid, "classification": "new_pattern", "confidence": "high",
                     "rationale": "根因不同", "evidence": {"root_cause": "different",
                                                         "mechanism": "different", "fix": "different"}}
                    for cid in ids])
            else:
                result.update(verdict="supported", reason="链路告警有现场记录", evidence=["复盘第 1 行"])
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

    def test_missing_entry_requires_signal_before_archive(self):
        self.assess("missing_entry", keyword="CHIP_LOG", url="https://example.invalid/ticket/123")
        self.decide("missing_entry")
        with patch.dict(os.environ, {"ASCEND_SLEUTH_EVOLUTION": "off"}):
            self.cli("entry", "--draft-key", KEY, "--apply", ok=False)
        self.assertTrue(self.draft.exists())
        with patch.dict(os.environ, {"ASCEND_SLEUTH_EVOLUTION": "signal-only"}):
            self.cli("entry", "--draft-key", KEY, "--apply")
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

    def test_unchanged_only_closes_if_target_still_matches(self):
        self.draft.unlink()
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
