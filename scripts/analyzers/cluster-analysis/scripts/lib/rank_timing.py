"""Normalize rank timings and embed the same chart in both HTML reports."""
from collections import defaultdict
import json
from pathlib import Path

from lib.common import to_f


_ASSETS = Path(__file__).resolve().parents[1] / 'report_assets'
_TIME_FIELDS = (
    ('stage(us)', 'stage', 'Stage', 'stage_time'),
    ('communication(us)', 'communication', 'Communication', 'communication_time'),
    ('free(us)', 'free', 'Free', 'free_time'),
    ('overlapped(us)', 'overlapped', 'Overlapped', 'overlap_communication_time'),
    ('communication_not_overlapped(us)', 'communication_not_overlapped',
     'Communication(Not Overlapped)', 'pure_communication_time'),
    ('computing(us)', 'computing', 'Computing', 'compute_time'),
)


def _get(row, fields):
    return next((row[key] for key in fields if key in row), None)


def _label_order(label):
    return (0, int(label), label) if label.isdecimal() else (1, 0, label)


def legacy_zero_fields(base_info):
    """Older fallback DBs recorded unknown optional timings as zero."""
    if base_info.get('optional_step_values') == 'null':
        return {}
    try:
        unknown = json.loads(base_info.get('unknown_summary_metrics', '{}'))
    except (TypeError, ValueError):
        return {}
    if not isinstance(unknown, dict):
        return {}
    optional = {'Communication', 'Overlapped'}
    return {rank: sorted(optional.intersection(fields)) for rank, fields in unknown.items()
            if isinstance(fields, list) and optional.intersection(fields)}


def rank_timing_panel(rows, legacy_fields=None):
    legacy_fields = legacy_fields or {}
    steps = defaultdict(dict)
    ranks = set()
    for row in rows:
        rank = _get(row, ('rank', 'rank_id', 'index', 'Index'))
        step = _get(row, ('step', 'step_id', 'Step'))
        if rank is None or rank == '' or step is None or step == '':
            continue
        rank, step = str(rank), str(step)
        stage, comm, free, overlap, pure_comm, compute = [
            to_f(_get(row, fields), None) for fields in _TIME_FIELDS]
        unknown = legacy_fields.get(rank, ())
        if comm == 0 and 'Communication' in unknown:
            comm = None
        if overlap == 0 and 'Overlapped' in unknown:
            overlap = None
        if overlap is None and comm is not None and pure_comm is not None and comm >= pure_comm:
            overlap = comm - pure_comm
        pure_compute = max(0, compute - overlap) if compute is not None and overlap is not None else None
        times = (stage, comm, free, overlap, pure_comm, pure_compute)
        ranks.add(rank)
        steps[step][rank] = [round(value / 1000, 6) if value is not None else None for value in times]

    if not steps:
        return '<p>暂无逐卡耗时数据。</p>'
    ranks = sorted(ranks, key=_label_order)
    index = {rank: i for i, rank in enumerate(ranks)}
    data = {'ranks': ranks, 'steps': [[step, [[index[rank], *times] for rank, times in steps[step].items()]]
                                    for step in sorted(steps, key=_label_order)]}
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', '\\u003c')
    template = (_ASSETS / 'rank_timing.html').read_text(encoding='utf-8')
    script = (_ASSETS / 'rank_timing.js').read_text(encoding='utf-8')
    return template.replace('{{RANK_TIMING_JS}}', script).replace('{{RANK_TIMING_DATA}}', payload)


_PARTS = {
    'compute_ms': 'computing(us)',
    'uncovered_comm_ms': 'communication_not_overlapped(us)',
    'free_ms': 'free(us)',
}


def complete_average(rows, key):
    values = [to_f(row.get(key), None) for row in rows]
    return sum(values) / len(values) if values and None not in values else None


def summarize_steps(rows, scope=None):
    """Aggregate the same Rank × Step rows used by the report, in ms."""
    grouped = defaultdict(list)
    for row in rows:
        if to_f(row.get('stage(us)'), None) is not None:
            grouped[str(row['step'])].append(row)
    steps = []
    for step in sorted(grouped, key=lambda s: (len(s), s) if s.isdigit() else (99, s)):
        members = grouped[step]
        fastest = min(members, key=lambda row: to_f(row['stage(us)']))
        slowest = max(members, key=lambda row: to_f(row['stage(us)']))
        low = to_f(fastest['stage(us)']) / 1000
        high = to_f(slowest['stage(us)']) / 1000
        rank_count = len({row['rank'] for row in members})
        item = {'step': step, 'ranks_observed': rank_count,
                'stage_mean_ms': complete_average(members, 'stage(us)') / 1000,
                'slowest_rank': slowest['rank'], 'slowest_rank_stage_ms': high,
                'fastest_rank': fastest['rank'], 'fastest_rank_stage_ms': low,
                'rank_spread_ms': high - low if rank_count > 1 else None}
        for metric, key in _PARTS.items():
            avg = complete_average(members, key)
            item[metric] = avg / 1000 if avg is not None else None
        steps.append(item)

    comparable = [row for row in steps if row['rank_spread_ms'] is not None]
    stage_mean = complete_average(rows, 'stage(us)')
    shares = {}
    for metric, key in _PARTS.items():
        avg = complete_average(rows, key)
        shares[metric.replace('_ms', '')] = avg / stage_mean if avg is not None and stage_mean else None
    scopes = {str(row.get('scope') or scope or 'unknown') for row in rows}
    if any(str(row['step']) == 'prof' for row in rows):
        scopes.add('whole_prof')
    mixed = len(scopes) > 1 or any('+' in item or item == 'mixed' for item in scopes)
    if scope is None and scopes == {'unknown', 'whole_prof'}:
        mixed = any(str(row['step']) != 'prof' for row in rows)
        scope = 'mixed' if mixed else 'whole_prof'
    return {'unit': 'ms', 'basis': 'Stage mean across observed ranks; spread = max - min within the same step',
            'steps': steps, 'shares': shares if not mixed else dict.fromkeys(shares),
            'scope': scope, 'mixed_scope': mixed,
            'longest_step': max(steps, key=lambda row: row['stage_mean_ms'], default=None) if not mixed else None,
            'widest_step': max(comparable, key=lambda row: row['rank_spread_ms'], default=None) if not mixed else None}
