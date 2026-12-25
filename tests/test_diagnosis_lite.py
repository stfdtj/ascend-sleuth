"""Offline checks for the optional Lite path and shared queue."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _trace_state as state
import sediment_batch as batch
import sleuth_search
import trace_transition as transition


class LiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.sid = "2026-12-24-123-lite"
        self.doc = dict(session_id=self.sid, diagnosis_mode="lite", status="resolved",
                        summary="配置不一致，修正后复测通过", fix_emitted=True,
                        severity="service-affecting", feedback={"outcome": "resolved"},
                        trace=[dict(action="tier3", reason="有同环境对照", output="核对配置差异")])

    def save(self):
        (self.folder / (self.sid + ".yaml")).write_text(
            yaml.safe_dump(self.doc, allow_unicode=True), encoding="utf-8")

    def cli(self, script, *args):
        return subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts" / script), *args],
                              capture_output=True, encoding="utf-8", check=True).stdout

    def test_begin_close_and_late_feedback(self):
        doc = yaml.safe_load(self.cli("trace_begin.py", "--slug", self.sid, "--lite",
                                      "--print-only", "--no-sync", "--summary", "配置不同"))
        self.assertEqual(doc["diagnosis_mode"], "lite")
        doc["trace"] = self.doc["trace"]
        doc["feedback"]["outcome"] = "pending"
        self.doc = doc
        self.save()
        args = [self.sid, "--traces", str(self.folder), "--by", "agent"]
        self.cli("trace_transition.py", *args, "--to", "resolved", "--severity", "service-affecting",
                 "--fix-emitted", "true", "--stop-reason", "halted_ask_user")
        self.assertFalse(batch.collect(self.folder)[0][0]["actionable"])
        self.cli("trace_transition.py", *args, "--field", "report", "--report-source", "field",
                 "--report-result", "from_report", "--report-note", "现场复测通过")
        saved = batch.load_trace(self.folder / (self.sid + ".yaml"))
        self.assertFalse(saved.get("report_file"))
        self.assertTrue(state.derive(saved, set())["needReview"])
        self.assertEqual(saved["severity"], "service-affecting")
        self.assertTrue(batch.collect(self.folder)[0][0]["actionable"])
        written, _, failed = batch.mark_submitted(self.folder, [self.sid], "inbox/a.yaml", True)
        self.assertEqual((written, failed), ([self.sid], []))
        self.assertFalse(batch.collect(self.folder)[0][0]["actionable"])

    def test_skip_requires_reason_and_conclusion(self):
        def missing():
            return transition._closing_gate_missing(self.doc, {}, SimpleNamespace(stop_reason="unknown"))
        self.assertEqual(missing(), [])
        self.doc.pop("diagnosis_mode")
        self.assertIn("triage.routed", missing())
        self.doc["offload_scope"] = "lite"
        self.assertEqual(missing(), [])
        self.doc["trace"][0]["reason"] = " "
        self.assertIn("triage.routed", missing())
        self.doc["trace"] = []
        self.doc.pop("feedback")
        self.assertIn("conclusion_event", missing())
        self.assertIn("feedback.outcome", missing())

    def test_high_risk_cannot_be_closed_as_a_fix(self):
        self.doc["severity"] = "data-loss-risk"
        missing = transition._closing_gate_missing(self.doc, {}, SimpleNamespace(stop_reason="unknown"))
        self.assertIn("unsafe_fix", missing)
        self.assertFalse(state.verified_trace(self.doc))

    def test_mixed_group_does_not_resubmit(self):
        self.save()
        old = "2026-12-24-123-old"
        self.sid = old
        self.doc.update(session_id=old, sedimented={"state": "submitted"}, report_file="old.md")
        self.save()
        rows, _ = batch.collect(self.folder)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pending_sessions"], ["2026-12-24-123-lite"])
        self.assertNotIn(old, batch.render_text(rows, [], False).split("/to-postmortem")[-1])

    def test_unconfirmed_or_covered_is_not_verified(self):
        for change in [dict(feedback={"outcome": "partial"}), dict(active_case="DEMO-123"),
                       dict(trace=[]), dict(fix_emitted=False), dict(summary=""),
                       dict(reports=[dict(source="field", result="other_way")])]:
            self.assertFalse(state.verified_trace({**self.doc, **change}))

    def test_feedback_invalidates_report(self):
        self.doc["report_file"] = "old.md"
        self.doc["trace"].extend([dict(action="report", ts=1700000000000),
                                  dict(action="feedback", ts=1700000001000)])
        self.assertTrue(state.derive(self.doc, set())["reportStale"])

    def test_search_sources(self):
        for words, kind, expected in [(["EI0002"], "reference", "hccl-error-codes"),
                                      (["Alloc ns id fail"], "case", "COMMON-DRIVER-CONTAINER-NS-LIMIT"),
                                      (["ascend-aicore-error-triage"], "all", "ascend-aicore-error-triage")]:
            rows = sleuth_search.search(words, kind, platform="unknown")
            self.assertIn(expected, [r["id"] for r in rows])
            self.assertLessEqual(len(rows), 5)
            self.assertTrue(all((ROOT / r["file"]).is_file() for r in rows))
        ref = "vllm-eager-cudagraph-conflict"
        self.assertEqual(sleuth_search.search([ref], "reference")[0]["id"], ref)
        self.assertEqual(sleuth_search.search(["zzz_no_such_sleuth_key_zzz"]), [])
        with self.assertRaises(ValueError):
            sleuth_search.search([" "])
