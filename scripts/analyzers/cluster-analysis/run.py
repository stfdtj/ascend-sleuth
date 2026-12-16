#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单份 prof 的端到端分析适配器。

上游实现：scripts/analyzers/cluster-analysis/scripts/run_workflow.py
固定 --no-native：优先用上游内置 fallback，不要求本机安装 msprof-analyze。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from _lib import (  # noqa: E402
    AnalyzerError,
    UPSTREAM_COMMIT,
    clip,
    file_signature,
    is_fresh,
    read_json,
    run_adapter,
    run_process,
    tail,
)

ANALYZER = "cluster-analysis"
VERSION = UPSTREAM_COMMIT
TOOL_DIR = HERE
ENTRY = TOOL_DIR / "scripts" / "run_workflow.py"


def analyze(inputs, out_dir: Path, args) -> dict:
    if not ENTRY.is_file():
        raise AnalyzerError("analyzer-not-installed", f"缺上游入口：{ENTRY}", status="failed")
    if len(inputs) != 1 or inputs[0]["kind"] != "dir":
        raise AnalyzerError(
            "bad-input",
            "接受一份 prof 目录（单卡目录、多卡根目录或 cluster_analysis_output 目录）。",
        )
    root = inputs[0]["path"]
    cmd = [
        sys.executable,
        str(ENTRY),
        "--input", root,
        "--output-dir", str(out_dir),
        "--no-native",
        "--timeout", str(max(60, min(args.timeout, 300))),
    ]
    if not args.report:
        cmd.append("--skip-report")
    started = os.path.getmtime(root)
    status_json = out_dir / "workflow_status.json"
    detect_json = out_dir / "detect_result.json"
    advisor_json = out_dir / "advisor" / "advisor.json"
    advisor_md = out_dir / "advisor" / "advisor.md"
    timing_path = out_dir / "step_timing.json"
    insight_path = out_dir / "insight_bottlenecks.json"
    current_json = {path: file_signature(path) for path in (timing_path, insight_path)}
    optional_before = (
        {path: file_signature(path) for path in (out_dir / "performance_report.html", advisor_md,
                                                 out_dir / "insight_bottlenecks.md",
                                                 out_dir / "insight_bottlenecks.html")}
        if args.report else {}
    )
    status_before = file_signature(status_json)
    detect_before = file_signature(detect_json)
    advisor_before = file_signature(advisor_json)
    proc = run_process(cmd, cwd=TOOL_DIR, timeout=args.timeout, log_path=out_dir / "vendor.log")
    if proc.get("timed_out"):
        raise AnalyzerError("timeout", f"超过 {args.timeout}s；已完成阶段在 {out_dir}", status="failed")

    if not is_fresh(status_json, status_before) or not is_fresh(detect_json, detect_before):
        raise AnalyzerError(
            "analyzer-failed",
            "没有生成新的 workflow_status.json / detect_result.json"
            "（复用输出目录时不会沿用上一次结果）。退出码 {code}；stderr：{err}".format(
                code=proc.get("exit_code"), err=tail(proc.get("stderr"), 800)
            ),
            status="failed",
        )

    status = read_json(status_json)
    detect = read_json(detect_json)
    workflow_status = status.get("status") or "failed"
    stages = status.get("stages") or {}
    # 上游命中缓存时 advisor 阶段标 reused、不重写文件；这时读回的是同一输入的
    # 缓存结论，不是上一次别的输入留下的旧结果。
    advisor_reused = any(
        isinstance(item, dict) and item.get("status") == "reused"
        for name, item in stages.items()
        if str(name).startswith("advisor")
    )
    advisor = read_json(advisor_json) if (is_fresh(advisor_json, advisor_before) or advisor_reused) else {}
    unsupported = [name for name, item in stages.items() if isinstance(item, dict) and item.get("status") == "unsupported"]
    failed = [name for name, item in stages.items() if isinstance(item, dict) and item.get("status") == "failed"]

    findings = []
    timing = read_json(timing_path) if is_fresh(timing_path, current_json[timing_path]) else {}
    insight = read_json(insight_path) if is_fresh(insight_path, current_json[insight_path]) else {}
    longest = timing.get("longest_step")
    widest = timing.get("widest_step")
    scope = "采集窗/整段 Prof" if timing.get("scope") in ("capture_window", "whole_prof") else "Step"
    if longest:
        findings.append({
            "claim": (f"平均 Stage 耗时最长的{scope}是 {longest['step']}（{longest['stage_mean_ms']:.3f} ms，"
                      f"覆盖 {longest['ranks_observed']} 个 rank），"
                      f"其中 rank {longest['slowest_rank']} 最慢（{longest['slowest_rank_stage_ms']:.3f} ms）"),
            "evidence": "step_timing.json longest_step",
            "kind": "fact",
        })
    if widest:
        findings.append({
            "claim": (f"{scope} {widest['step']} 的卡间 Stage 极差最大（{widest['rank_spread_ms']:.3f} ms，"
                      f"rank {widest['fastest_rank']} 至 rank {widest['slowest_rank']}，"
                      f"覆盖 {widest['ranks_observed']} 个 rank）"),
            "evidence": "step_timing.json widest_step",
            "kind": "fact",
        })
    if advisor and not timing.get("mixed_scope"):
        ratios = [f"{advisor[key]:.1%}" if advisor.get(key) is not None else "未知"
                  for key in ("computing_ratio", "communication_ratio", "free_ratio")]
        findings.append({
            "claim": f"采集范围内的计算、未掩盖通信、空闲占比分别为 {' / '.join(ratios)}",
            "evidence": "advisor/advisor.json",
            "kind": "fact",
        })
    coverage = status.get("coverage") or {}
    findings.append(
        {
            "claim": (
                f"覆盖 {len(coverage.get('observed_ranks') or [])} 个 rank、"
                f"{coverage.get('unique_step_count', 0)} 个 step；模式 {detect.get('mode')}"
            ),
            "evidence": "workflow_status.json coverage",
            "kind": "fact",
        }
    )
    if unsupported:
        findings.append(
            {
                "claim": "部分阶段无数据、已跳过：" + "、".join(unsupported),
                "evidence": "workflow_status.json stages",
                "kind": "fact",
            }
        )

    missing = [f"阶段 {name} 无可用数据" for name in unsupported]
    missing.extend(f"阶段失败：{name}" for name in failed)
    if detect.get("mode") == "cluster":
        cluster_out = Path(root) / "cluster_analysis_output"
        if cluster_out.is_dir() and cluster_out.stat().st_mtime >= started:
            missing.append(
                "上游在多卡 prof 根目录下写了 cluster_analysis_output（输入目录被写入）；"
                "需要输入只读时先把 prof 复制到工作区"
            )

    def stage_has_data(name):
        return (stages.get(name) or {}).get("status") in ("done", "reused")

    artifacts = [str(path) for path, before in current_json.items() if is_fresh(path, before)]
    artifacts.extend([str(status_json), str(detect_json)])
    if advisor:
        artifacts.append(str(advisor_json))
    derived = (detect.get("cluster_output") or {}).get("report_data_dir")
    if derived and timing.get("source", {}).get("field") == "time_summary":
        path = Path(timing["source"]["artifact"])
        if path.is_file():
            artifacts.append(str(path))
        recipe_dir = Path(derived) / "recipes"
        if recipe_dir.is_dir():
            artifacts.append(str(recipe_dir))
        recipe_md = Path(derived) / "recipes_summary.md"
        if args.report and recipe_md.is_file():
            artifacts.append(str(recipe_md))
    if stage_has_data("compare_fallback"):
        artifacts.extend(str(path) for path in (out_dir / "compare").glob("compare_*.json") if path.is_file())
    if stage_has_data("swimlane_analyzer"):
        comparison = out_dir / "swimlane" / "swimlane_compare.json"
        if comparison.is_file():
            artifacts.append(str(comparison))
        comparison_md = comparison.with_suffix(".md")
        if args.report and comparison_md.is_file():
            artifacts.append(str(comparison_md))
    for rank in coverage.get("observed_ranks") or []:
        if stage_has_data(f"swimlane_analyzer_rank{rank}"):
            for suffix in (("json", "md") if args.report else ("json",)):
                path = out_dir / "swimlane" / f"swimlane_rank{rank}.{suffix}"
                if path.is_file():
                    artifacts.append(str(path))
    artifacts.extend(
        str(path) for path, before in optional_before.items()
        if is_fresh(path, before) or (path == advisor_md and advisor_reused and path.is_file())
    )
    html = out_dir / "performance_report.html"
    if args.report and workflow_status != "failed" and not is_fresh(html, optional_before[html]):
        missing.append("本次未生成请求的 HTML 报告，结构化结果已保留")
    if not timing.get("steps"):
        missing.append("未获取可用的 Stage 计时")
    if timing.get("mixed_scope"):
        missing.append("同时存在不同计时口径，保留每组统计，整体最长 Step 和卡间极差不排序")
    if timing.get("scope") in ("whole_prof", "capture_window"):
        missing.append("计时基于采集窗或整段 Prof，逐迭代耗时未知")

    summary = (
        f"{detect.get('mode', 'unknown')} 模式，{len(coverage.get('observed_ranks') or [])} 个 rank，"
        f"{coverage.get('unique_step_count', 0)} 个 step；workflow {workflow_status}。"
    )

    tool_status = "ok" if workflow_status == "complete" else "partial"
    if workflow_status == "failed":
        tool_status = "failed"
    if missing and tool_status == "ok":
        tool_status = "partial"
    payload = {
        "status": tool_status,
        "summary": clip(summary, 500),
        "findings": findings[:5],
        "missing": missing[:8],
        "artifacts": artifacts,
        "structured": {
            "coverage": {
                "observed_ranks": coverage.get("observed_ranks") or [],
                "expected_world_size": coverage.get("expected_world_size"),
                "missing_ranks": coverage.get("missing_ranks") or [],
                "unique_step_count": coverage.get("unique_step_count"),
                "rank_step_samples": coverage.get("rank_step_samples"),
                "synthetic_step_ranks": coverage.get("synthetic_step_ranks") or [],
                "known_step_count": coverage.get("known_step_count"),
                "mode": detect.get("mode"),
                "scope": timing.get("scope"),
                "mixed_scope": bool(timing.get("mixed_scope")),
                "stages": {
                    str(name): (item or {}).get("status")
                    for name, item in stages.items()
                    if isinstance(item, dict) and str(name) != "report_generator"
                },
            },
            "timing": {
                "unit": timing.get("unit", "ms"),
                "longest_step": timing.get("longest_step"),
                "widest_step": timing.get("widest_step"),
                "shares": timing.get("shares") or {},
            },
            "insight": {
                "summary": insight.get("summary"),
                "severity": insight.get("severity"),
            },
        },
    }
    if tool_status == "failed":
        payload["reason"] = "analyzer-failed"
        detail = (
            "上游 workflow 状态 failed；失败阶段："
            + ("、".join(failed) if failed else "未记录")
        )
        errors = [str(item) for item in (status.get("errors") or []) if str(item).strip()]
        if errors:
            detail += "；原因：" + "；".join(errors[:3])
        payload["detail"] = detail
    return payload


if __name__ == "__main__":
    sys.exit(run_adapter(ANALYZER, VERSION, analyze, "单份 Prof 的端到端性能分析"))
