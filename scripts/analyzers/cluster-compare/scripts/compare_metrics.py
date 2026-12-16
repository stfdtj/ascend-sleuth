"""Shared data preparation for the cluster comparison reports."""
from collections import defaultdict
from itertools import zip_longest
import json
import math
import re


def label_order(label):
    return (0, int(label), label) if label.isdecimal() else (1, label.casefold(), label)


def ordinal_step_pairs(a, b):
    """仅在两侧有 Step 且编号完全不重叠时按采集顺序对齐。"""
    if not a or not b or a.keys() & b.keys():
        return [], ""
    a_order, b_order = (sorted(steps, key=label_order) for steps in (a, b))
    pairs = [(f"对齐{i}：A {sa if sa is not None else '—'} ↔ B {sb if sb is not None else '—'}", sa, sb)
             for i, (sa, sb) in enumerate(zip_longest(a_order, b_order), 1)]
    note = (f"两侧采集的 Step 编号不重叠（基准 A：{'、'.join(a_order)}；对比 B：{'、'.join(b_order)}）。"
            "按采集顺序对齐（A 第 i 个 Step ↔ B 第 i 个 Step），并据此计算 B − A。"
            "配对的 Step 并非同一迭代，结果仅用于形态对比，不能作为逐步性能结论。")
    return pairs, note


def finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def first(row, fields):
    return next((row[key] for key in fields if row.get(key) not in (None, "")), None)


# Metric order is shared with the Rank chart. All step_statistic formats use μs.
RANK_FIELDS = (
    ("stage_time", "stage", "Stage"),
    ("communication_time", "communication", "Communication"),
    ("free_time", "free", "Free"),
    ("overlap_communication_time", "overlapped", "Overlapped"),
    ("pure_communication_time", "communication_not_overlapped", "Communication(Not Overlapped)"),
    ("compute_time", "computing", "Computing"),
)
SUMMARY_FIELDS = ("avg_stage", "avg_comm", "avg_free", "avg_overlap", "avg_pure_comm", "avg_compute")


def time_difference(total, part):
    return total - part if total is not None and part is not None and total >= part else None


def rank_times(row, fields):
    stage, comm, free, overlap, pure_comm, compute = [
        finite_number(first(row, aliases)) for aliases in fields
    ]
    if overlap is None:
        overlap = time_difference(comm, pure_comm)
    if pure_comm is None:
        pure_comm = time_difference(comm, overlap)
    return (stage, comm, free, overlap, pure_comm, time_difference(compute, overlap))


def cluster_rank_steps(data):
    steps = defaultdict(dict)
    duplicates = {}
    for row in data.get("step_statistic", []):
        if str(first(row, ("type", "Type")) or "rank").lower() != "rank":
            continue
        step = first(row, ("step_id", "step", "Step"))
        rank = first(row, ("rank_id", "index", "Index"))
        if step is None or rank is None:
            continue
        step, rank = str(step), str(rank)
        values = rank_times(row, RANK_FIELDS)
        step_rows = steps[step]
        if rank in step_rows:
            key = (step, rank)
            if key not in duplicates:
                duplicates[key] = [[value or 0, int(value is not None)] for value in step_rows[rank]]
            for totals, value in zip(duplicates[key], values):
                if value is not None:
                    totals[0] += value
                    totals[1] += 1
        else:
            step_rows[rank] = values
    for (step, rank), totals in duplicates.items():
        steps[step][rank] = [total / count if count else None for total, count in totals]
    return steps


def rank_chart_data(data_a, data_b):
    clusters = (data_a, data_b)
    a, b = (cluster_rank_steps(data) for data in clusters)
    summary_only = [name for name, steps, data in zip(("A", "B"), (a, b), clusters)
                    if not steps and data.get("rank_summary")]
    use_summary = not a and not b and bool(summary_only)
    if use_summary:
        a, b = ({"跨 Step 均值": {
            str(rank): rank_times(row, [(field,) for field in SUMMARY_FIELDS])
            for rank, row in data.get("rank_summary", {}).items()
        }} for data in clusters)

    pairs, pairing_note = ordinal_step_pairs(a, b)
    if not pairs:
        pairs = [(step, step, step) for step in sorted(a.keys() | b.keys(), key=label_order)]

    ranks = sorted({rank for cluster in (a, b) for rows in cluster.values() for rank in rows}, key=label_order)
    rank_index = {rank: index for index, rank in enumerate(ranks)}

    def pack(rows):
        values = []
        for rank, times in rows.items():
            values.append(rank_index[rank])
            values.extend(round(value / 1000, 9) if value is not None else None for value in times)
        return values

    return {
        "ranks": ranks,
        "steps": [[label, pack(a.get(sa, {})), pack(b.get(sb, {}))] for label, sa, sb in pairs],
        "pairing": "ordinal" if pairing_note else None,
        "pairingNote": pairing_note,
        "summaryOnly": summary_only,
        "usesSummary": use_summary,
    }


