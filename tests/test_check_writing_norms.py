"""散文/Skill/历史材料的扫描范围在各平台保持一致。"""
import contextlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_writing_norms as norms


class WritingScopeTest(unittest.TestCase):
    def test_relative_absolute_and_native_separators_have_same_scope(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            for name in ("skills/demo/SKILL.md", "docs/adr/old.md", "docs/guide/demo.md"):
                path = Path(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("中文10GB：" + "长句" * 60 + "。", encoding="utf-8")
                relative = norms.check_file(path)
                self.assertEqual(relative, norms.check_file(path.resolve()))
                rules = {item[0] for item in relative}
                if "skills" in path.parts or "adr" in path.parts:
                    self.assertFalse(rules & {"25", "32", "33"})
                else:
                    self.assertTrue({"25", "32", "33"} <= rules)

    def test_other_skill_rules_still_run(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            path = Path("skills/demo/SKILL.md")
            path.parent.mkdir(parents=True)
            path.write_text("阀值错误。", encoding="utf-8")
            self.assertIn("43", {item[0] for item in norms.check_file(path)})


if __name__ == "__main__":
    unittest.main()
