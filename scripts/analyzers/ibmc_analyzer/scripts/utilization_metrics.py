"""Normalize the sampled iBMC telemetry also used by the optional charts."""
import math
from datetime import datetime


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def timestamp_values(sample):
    for line in (sample or '').splitlines():
        stamp, separator, raw = line.partition('#')
        if separator and stamp.strip():
            yield stamp.strip(), number(raw)


def utilization_series(machine):
    utilization = machine.get("utilization") or {}
    sample = (machine.get("power_stat") or {}).get("sample") or ""
    power_stats = []
    for line in sample.splitlines()[1:]:
        columns = line.split(",")
        if len(columns) >= 4:
            power_stats.append({"time": columns[0].strip(),
                                **dict(zip(("current", "average", "peak"), map(number, columns[1:4])))})
    power = [value for line in (utilization.get("power") or "").splitlines()
             for value in [number(line)] if value is not None]
    start_epoch = power.pop(0) if power and power[0] > 1000000000 else None
    hbm = {entry["file"]: [list(point) for point in timestamp_values(entry.get("sample"))]
           for entry in utilization.get("hbm_temp") or []}
    hbm_max = {}
    for samples in hbm.values():
        for stamp, value in samples:
            if value is not None:
                hbm_max[stamp] = max(hbm_max.get(stamp, value), value)
    return {
        "scope": "samples retained from iBMC dump; timestamps use the machine's clock",
        "power_statistics_w": power_stats,
        "power_view": {"start_epoch": start_epoch, "values_w": power[:400]},
        "inlet_c": [[entry["time"], number(entry.get("value"))]
                    for entry in utilization.get("env_temp") or []],
        "hbm_c_by_file": hbm,
        "hbm_max_c_by_timestamp": sorted(hbm_max.items()),
        "cpu_percent": [list(point) for point in timestamp_values(utilization.get("cpu_utilise"))],
        "memory_percent": [list(point) for point in timestamp_values(utilization.get("mem_utilise"))],
    }


def timestamp_to_unix(ts_str):
    """'2026/08/13 16:10:04' → unix 秒。失败返回 None。

    时间源为 iBMC 采样文件（env_web_view.dat / *_hbm_webview.dat）中的原始墙钟
    字符串，按本地时区解析（naive strptime + timestamp()），与 parse_bmc_collect.py
    侧 SEL 时间（同样按本地时区生成）口径一致，不涉及 UTC 换算。
    """
    try:
        dt = datetime.strptime(ts_str.strip(), "%Y/%m/%d %H:%M:%S")
        return int(dt.timestamp())
    except Exception:
        return None
