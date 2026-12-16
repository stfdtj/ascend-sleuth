#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两个集群 profiling 数据的比对适配器。

上游实现：scripts/analyzers/cluster-compare/scripts/{cluster_data_extractor,generate_cluster_report,generate_cluster_md}.py
输入按 A（基准）、B（对比）顺序给两份集群数据目录；只接受已有 cluster_analysis_output（DB/TEXT），
不在诊断里安装 msprof-analyze、也不从原始采集数据自动生成。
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
    write_json,
)

ANALYZER = "cluster-compare"
VERSION = UPSTREAM_COMMIT
TOOL_DIR = HERE
EXTRACT = TOOL_DIR / "scripts" / "cluster_data_extractor.py"
REPORT = TOOL_DIR / "scripts" / "generate_cluster_report.py"
REPORT_MD = TOOL_DIR / "scripts" / "generate_cluster_md.py"
sys.path.insert(0, str(EXTRACT.parent))
from compare_metrics import comparison_facts  # noqa: E402


def _extract(path: str, output: Path, args) -> dict:
    before = file_signature(output)
    proc = run_process(
        [sys.executable, str(EXTRACT), "--data-dir", path, "--output", str(output), "--no-advanced"],
        cwd=TOOL_DIR,
        timeout=args.timeout,
        log_path=output.with_suffix(".log"),
    )
    if proc.get("timed_out"):
        raise AnalyzerError("timeout", f"数据提取超过 {args.timeout}s", status="failed")
    fresh = is_fresh(output, before)
    if proc.get("exit_code") not in (0, None) or not fresh:
        raise AnalyzerError(
            "bad-input",
            f"{path} 不是可用的集群数据目录（需 cluster_analysis_output 下 DB 或 "
            f"cluster_step_trace_time.csv + communication_group.json）。"
            + ("没有生成新的提取结果；" if not fresh else "")
            + f"退出码 {proc.get('exit_code')}；stderr：{tail(proc.get('stderr'), 500)}",
        )
    return read_json(output)


def _delta(value) -> str:
    return "未采到" if value is None else f"{value:+.3f}"


def _side_scope(data: dict) -> dict:
    return {
        "format": data.get("format"),
        "steps": len(data.get("step_summary") or {}),
        "ranks": len(data.get("rank_summary") or {}),
        "tables_empty": data.get("tables_empty") or [],
    }