COMM_TYPES = (
    "BatchSendRecv", "BatchSendReceive", "AllGatherV", "AllGather", "AllReduce",
    "AllToAllVC", "AllToAllV", "AllToAll", "ReduceScatterV", "ReduceScatter",
    "Broadcast", "Reduce", "Scatter", "Gather", "SendRecv", "SendReceive", "Send",
    "Receive", "Recv", "Barrier",
)
COMM_LABELS = {kind.lower(): kind for kind in COMM_TYPES}
COMM_LABELS.update(batchsendreceive="BatchSendRecv", sendreceive="SendRecv", recv="Receive")
COMM_TYPE_PATTERN = re.compile("|".join(sorted(COMM_LABELS, key=len, reverse=True)))


def communication_type(name):
    name = name.partition("@")[0].strip().lower()
    if not name or name.startswith("total"):
        return None
    name = re.sub(r"^(?:hcom|hccl|nccl)", "", name)
    match = COMM_TYPE_PATTERN.match(re.sub(r"[^a-z0-9]", "", name))
    return COMM_LABELS[match[0]] if match else "其他通信"


def communication_top_differences(data_a, data_b):
    """Rank comparable operators by signed mean elapsed difference (B − A)."""
    def elapsed_by_name(data):
        divisor = 1 if data.get("format") == "text" else 1000
        entries = {}
        for op in data.get("comm_time_ops", []):
            name = first(op, ("op_name", "hccl_op_name"))
            elapsed = finite_number(first(op, ("avg_elapsed", "avg_elapsed_time")))
            complete = op.get("measured_count", op.get("cnt")) == op.get("cnt")
            if name and communication_type(name) and elapsed is not None and complete:
                entries[name] = elapsed / divisor
        return entries

    a, b = (elapsed_by_name(data) for data in (data_a, data_b))
    groups = defaultdict(list)
    for name in a.keys() & b.keys():
        groups[communication_type(name)].append((name, a[name], b[name], b[name] - a[name]))
    top = {kind: sorted(rows, key=lambda row: (-row[3], row[0]))[:10] for kind, rows in sorted(groups.items())}
    partial = [name for name, data in zip(("A", "B"), (data_a, data_b))
               if data.get("comm_time_ops") and not data.get("comm_time_ops_complete")]
    notes = []
    if a.keys() ^ b.keys():
        notes.append(f"{len(a.keys() ^ b.keys())} 个算子仅在一侧有耗时，未参与排名。")
    if partial:
        notes.append(f"集群 {'、'.join(partial)} 的旧提取结果可能只含全局 Top 20，重新提取后可获得完整排名。")
    for side, data in (("A", data_a), ("B", data_b)):
        missing = sum(op.get("measured_count", op.get("cnt")) != op.get("cnt")
                      for op in data.get("comm_time_ops") or [])
        if missing:
            notes.append(f"{side} 侧 {missing} 个算子有缺失的耗时样本，未纳入排名。")
    return top, notes


COMM_DIFF_UNIT = "μs"
COMM_DIFF_NOTE = "HCCL 微算子单次耗时为微秒量级，平均耗时与差值以 μs 展示。"


def communication_diff_display(data_a, data_b):
    groups, notes = communication_top_differences(data_a, data_b)
    return {kind: [(name, *(round(value * 1000, 3) or 0.0 for value in (a, b, delta)))
                   for name, a, b, delta in rows] for kind, rows in groups.items()}, notes


def inline_json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")


TIMING_FIELDS = {
    "stage": ("stage_time", "stage", "Stage"),
    "compute": ("compute_time", "computing", "Computing"),
    "comm": ("communication_time", "communication", "Communication"),
    "free": ("free_time", "free", "Free"),
    "overlap": ("overlap_communication_time", "overlapped", "Overlapped"),
}


