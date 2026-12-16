#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Host/CPU trace 离线分析适配器。

上游实现：scripts/analyzers/cpu-host-performance/analyzer/analyze_cpu_trace.py
只做离线解析；采集脚本、绑核执行入口不在本适配器调用范围内。
"""
from __future__ import annotations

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

ANALYZER = "cpu-host-performance"
VERSION = UPSTREAM_COMMIT
TOOL_DIR = HERE
ENTRY = TOOL_DIR / "analyzer" / "analyze_cpu_trace.py"


def analyze(inputs, out_dir: Path, args) -> dict:
    if not ENTRY.is_file():
        raise AnalyzerError("analyzer-not-installed", f"缺上游入口：{ENTRY}", status="failed")
    if len(inputs) != 1:
        raise AnalyzerError("bad-input", "一次只接受一份 trace 采集包/目录/文件。")
    target = inputs[0]["path"]

    data_path = out_dir / "report_data.json"
    before = file_signature(data_path)
    optional_before = {
        path: file_signature(path)
        for path in (
            out_dir / "cpu_binder_simple.py",
            out_dir / "bind_design.json",
        )
    }
    html = out_dir / "hostbound_report.html"
    if args.report:
        optional_before[html] = file_signature(html)
    cmd = [sys.executable, str(ENTRY), target, "-o", str(out_dir), "-q"]
    if not args.report:
        cmd.append("--no-report")
    proc = run_process(
        cmd,
        cwd=TOOL_DIR,
        timeout=args.timeout,
        log_path=out_dir / "vendor.log",
    )
    if proc.get("timed_out"):
        raise AnalyzerError("timeout", f"超过 {args.timeout}s", status="failed")
    if not is_fresh(data_path, before):
        detail = tail((proc.get("stderr") or "") + "\n" + (proc.get("stdout") or ""), 800)
        reason = "bad-input" if proc.get("exit_code") == 3 else "analyzer-failed"
        raise AnalyzerError(
            reason,
            "没有生成新的 report_data.json"
            f"（复用输出目录时不会沿用上一次结果；退出码 {proc.get('exit_code')}）。"
            f"{detail or '上游没有写出结果文件'}",
            status="failed",
        )

    data = read_json(data_path)
    diag = data.get("diagnosis") or {}
    findings_data = diag.get("findings") or []
    primary = diag.get("primary") or {}
    findings = []
    metrics = data.get("metrics") or {}
    scheduling = metrics.get("sched") or {}
    if scheduling.get("lat_p99") is not None:
        findings.append({
            "claim": f"已配对的 {scheduling.get('lat_count', 0)} 个调度唤醒样本，延迟 P99 为 {scheduling['lat_p99']:.3f} ms",
            "evidence": "report_data.json metrics.sched / metrics.scheduler_quality",
            "kind": "fact",
        })
    rankings = metrics.get("ai_rankings") or {}
    runtime = (rankings.get("top") or {}).get("runtime_sec") or {}
    if runtime.get("processes"):
        top = runtime["processes"][0]
        findings.append({
            "claim": (f"已归属的 AI 进程中，{top['name']} 累计运行 {top['runtime_sec']:.3f} CPU·秒"
                      f"（采集窗 {rankings['duration_sec']:.3f} 秒）"),
            "evidence": "report_data.json metrics.ai_rankings.top.runtime_sec.processes[0]",
            "kind": "fact",
        })
    if primary:
        evidence = primary.get("evidence") or []
        evidence_text = "；".join(
            f"{item.get('metric')}={item.get('value')}" for item in evidence[:3] if isinstance(item, dict)
        )
        findings.append(
            {
                "claim": (
                    f"{primary.get('title')}｜{primary.get('severity')}｜"
                    f"置信度 {primary.get('confidence')}｜{clip(evidence_text, 180)}"
                ),
                "evidence": "report_data.json diagnosis.primary",
                "kind": "candidate",
            }
        )
        if primary.get("possible_root_cause"):
            findings.append(
                {
                    "claim": f"候选根因：{primary.get('possible_root_cause')}",
                    "evidence": "report_data.json diagnosis.primary.possible_root_cause",
                    "kind": "candidate",
                }
            )
    for item in findings_data[:3]:
        if not isinstance(item, dict) or item.get("title") == primary.get("title"):
            continue
        findings.append(
            {
                "claim": f"{item.get('title')}｜{item.get('severity')}｜{item.get('confidence')}",
                "evidence": "report_data.json diagnosis.findings",
                "kind": "candidate",
            }
        )
    bind_design = out_dir / "bind_design.json"
    bind_design_available = is_fresh(bind_design, optional_before[bind_design])
    if bind_design_available:
        findings.append(
            {
                "claim": "绑核建议位于 bind_design.json，配套执行脚本为 cpu_binder_simple.py。现场执行需要核对目标进程和变更授权。",
                "evidence": str(bind_design),
                "kind": "fact",
            }
        )

    missing = []
    if not findings_data and not primary:
        missing.append("诊断没有给出任何问题项；可能事件不足或 trace 格式不受支持")
    if primary.get("causality") == "UNPROVEN":
        missing.append("Host 侧风险已观测，但 NPU 因果未证明；不能单独当作根因")
    if not bind_design_available:
        missing.append("本次没有生成 bind_design.json，绑核建议不可用")
    if args.report and not is_fresh(html, optional_before[html]):
        missing.append("本次未生成请求的 HTML 报告，结构化数据已保留")
    summary = (
        f"Host 分析规则状态 {diag.get('host_status', 'UNKNOWN')}；"
        f"规则命中：{primary.get('title') if primary else '无'}。"
    )

    artifacts = [str(data_path)]
    artifacts.extend(
        str(path)
        for path, signature in optional_before.items()
        if is_fresh(path, signature)
    )
    integrity = metrics.get("collection_integrity") or {}
    return {
        "status": "ok",
        "summary": clip(summary, 500),
        "findings": findings[:5],
        "missing": missing[:8],
        "artifacts": artifacts,
        "structured": {
            "coverage": {
                "events_ok": metrics.get("events_ok"),
                "available": sorted(str(item) for item in (metrics.get("available") or [])),
                "parse_stats": metrics.get("parse_stats") or {},
                "cpu_observation_coverage": metrics.get("cpu_observation_coverage") or {},
                "scheduler_quality": metrics.get("scheduler_quality") or {},
                "collection_integrity": {
                    "manifest_status": integrity.get("manifest_status"),
                    "ftrace": integrity.get("ftrace") or {},
                    "hostbound": integrity.get("hostbound") or {},
                    "gaps": integrity.get("gaps") or [],
                },
                "bind_design_available": bind_design_available,
            },
            "scheduling": scheduling,
            "ai_rankings": {
                "duration_sec": rankings.get("duration_sec"),
                "complete": rankings.get("complete"),
                "top_runtime_sec": (runtime.get("processes") or [])[:5],
            },
            "diagnosis": {
                "host_status": diag.get("host_status"),
                "primary": primary or None,
                "findings": [
                    {
                        "title": item.get("title"),
                        "severity": item.get("severity"),
                        "confidence": item.get("confidence"),
                    }
                    for item in findings_data
                    if isinstance(item, dict)
                ],
            },
        },
    }


if __name__ == "__main__":
    sys.exit(run_adapter(ANALYZER, VERSION, analyze, "Host/CPU trace 离线分析"))