def analyze(inputs, out_dir: Path, args) -> dict:
    if not EXTRACT.is_file():
        raise AnalyzerError("analyzer-not-installed", f"缺上游入口：{EXTRACT}", status="failed")
    if len(inputs) != 2 or any(item["kind"] != "dir" for item in inputs):
        raise AnalyzerError(
            "bad-input",
            "接受两份集群数据目录，顺序为 A（基准）、B（对比）；每份需含 cluster_analysis_output 的 DB 或 TEXT。",
        )

    data_a_path = out_dir / "data_a.json"
    data_b_path = out_dir / "data_b.json"
    data_a = _extract(inputs[0]["path"], data_a_path, args)
    data_b = _extract(inputs[1]["path"], data_b_path, args)

    facts = comparison_facts(data_a, data_b)
    diff = facts["step_timing"]
    if not diff:
        raise AnalyzerError("bad-input", "两份数据没有可配对的 Step，先确认两次采集的 step 范围。")
    communication = facts["communication"]
    comparison = out_dir / "comparison.json"
    write_json(comparison, {
        "sources": {"a": str(data_a_path), "b": str(data_b_path)},
        **facts,
    })

    pairing = "按采集顺序配对" if diff["shape_only"] else "共同"
    label = "采集范围" if diff["scoped_labels"] else "Step"
    rank_mismatch = diff["matching_rank_pairs"] < diff["steps"]
    findings = [
        {
            "claim": (
                "{pairing} {steps} 个{label}：Stage 平均差 {stage} ms，计算 {compute} ms，"
                "通信 {comm} ms，空闲 {free} ms（B−A）"
            ).format(
                steps=diff["steps"],
                pairing=pairing,
                label=label,
                stage=_delta(diff.get("stage_ms")),
                compute=_delta(diff.get("compute_ms")),
                comm=_delta(diff.get("comm_ms")),
                free=_delta(diff.get("free_ms")),
            ),
            "evidence": "comparison.json step_timing",
            "kind": "candidate" if diff["shape_only"] or rank_mismatch or diff["scoped_labels"] else "fact",
        }
    ]
    tables_empty = sorted(set(data_a.get("tables_empty") or []) | set(data_b.get("tables_empty") or []))
    if tables_empty:
        findings.append(
            {
                "claim": "缺失的可选数据：" + "、".join(tables_empty) + "；通信带宽/矩阵相关结论不可用。",
                "evidence": "data_a.json tables_empty",
                "kind": "fact",
            }
        )
    operators = [row for rows in communication["groups"].values() for row in rows]
    if operators:
        top = max(operators, key=lambda row: row["delta"])
        findings.insert(1, {
            "claim": (f"同名通信算子中，{top['name']} 的平均耗时差 B−A 排第一："
                      f"{top['delta']:+.3f} μs（A {top['a']:.3f} μs，B {top['b']:.3f} μs）"),
            "evidence": "comparison.json communication.groups",
            "kind": "fact",
        })
    basis = "两侧各自观测的 Stage 均值差" if rank_mismatch else "Stage 平均差"
    summary = (f"集群比对（A 基准 → B 对比）：{pairing} {diff['steps']} 个{label}，"
               f"{basis} {_delta(diff['stage_ms'])} ms（B − A）。")
    artifacts = [str(comparison), str(data_a_path), str(data_b_path)]
    missing = [f"缺可选表：{item}" for item in tables_empty]
    missing.extend(
        f"{name} 仅 {diff['coverage'][field]}/{diff['steps']} 个配对 Step 有完整读数"
        for field, name in (("stage", "Stage"), ("compute", "计算"), ("comm", "通信"), ("free", "空闲"))
        if diff["coverage"][field] < diff["steps"]
    )
    if args.report:
        for entry, output in ((REPORT, out_dir / "cluster_compare_report.html"),
                              (REPORT_MD, out_dir / "cluster_compare_report.md")):
            before = file_signature(output)
            proc = run_process(
                [sys.executable, str(entry), "--data-a", str(data_a_path), "--data-b", str(data_b_path),
                 "--comparison", str(comparison), "--output", str(output)],
                cwd=TOOL_DIR, timeout=args.timeout, log_path=output.with_suffix(output.suffix + ".log"),
            )
            if proc.get("exit_code") == 0 and is_fresh(output, before):
                artifacts.append(str(output))
            else:
                missing.append(f"未生成请求的 {output.name}，结构化结果已保留")
    if rank_mismatch:
        missing.append("部分配对的 rank 集合不一致或未知，差值仅比较两侧各自观测的平均值")
    if diff["scoped_labels"]:
        missing.append("含采集窗或整段 Prof 标签，需核对采集范围与负载")
    if diff["shape_only"]:
        missing.append("两侧 Step 编号不重叠，按采集顺序配对，仅用于形态比较。需要同一迭代的证据才能判断逐步性能。")
    return {
        "status": "partial" if missing else "ok",
        "summary": clip(summary, 500),
        "findings": findings[:5],
        "missing": missing[:8],
        "artifacts": artifacts,
        "structured": {
            "coverage": {
                "a": _side_scope(data_a),
                "b": _side_scope(data_b),
                "step_pairs": diff["steps"],
                "matching_rank_pairs": diff["matching_rank_pairs"],
                "shape_only": diff["shape_only"],
                "scoped_labels": diff["scoped_labels"],
            },
            "step_timing": {
                key: value for key, value in diff.items() if key != "pairs"
            },
            "communication": communication,
        },
    }


if __name__ == "__main__":
    sys.exit(run_adapter(ANALYZER, VERSION, analyze, "两个集群 profiling 数据的劣化归因比对"))
