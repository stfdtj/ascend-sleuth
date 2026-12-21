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
