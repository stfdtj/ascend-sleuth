"""搜索报告：只从已记录结果派生事实，按版本展示收益与文件变化。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from evolve.search_report import render, summarize  # noqa: E402


class SearchReportTest(unittest.TestCase):
    def _result(self):
        return {
            "experiment": "EX-1", "target": "skill", "component": "diagnose.routing_hints",
            "stop_reason": "complete",
            "arms": [{
                "arm": "gepa", "loop": "gepa", "stop_reason": "complete",
                "best_id": "c1", "best_score": 1.0, "search_samples": ["S-1"],
                "candidates": [
                    {"id": "seed", "scores": {"S-1": 0.0}, "files": {"a.md": "old"}},
                    {"id": "c1", "parent": "seed", "scores": {"S-1": 1.0},
                     "files": {"a.md": "new"}},
                ],
            }],
        }

    def _rows(self, arm):
        return [
            {"candidate_id": "seed", "scores": {"S-1": 0.0}, "parent": None,
             "files": ["a.md"], "text_digest": "seed-digest"},
            {"candidate_id": "c1", "scores": {"S-1": 1.0}, "parent": "seed",
             "files": ["a.md"], "text_digest": "c1-digest",
             "decision": {"accepted": False}},
        ]

    def test_six_charts_and_historical_weights(self):
        from evolve.search_report import PAIRS, frontier_svg
        from xml.etree import ElementTree
        result = self._result()
        result["optimization"] = {"time": True}
        arm = result["arms"][0]
        arm["costs"] = {"seed": {"S-1": {"tokens": 100, "steps": 25, "time": 12}},
                        "c1": {"S-1": {"tokens": 80, "steps": 26, "time": 13}}}
        arm["optimization_rounds"] = [{"candidate": "c1", "number": 1, "accepted": True,
            "policy": {"tokens": True, "steps": True}, "change": "减少检索", "reason": "达标",
            "incremental": {"tokens": 20, "steps": -4}, "gain": 8}]
        facts = summarize(result, self._rows, "测试", "E")
        report = render(facts)
        self.assertIn("20.0000 × 1 − 4.0000 × 1", report)
        self.assertEqual(report.count(".svg)"), 6)
        for x, y in PAIRS:
            pairs = [[p[x], p[y]] for p in facts["arms"][0]["chart"]]
            ElementTree.fromstring(frontier_svg(pairs, x, y))

    def test_policy_and_metering(self):
        result = dict(self._result(), optimization={"tokens": True, "weights": {"tokens": 2}},
                      adjusted_rounds=[4], executor_digest="demo")
        report = render(summarize(result, self._rows, "test", "event"))
        for expected in ("Token 降幅权重 2", "上限调整为 4", "未独立核算", "执行器摘要 demo"):
            self.assertIn(expected, report)

    def test_plot_requires_paired_usage(self):
        from evolve.search_report import frontier_svg
        result = self._result()
        result["arms"][0]["token_usage"] = {"seed": {"S-1": 10}, "c1": {"other": 6}}
        facts = summarize(result, self._rows, "测试", "E")
        self.assertEqual(facts["arms"][0]["points"], [[10, 0]])
        self.assertIn("frontier-1.svg", render(facts))
        self.assertEqual(frontier_svg([[10, .5], [10, .5], [12, .8]]).count("<circle"), 3)

    def test_summarizes_version_level_change_and_file_diff(self):
        facts = summarize(self._result(), self._rows, "路由实验", "E-1")
        arm = facts["arms"][0]
        self.assertEqual(arm["delta"], 1.0)
        self.assertEqual(arm["up"], ["S-1"])
        self.assertEqual(arm["down"], [])
        self.assertEqual(arm["changes"][0]["files"], ["a.md"])
        self.assertEqual(arm["changes"][0]["delta"], 1.0)
        self.assertEqual(arm["rejected"], ["c1"])
        text = render(facts)
        self.assertIn("# 实验结果 · 路由实验", text)
        self.assertIn("不能据此归因到某个文件", text)
        self.assertIn("未记录", text)
        self.assertIn("共记录 2 个版本", text)
        self.assertIn("得分提高 1 个样本，下降 0 个样本", text)
        self.assertIn("独立验证结果需核对关联记录", text)

    def test_saves_recompute_readings_config_version_and_missing_metrics(self):
        result = self._result()
        result["optimization"] = {"tokens": True, "steps": True}
        result["arms"][0]["optimization_rounds"] = [{
            "candidate": "c1", "number": 1, "accepted": True,
            "policy": {"tokens": True, "steps": True},
            "change": "减少检索", "reason": "达标",
            "incremental": {"tokens": 20}, "gain": 8,
        }]
        facts = summarize(result, self._rows, "复算", "E")
        self.assertEqual(facts["formulaVersion"], "weighted-gain-v1")
        self.assertTrue(facts["configVersion"])
        recompute = facts["arms"][0]["rounds"][0]["recompute"]
        self.assertEqual(recompute["missingMetrics"], ["steps"])
        self.assertEqual(recompute["formula"], "缺少可比指标")
        text = render(facts)
        self.assertIn("缺少复算所需指标：steps，不填零", text)
        self.assertIn("配置版本", text)


if __name__ == "__main__":
    unittest.main()
