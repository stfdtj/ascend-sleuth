"""报告检查保留证据与交接要求，不以篇幅或配色拒绝有效报告。"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SHORT = """# 配置问题
## 元信息
最后更新：2026-12-12；状态：未验证。
## 摘要
缺少配置，原因尚未确认。
## 证据
日志提示缺少配置文件。
## 下一步
核对路径，尚无修复反馈。
## 修订记录
初稿。
"""


class ReportLintTest(unittest.TestCase):
    def check(self, text, trace=None, files=()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "sample.report.md"
            report.write_text(text, encoding="utf-8")
            for name in files:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("evidence", encoding="utf-8")
            args = [sys.executable, str(ROOT / "scripts" / "report_lint.py"),
                    str(report), "--root", str(root)]
            if trace is not None:
                target = root / "sample.yaml"
                target.write_text(trace, encoding="utf-8")
                args.extend(["--trace", str(target)])
            return subprocess.run(args, capture_output=True, text=True, encoding="utf-8")

    def test_short_report_without_source_or_diagram(self):
        result = self.check(SHORT, "sediment_candidates: []")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_metadata_can_be_in_preamble_without_its_own_heading(self):
        result = self.check(SHORT.replace("## 元信息\n", ""))
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_missing_or_empty_evidence_fails(self):
        for text in (SHORT.replace("## 证据", "## 其他"),
                     SHORT.replace("日志提示缺少配置文件。", "")):
            result = self.check(text)
            self.assertEqual(result.returncode, 1, result.stdout)

    def test_diagram_needs_closing_fence_but_not_color(self):
        for diagram, code in (("\n```mermaid\ngraph LR\nA --> B\n```\n", 0),
                              ("\n```mermaid\ngraph LR\nA --> B\n", 1)):
            result = self.check(SHORT + diagram)
            self.assertEqual(result.returncode, code, result.stdout)

    def test_named_evidence_must_exist(self):
        text = SHORT + "\n原文见 traces/evidence/sample.txt\n"
        self.assertEqual(self.check(text).returncode, 1)
        result = self.check(text, files=("traces/evidence/sample.txt",))
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_explicit_no_candidates_is_valid(self):
        result = self.check(SHORT + "\n## 沉淀建议\n无；现有证据不足。\n",
                            "sediment_candidates: []")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_uncertain_candidate_is_not_an_empty_candidate_statement(self):
        text = SHORT + "\n## 沉淀建议\n无法确定是否通用，先起 reference 草稿交人审。\n"
        self.assertEqual(self.check(text, "sediment_candidates: []").returncode, 1)

    def test_code_example_cannot_supply_required_evidence_section(self):
        text = SHORT.replace("## 证据", "## 附件")
        result = self.check(text + "\n```text\n## 证据\n示例而非现场证据。\n```\n")
        self.assertEqual(result.returncode, 1, result.stdout)

    def test_candidate_report_requires_matching_trace_type(self):
        trace = "sediment_candidates:\n  - kind: reference\n"
        text = SHORT + "\n## 沉淀建议\ncase：配置错误。\n"
        self.assertEqual(self.check(text, trace).returncode, 1)
        result = self.check(text.replace("case：", "reference："), trace)
        self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == "__main__":
    unittest.main()