def paired_step_differences(data_a, data_b):
    steps_a, steps_b = (data.get("step_summary") or {} for data in (data_a, data_b))
    pairs = [(step, step) for step in sorted(steps_a.keys() & steps_b.keys(), key=label_order)]
    shape_only = not pairs
    if shape_only:
        ordered, _ = ordinal_step_pairs(steps_a, steps_b)
        pairs = [(a, b) for _, a, b in ordered if a is not None and b is not None]
    if not pairs:
        return {}
    result = {"steps": len(pairs), "shape_only": shape_only, "pairs": [], "coverage": {},
              "unit": "ms", "basis": "B minus A means over each side's observed ranks, per paired label"}
    for step_a, step_b in pairs:
        ranks_a = set(steps_a[step_a].get("observed_ranks") or [])
        ranks_b = set(steps_b[step_b].get("observed_ranks") or [])
        row = {"step_a": step_a, "step_b": step_b, "a_ms": {}, "b_ms": {}, "delta_ms": {},
               "rank_coverage": {"a": len(ranks_a), "b": len(ranks_b), "common": len(ranks_a & ranks_b),
                                 "match": ranks_a == ranks_b if ranks_a and ranks_b else None}}
        for field in TIMING_FIELDS:
            a = finite_number(steps_a[step_a].get(f"avg_{field}"))
            b = finite_number(steps_b[step_b].get(f"avg_{field}"))
            row["a_ms"][field] = a / 1000 if a is not None else None
            row["b_ms"][field] = b / 1000 if b is not None else None
            row["delta_ms"][field] = (b - a) / 1000 if a is not None and b is not None else None
        result["pairs"].append(row)
    result["matching_rank_pairs"] = sum(row["rank_coverage"]["match"] is True for row in result["pairs"])
    result["scoped_labels"] = any(
        step == "prof" or re.fullmatch(r"w\d+", step) for pair in pairs for step in pair
    )
    for field in TIMING_FIELDS:
        values = [row["delta_ms"][field] for row in result["pairs"] if row["delta_ms"][field] is not None]
        result["coverage"][field] = len(values)
        result[f"{field}_ms"] = sum(values) / len(values) if values else None
    return result


def rank_stage_differences(data_a, data_b):
    a, b = (data.get("rank_summary") or {} for data in (data_a, data_b))
    rows = []
    for rank in sorted(a.keys() | b.keys(), key=label_order):
        base = finite_number(a.get(rank, {}).get("avg_stage"))
        compare = finite_number(b.get(rank, {}).get("avg_stage"))
        rows.append({
            "rank": rank, "a_ms": base / 1000 if base is not None else None,
            "b_ms": compare / 1000 if compare is not None else None,
            "delta_ms": (compare - base) / 1000 if base is not None and compare is not None else None,
            "delta_pct": (compare - base) / base * 100 if base and compare is not None else None,
        })
    return sorted(rows, key=lambda row: -abs(row["delta_ms"] or 0))


def comm_diff_rows(data_a, data_b):
    groups, notes = communication_diff_display(data_a, data_b)
    rows = {kind: [{"name": name, "a": a, "b": b, "delta": delta} for name, a, b, delta in ops]
            for kind, ops in groups.items()}
    return {"unit": COMM_DIFF_UNIT, "groups": rows, "notes": notes,
            "basis": "same operator name, mean elapsed time, B minus A, top 10 per type"}


def get_eff_bw(entry):
    """读取带宽记录的有效吞吐字段（旧 JSON 无此字段时按 avg_size/avg_time 现算）"""
    eff = entry.get("effective_bw")
    if eff is not None:
        try:
            return float(eff)
        except (TypeError, ValueError):
            pass
    size = float(entry.get("avg_size", 0) or 0)
    t = float(entry.get("avg_time", 0) or 0)
    return round(size / t, 4) if t > 1e-9 else 0




