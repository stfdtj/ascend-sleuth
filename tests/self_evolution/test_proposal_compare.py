import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import rsi_prep as prep


def compare(tmp_path, proposals):
    rows = [{"event_id": "v" + str(i), "proposal_id": "P", "data": {"proposal": proposal}}
            for i, proposal in enumerate(proposals)]
    with patch("evolve.store.open_store", return_value=Mock(read=lambda: rows)):
        return prep.action_proposal_compare(tmp_path, tmp_path, {"eventA": "v0", "eventB": "v1"})


class ProposalCompareTest(unittest.TestCase):
    def tmp_path(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def test_old_snapshot_both_directions_and_cross_proposal(self):
        folder = self.tmp_path()
        v = {"kind": "proposal", "event": "E-old"}
        baseline = {"kind": "baseline", "event": "E-old"}
        record = {"candidate": {"old_text": "old", "new_text": "new", "file": "a.txt"}}
        with patch.object(prep, "_proposal_for_validation", return_value=({}, record)):
            for a, b, removed, added in [(baseline, v, "old", "new"), (v, baseline, "new", "old")]:
                data = prep.action_proposal_compare(folder, folder, {"left": a, "right": b})
                self.assertIn("-" + removed, data["diff"])
                self.assertIn("+" + added, data["diff"])
        rows = [{"event_id": key, "proposal_id": key, "data": {"proposal": {"artifact": {"diff": text}}}}
                for key, text in (("E-old", "+a"), ("E-other", "+b"))]
        with patch("evolve.store.open_store", return_value=Mock(read=lambda: rows)):
            data = prep.action_proposal_compare(folder, folder,
                {"left": v, "right": {"kind": "proposal", "event": "E-other"}})
            self.assertEqual(data["basis"], "recorded-patch")
            self.assertIn("-+a", data["diff"])

    def test_compares_actual_candidate_text(self):
        tmp_path = self.tmp_path()
        result = compare(tmp_path, [{"candidate": {"file": "a.py", "new_text": text}}
                                    for text in ("old\n", "new\n")])
        assert result["basis"] == "candidate-text"
        assert "-old\n+new\n" in result["diff"]
        assert result["sourceDigests"][0] != result["sourceDigests"][1]

    def test_patch_fallback_and_missing_content(self):
        tmp_path = self.tmp_path()
        result = compare(tmp_path, [{"artifact": {"diff": text}} for text in ("+a\n", "+b\n")])
        assert result["basis"] == "recorded-patch"
        assert not compare(tmp_path, [{"summary": "a"}, {"summary": "b"}])["ok"]
        with self.assertRaises(prep.PrepError):
            prep.action_proposal_compare(tmp_path, tmp_path, {"eventA": "../bad", "eventB": "v1"})


if __name__ == "__main__":
    unittest.main()
