"""Knowledge version follows bytes, including uncommitted changes."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from evolve.environment import capture


class EnvironmentTest(unittest.TestCase):
    def test_content_summary_tracks_local_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'knowledge').mkdir()
            path = root / 'knowledge' / 'case.yaml'
            path.write_text('first', encoding='utf8')
            before = capture(root)
            path.write_text('second', encoding='utf8')
            after = capture(root)
            self.assertNotEqual(before['knowledge']['summary'], after['knowledge']['summary'])
            self.assertEqual(after['knowledge']['fileCount'], 1)
            self.assertFalse(after['knowledge']['statusKnown'])
            self.assertNotIn('second', str(after))


    def test_only_judge_sees_expected(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from evolve import isolated_executor as executor
        sample = SimpleNamespace(input={"title": "symptom"}, expected={"answer": "hidden"})
        session = SimpleNamespace(prep={"bundle": "/tmp/base/workspace/prep/run"}, evaluation_boundary={"id": "test"})
        with patch.object(executor, "SampleStore") as store, patch.object(executor, "invoke") as invoke:
            store.return_value.require.return_value = sample
            invoke.side_effect = [{"output": "diagnosis", "score": 1, "steps": 4, "tokens": 10,
                                   "memory_disabled": True, "memory_used": False},
                                  {"score": 0, "feedback": "sensitive"}]
            result = executor.dispatch(session, {"eval": True, "action": {"sample_id":"s1",
                "kind":"evaluate", "skill":"instructions"}}, "target", ["target"], ["judge"], Path("tools"), 5)
            self.assertEqual(result["score"], 0)
            self.assertNotIn("feedback", result)
            self.assertNotIn("hidden", str(invoke.call_args_list[0]))
            self.assertIn("hidden", str(invoke.call_args_list[1]))

    def test_target_reporting_memory_use_never_reaches_judge(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from evolve import isolated_executor as executor
        session = SimpleNamespace(prep={"bundle": "/tmp/base/workspace/prep/run"}, evaluation_boundary={"id":"test"})
        with patch.object(executor, "SampleStore") as store, patch.object(executor, "invoke") as invoke:
            store.return_value.require.return_value = SimpleNamespace(input={}, expected={})
            invoke.return_value = {"output": "answer", "memory_disabled": True,
                                   "memory_used": True}
            with self.assertRaisesRegex(ValueError, "Memory"):
                executor.dispatch(session, {"action":{"sample_id":"s1", "kind":"evaluate"}},
                                  "target", ["target"], ["judge"], Path("tools"), 5)
            self.assertEqual(invoke.call_count, 1)

    def test_isolated_measurements_come_from_distinct_records(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from evolve import isolated_executor as executor
        session = SimpleNamespace(prep={"bundle": "/tmp/base/workspace/prep/run",
                                        "optimization": {"tokens": True}},
                                  evaluation_boundary={"id": "test"}, automation={})
        pending = {"action": {"kind": "evaluate", "sample_id": "s1"}}
        event = {"request_id": "abc", "input_tokens": 19, "output_tokens": 2}
        answer = {"output": "ok", "events": [event], "tokens": 1, "steps": 99,
                  "diagnosis_steps": ["read", "route"], "usage": {"elapsed_ms": 30000},
                  "memory_disabled": True, "memory_used": False}
        with patch.object(executor, "SampleStore") as store, patch.object(executor, "invoke") as invoke:
            store.return_value.require.return_value = SimpleNamespace(input={}, expected={})
            invoke.side_effect = [answer, {"score": 1}, answer]
            with patch.object(executor.time, "monotonic", side_effect=[10, 10.125]):
                data = executor.dispatch(session, pending, "target", ["t"], ["j"], Path("tools"), 1)
            self.assertEqual(data["usage"], {"tokens": 21, "elapsed_ms": 125})
            self.assertEqual(data["steps"], 2)
            session.automation["executions"] = [data]
            with self.assertRaisesRegex(ValueError, "重复"):
                executor.dispatch(session, pending, "target", ["t"], ["j"], Path("tools"), 1)
            self.assertEqual(invoke.call_count, 3)
        for events in ([], [event, event], [dict(event, output_tokens=True)]):
            with self.assertRaises(ValueError):
                executor.meter(events)

    def test_memory_receipt_fields_must_be_explicit_and_consistent(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from evolve import isolated_executor as executor
        session = SimpleNamespace(prep={"bundle": "/tmp/base/workspace/prep/run"},
                                  evaluation_boundary={"id": "test"})
        sample = SimpleNamespace(input={"title": "symptom"}, expected={"answer": "hidden"})
        pending = {"eval": True, "action": {"sample_id": "s1", "kind": "evaluate",
                                            "skill": "instructions"}}
        cases = [
            {"output": "ok"},
            {"output": "ok", "memory_disabled": True},
            {"output": "ok", "memory_disabled": True, "memory_used": None},
            {"output": "ok", "memory_disabled": True, "memory_used": 0},
            {"output": "ok", "memory_disabled": "true", "memory_used": False},
            {"output": "ok", "memory_disabled": False, "memory_used": False},
            {"output": "ok", "memory_disabled": True, "memory_used": True},
        ]
        for reply in cases:
            with patch.object(executor, "SampleStore") as store, patch.object(executor, "invoke") as invoke:
                store.return_value.require.return_value = sample
                invoke.return_value = reply
                with self.assertRaisesRegex(ValueError, "Memory"):
                    executor.dispatch(session, pending, "target", ["t"], ["j"],
                                      Path("tools"), 5)
                self.assertEqual(invoke.call_count, 1, reply)

    def test_memory_assets_are_rejected(self):
        from evolve.isolated_executor import identity
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "target").mkdir()
            (root / "target" / "PROJECT_MEMORY.md").write_text("history", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Memory"):
                identity(root, {"target": ["tool"]})

    def test_missing_sandbox_fails_closed(self):
        from unittest.mock import patch
        from evolve import isolated_executor as executor
        with patch.object(executor.shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "Windows Sandbox|bubblewrap"):
                executor.invoke(Path("tools"), "target", ["runner"], {}, 5)

    def test_backend_priority_prefers_platform_sandbox(self):
        from unittest.mock import patch
        from evolve import isolated_executor as executor
        with patch.object(executor.sys, "platform", "win32"), \
                patch.object(executor.shutil, "which", side_effect=lambda name:
                             "C:/WindowsSandbox.exe" if "WindowsSandbox" in name else None):
            backend, detail = executor.detect_backend()
            self.assertEqual(backend, "windows-sandbox")
        with patch.object(executor.sys, "platform", "linux"), \
                patch.object(executor.shutil, "which", side_effect=lambda name:
                             "/usr/bin/bwrap" if name == "bwrap" else None):
            self.assertEqual(executor.detect_backend()[0], "bubblewrap")
        with patch.object(executor.sys, "platform", "linux"), \
                patch.object(executor.shutil, "which", return_value=None):
            backend, detail = executor.detect_backend()
            self.assertIsNone(backend)
            self.assertIn("bubblewrap", detail)

    def test_executor_identity_tracks_files_and_arguments(self):
        from evolve.isolated_executor import identity
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "target").mkdir()
            script = root / "target" / "main"
            script.write_bytes(b"first")
            commands = {"target": ["main"]}
            initial = identity(root, commands)
            self.assertNotEqual(initial, identity(root, {"target": ["main", "new"]}))
            script.write_bytes(b"second")
            self.assertNotEqual(initial, identity(root, commands))