def cluster_time_overview(data_a, data_b):
    """Across each side's own steps, preserving the report's unpaired mean."""
    result = {"unit": "μs", "basis": "mean over all exported step labels in each cluster independently"}
    for label, data in (("a", data_a), ("b", data_b)):
        steps = list((data.get("step_summary") or {}).values())
        averages = {}
        for field in TIMING_FIELDS:
            values = [finite_number(row.get(f"avg_{field}")) for row in steps]
            averages[field] = sum(values) / len(values) if values and None not in values else None
        result[label] = averages
    a, b = result["a"], result["b"]
    result["delta"] = {
        field: b[field] - a[field] if a[field] is not None and b[field] is not None else None
        for field in TIMING_FIELDS
    }
    stage_delta, stage_base = result["delta"]["stage"], a["stage"]
    pct = stage_delta / stage_base * 100 if stage_delta is not None and stage_base else None
    result["stage_change_pct"] = pct
    result["contribution_threshold_pct"] = 1.0
    result["contribution_pct"] = {
        field: round(delta / stage_delta, 4) * 100
        if delta is not None and pct is not None and abs(pct) >= 1.0 else None
        for field, delta in result["delta"].items() if field in ("compute", "comm", "free")
    }
    return result


def bandwidth_differences(data_a, data_b):
    def values(data):
        result = {}
        for entry in data.get("comm_bandwidth") or []:
            kind = entry.get("transport_type", entry.get("band_type", "?"))
            average = finite_number(entry.get("avg_bw", entry.get("bandwidth_size")))
            effective = finite_number(entry.get("effective_bw"))
            if effective is None:
                size, time = (finite_number(entry.get(field)) for field in ("avg_size", "avg_time"))
                if size is not None and time is not None and time > 1e-9:
                    effective = get_eff_bw(entry)
            result[kind] = (average, effective)
        return result

    def measures(av, ae, bv, be):
        return {
            "a_avg": av, "b_avg": bv, "a_effective": ae, "b_effective": be,
            "avg_delta_pct": round((bv - av) / av, 4) * 100 if av and bv is not None else None,
            "effective_delta_pct": round((be - ae) / ae, 4) * 100 if ae and be is not None else None,
        }

    def mean(values, column):
        readings = [row[column] for row in values.values()]
        return round(sum(readings) / len(readings), 2) if readings and None not in readings else None

    a, b = values(data_a), values(data_b)
    rows = []
    for kind in sorted(a.keys() | b.keys()):
        av, ae = a.get(kind, (None, None))
        bv, be = b.get(kind, (None, None))
        rows.append({"type": kind, **measures(av, ae, bv, be)})
    return {"unit": "GB/s", "rows": rows,
            "overall": measures(mean(a, 0), mean(a, 1), mean(b, 0), mean(b, 1))}


def comparison_facts(data_a, data_b):
    return {
        "step_timing": paired_step_differences(data_a, data_b),
        "rank_stage": rank_stage_differences(data_a, data_b),
        "communication": comm_diff_rows(data_a, data_b),
        "unpaired_time_overview": cluster_time_overview(data_a, data_b),
        "bandwidth": bandwidth_differences(data_a, data_b),
    }


def report_timing_limits(comparison):
    limits = []
    if any(value is None for side in ("a", "b") for value in comparison["unpaired_time_overview"][side].values()):
        limits.append("部分耗时字段未知")
    step = comparison["step_timing"]
    if step.get("shape_only"):
        limits.append("Step 按采集顺序配对")
    if step.get("scoped_labels"):
        limits.append("含采集窗或整段 Prof 标签")
    if step and step["matching_rank_pairs"] < step["steps"]:
        limits.append("配对的 rank 集合不一致或未知")
    return limits


def report_scope_summary(comparison, data_a, data_b):
    parts = []
    for side, data in (("A", data_a), ("B", data_b)):
        parts.append(
            f"{side} 侧 {len(data.get('rank_summary') or {})} 个 rank、"
            f"{len(data.get('step_summary') or {})} 个 step"
        )
    step = comparison.get("step_timing") or {}
    if step:
        pairing = "按采集顺序配对" if step.get("shape_only") else "按共同 Step 编号配对"
        parts.append(
            f"{pairing} {step.get('steps', 0)} 个 Step，"
            f"{step.get('matching_rank_pairs', 0)} 个配对的 rank 集合一致"
        )
    tables = sorted(
        set(data_a.get("tables_empty") or []) | set(data_b.get("tables_empty") or [])
    )
    if tables:
        parts.append("缺失可选表：" + "、".join(tables))
    return "；".join(parts)
