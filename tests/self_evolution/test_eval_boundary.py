"""评估边界：冻结、校验、隔离与交付阻断（Q89–Q94）。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from evolve import eval_boundary  # noqa: E402
from evolve.proposal_delivery import DeliveryError, _require_trusted_delivery  # noqa: E402


def _make_code(td):
    code = Path(td) / "code-src"
    package = code / "scripts" / "evolve"
    package.mkdir(parents=True)
    (code / "scripts" / "evolve.py").write_text("# cli\n", encoding="utf-8")
    (package / "decision.py").write_text("# decision\n", encoding="utf-8")
    return code


def _write_sample(td, sample_id, purpose="evaluation"):
    path = Path(td) / f"{sample_id}.yaml"
    path.write_text(
        "id: {}\nstatus: active\nobject_type: diagnosis\norigin: field\n"
        "purpose: {}\nsource: github/example/repo#1\n"
        "input:\n  title: sample {}\nexpected:\n  resolution: fix it\n".format(
            sample_id, purpose, sample_id),
        encoding="utf-8",
    )
    return path


def _proposal(proposal_id="P-1", base_rev="a" * 40, patch="p" * 40):
    return SimpleNamespace(
        id=proposal_id,
        artifact={"base_rev": base_rev, "sha256": patch},
        source={},
    )


class EvalBoundaryTest(unittest.TestCase):
    def _setup(self, purpose="evaluation"):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        base = root / ".s2-replay" / "evolve"
        code = _make_code(td.name)
        sample = _write_sample(td.name, "S-1", purpose)
        ref = eval_boundary.create(
            root, base, kind="validation", experiment_id="EX-1",
            subjects=[{"kind": "proposal", "id": "P-1",
                       "base_rev": "a" * 40, "patch_sha256": "p" * 40}],
            definition={"scoring": {"id": "subagent_judge", "version": "v1"}},
            sample_files=[sample], code_root=code)
        return root, base, ref, sample, code

    def test_frozen_snapshot_checks_ok_and_contains_manifest(self):
        root, base, ref, sample, _code = self._setup()
        report = eval_boundary.check(ref)
        self.assertTrue(report["ok"], report["problems"])
        manifest = json.loads((Path(ref["path"]) / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], eval_boundary.SCHEMA)
        self.assertEqual(manifest["kind"], "validation")
        self.assertTrue(any(item["role"] == "evaluator" for item in manifest["files"]))
        self.assertTrue(any(item["role"] == "sample" for item in manifest["files"]))
        self.assertTrue((Path(ref["path"]) / "code" / "scripts" / "evolve.py").is_file())

    def test_live_sample_change_marks_boundary_untrusted_and_blocks_delivery(self):
        root, base, ref, sample, _code = self._setup()
        sample.write_text(sample.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
        report = eval_boundary.check(ref)
        self.assertFalse(report["ok"])
        self.assertIn("sample_changed", [item["code"] for item in report["problems"]])
        with self.assertRaises(eval_boundary.BoundaryError):
            eval_boundary.ensure(ref)
        self.assertEqual(eval_boundary.state(ref)["status"], "untrusted")
        blockers = eval_boundary.delivery_blockers(base, _proposal())
        self.assertEqual(len(blockers), 1)
        self.assertIn("不可用于交付", blockers[0]["message"])

    def test_lost_manifest_preserves_delivery_block(self):
        _, base, ref, _, _ = self._setup()
        (Path(ref["path"]) / "manifest.json").unlink()
        blockers = eval_boundary.delivery_blockers(base, _proposal())
        self.assertEqual(blockers[0]["code"], "E_EVAL_INTEGRITY")

    def test_frozen_copy_change_is_detected_without_live_change(self):
        root, base, ref, sample, _code = self._setup()
        frozen = Path(ref["path"]) / "code" / "scripts" / "evolve.py"
        frozen.write_text("# tampered\n", encoding="utf-8")
        report = eval_boundary.check(ref)
        self.assertFalse(report["ok"])
        self.assertIn("frozen_file_changed", [item["code"] for item in report["problems"]])

    def test_quarantine_preserves_evidence_and_blocks_delivery(self):
        root, base, ref, sample, _code = self._setup()
        eval_boundary.quarantine(ref, code="E_SEALED_FEEDBACK", message="封存样本进入搜索",
                                 evidence={"sample_id": "S-1"})
        data = eval_boundary.state(ref)
        self.assertEqual(data["status"], "quarantined")
        self.assertTrue(data.get("quarantine"))
        evidence_file = Path(ref["path"]) / data["quarantine"][0]
        self.assertTrue(evidence_file.is_file())
        self.assertIn("E_SEALED_FEEDBACK", eval_boundary.delivery_error(base, _proposal()))

    def test_sealed_sample_metadata_expected_and_use_count(self):
        root, base, ref, sample, _code = self._setup(purpose="test")
        self.assertEqual(eval_boundary.sealed_ids(ref), ["S-1"])
        self.assertEqual(eval_boundary.sample_expected(ref, "S-1"), {"resolution": "fix it"})
        first = eval_boundary.record_sealed_use(ref, candidate="C-1")
        second = eval_boundary.record_sealed_use(ref, candidate="C-2")
        self.assertEqual(first["uses"], 1)
        self.assertEqual(second["uses"], 2)
        summary = eval_boundary.summary(ref)
        self.assertTrue(summary["trusted"])
        self.assertEqual(summary["sealedUses"], 2)

    def test_candidate_patch_associates_untrusted_boundary_to_proposal(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        base = root / ".s2-replay" / "evolve"
        code = _make_code(td.name)
        ref = eval_boundary.create(
            root, base, kind="stage:test", experiment_id="C-1",
            subjects=[{"kind": "candidate", "id": "C-1",
                       "base_rev": "a" * 40, "patch_sha256": "p" * 40}],
            definition={"stage": "test"},
            samples=[{"id": "S-1", "purpose": "test", "content": {
                "id": "S-1", "purpose": "test", "expected": {"resolution": "fix it"}}}],
            code_root=code)
        eval_boundary.invalidate(ref, code="E_EVAL_INTEGRITY", message="输入变化")
        proposal = SimpleNamespace(id="P-2", artifact={"base_rev": "a" * 40, "sha256": "p" * 40},
                                   source={})
        blockers = eval_boundary.delivery_blockers(base, proposal)
        self.assertEqual(len(blockers), 1)

    def test_delivery_helper_raises_for_blocked_proposal(self):
        root, base, ref, sample, _code = self._setup()
        eval_boundary.invalidate(ref, code="E_EVAL_INTEGRITY", message="评分器变化")
        proposal = _proposal()
        with self.assertRaises(DeliveryError):
            _require_trusted_delivery(base, [proposal])

    def test_new_metrics_change_requires_new_boundary(self):
        root, base, ref, sample, code = self._setup()
        second = eval_boundary.create(
            root, base, kind="validation",
            subjects=[{"kind": "proposal", "id": "P-1"}],
            definition={"scoring": {"id": "new_metric", "version": "v2"}},
            sample_files=[sample], code_root=code)
        self.assertNotEqual(ref["id"], second["id"])
        self.assertTrue(eval_boundary.check(second)["ok"])


if __name__ == "__main__":
    unittest.main()
