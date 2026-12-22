"""Derived local experiment summaries. No prompts, answers or candidate bodies."""
import hashlib
import json
import math


def _score(x):
    return type(x) in (int, float) and math.isfinite(x)


def coordinates(arm, scores, required):
    rows = []
    accepted = {x["candidate"] for x in arm.get("optimization_rounds", []) if x["accepted"]}
    for cid, values in scores.items():
        point = {"id": cid, "quality": sum(values.values()) / len(required),
                 "accepted": cid in accepted, "pareto": cid in (arm.get("pareto") or [])}
        costs = (arm.get("costs") or {}).get(cid, {})
        for metric in ("tokens", "steps", "time"):
            data = [costs.get(s, {}).get(metric) for s in required]
            if metric == "tokens" and not costs:
                data = [(arm.get("token_usage") or {}).get(cid, {}).get(s) for s in required]
            if all(type(v) is int and v >= 0 for v in data):
                point[metric] = sum(data) / len(required)
        rows.append(point)
    return rows


AXES = {"tokens": "平均 Token", "steps": "平均步骤", "time": "平均耗时（毫秒）", "quality": "样本均分"}
PAIRS = [("tokens", "quality"), ("steps", "quality"), ("time", "quality"),
         ("tokens", "steps"), ("tokens", "time"), ("steps", "time")]


def formula(row, policy):
    terms, weights = [], []
    for k in AXES:
        if policy.get(k):
            if k not in row.get("incremental", {}):
                return "缺少可比指标"
            weight = policy.get("weights", {}).get(k, 1)
            weights.append(str(weight))
            terms.append(f"{row['incremental'][k]:.4f} × {weight}")
    return "（" + " + ".join(terms).replace("+ -", "− ") + "）÷（" + " + ".join(weights) + "）" if terms else "未记录权重"


def summarize(result, candidates, title, event_id):
    facts = {"schema": 1, "experiment": result["experiment"], "eventId": event_id,
             "title": title or result["experiment"], "target": result.get("target"),
             "component": result.get("component"), "stop": result.get("stop_reason"),
             "optimization": result.get("optimization") or {},
             "formulaVersion": "weighted-gain-v1",
             "formula": {
                 "quality": "均分变化 =（新版均分 − 对照均分）× 100",
                 "cost": "成本降幅 =（对照总量 − 新版总量）÷ 对照总量 × 100%",
                 "gain": "综合收益 = 各目标收益 × 权重之和 ÷ 所选目标权重之和",
                 "missing": "缺少任一目标读数时标记无法复算，不填零",
             },
             "executor": result.get("executor_digest"),
             "adjustedRounds": result.get("adjusted_rounds") or [],
             "budget": result.get("verification_budget"),
             "adjustments": result.get("adjustments", []),
             "arms": []}
    optimization = result.get("optimization") or {}
    facts["configVersion"] = hashlib.sha256(
        json.dumps({"optimization": optimization, "target": result.get("target"),
                    "component": result.get("component")},
                   sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    for arm in result.get("arms") or []:
        rows = candidates(arm)
        raw = {r["id"]: r for r in arm.get("candidates") or []
               if isinstance(r, dict) and r.get("id")}
        ids = (arm.get("search_samples") or arm.get("dev_samples") or arm.get("samples")
               or (result.get("dataset") or {}).get("roles", {}).get(result.get("eval_role")))
        required = {str(k) for k in ids or []}
        scores = {}
        for row in rows:
            values = row.get("scores") or {}
            if required and set(values) == required and all(map(_score, values.values())):
                scores[row["candidate_id"]] = values
        def delta(after, before):
            if after in scores and before in scores:
                return round(sum(scores[after][k] - scores[before][k] for k in sorted(required))
                             / len(required), 9)
            return None
        best = arm.get("best_id")
        change = delta(best, "seed")
        losses, gains = [], []
        if change is not None:
            for key in sorted(required):
                if scores[best][key] < scores["seed"][key]:
                    losses.append(key)
                elif scores[best][key] > scores["seed"][key]:
                    gains.append(key)
        changes = []
        for row in rows:
            cid = row["candidate_id"]
            snapshot = raw.get(cid, {})
            parents = snapshot.get("parent_ids") or row.get("parent")
            if isinstance(parents, str):
                parents = [parents]
            if not isinstance(parents, list) or len(parents) != 1:
                continue
            parent = parents[0]
            old, new = raw.get(parent, {}).get("files"), snapshot.get("files")
            if not old or not new or not isinstance(old, dict) or not isinstance(new, dict):
                continue
            files = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
            if files:
                changes.append({"id": cid, "parent": parent, "files": files, "delta": delta(cid, parent)})
        chart = coordinates(arm, scores, required)
        round_rows = []
        for row in arm.get("optimization_rounds") or []:
            policy = row.get("policy") or optimization
            incremental = row.get("incremental") or {}
            missing = [key for key in AXES
                       if policy.get(key) and key not in incremental]
            enriched = dict(row)
            enriched["recompute"] = {
                "formula": formula(row, policy) if not missing else "缺少可比指标",
                "missingMetrics": missing,
                "rawInputs": row.get("inputs") or {},
            }
            round_rows.append(enriched)
        points = [[p["tokens"], p["quality"]] for p in chart if "tokens" in p]
        facts["arms"].append({"chart": chart, "scores": scores, "costs": arm.get("costs", {}), "sampleCount": len(required), "points": points, "verification": arm.get("verification"),"name": arm.get("arm"), "loop": arm.get("loop"),
                              "stop": arm.get("stop_reason"), "versions": len(rows),
                              "incomplete": [r["candidate_id"] for r in rows if r["candidate_id"] not in scores],
                              "rounds": round_rows,
                              "complete": len(scores), "best": best, "score": arm.get("best_score"),
                              "delta": change, "down": losses, "up": gains, "changes": changes,
                              "rejected": [r["candidate_id"] for r in rows
                                           if (r.get("decision") or {}).get("accepted") is False]})
    return facts


def frontier_svg(points, horizontal="tokens", vertical="quality"):
    low, high = min(x for x, y in points), max(x for x, y in points)
    quality = vertical == "quality"
    bottom, top = (0, 1) if quality else (min(y for x, y in points), max(y for x, y in points))
    def xy(x, y):
        px = 335 if high == low else 82 + 506*(x-low)/(high-low)
        py = 134 if top == bottom else 237-200*(y-bottom)/(top-bottom)
        return round(px, 2), round(py, 2)
    sign = 1 if quality else -1
    front = []
    for x, y in sorted(points, key=lambda pair: (pair[0], -sign*pair[1])):
        if not front or sign*y > sign*front[-1][1]:
            front.append((x, y))
    path = " ".join(f"{x},{y}" for x, y in (xy(*pair) for pair in front))
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 660 310">',
             '<rect width="660" height="310" fill="white"/>',
             '<g font-family="sans-serif" font-size="13" fill="#24364b">',
             f'<text x="18" y="18">{AXES[vertical]}</text><text x="276" y="295">{AXES[horizontal]}</text>']
    for v in sorted({bottom+(top-bottom)*i/4 for i in range(5)}):
        y = xy(low, v)[1]
        lines.append(f'<path d="M82 {y}h506" stroke="#d6dfe7"/><text x="8" y="{y+4}">{v:.4g}</text>')
    for v in sorted({low, high}):
        lines.append(f'<text text-anchor="middle" x="{xy(v, 0)[0]}" y="264">{v:.2f}</text>')
    lines.append(f'<polyline points="{path}" fill="none" stroke="#07846c" stroke-width="2"/>')
    for i, pair in enumerate(points, 1):
        x, y = xy(*pair)
        color = "#07846c" if tuple(pair) in front else "#57769b"
        lines.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{color}"><title>{i} · {pair}</title></circle>')
    return "".join(lines) + "</g></svg>"


def render(facts):
    def fmt(value):
        if value is None or value == "":
            return "未记录"
        return " ".join(str(value).split()).replace("<", "&lt;").replace(">", "&gt;")
    lines = ["# 实验结果 · " + fmt(facts["title"]), "",
             "以下为搜索记录。正式验证结果请核对关联提案。", "",
             "实验 " + fmt(facts["experiment"]) + " · 归档 " + fmt(facts["eventId"]),
             "停止原因 " + fmt(facts["stop"]), "更新时间 " + fmt(facts.get("generatedAt"))]
    lines += ["", "## 是否值得采用", "", "[逐题评分、成本和决策记录](report.generated.json)", ""]
    for i, arm in enumerate(facts["arms"], 1):
        rounds = arm.get("rounds") or []
        if not rounds and not facts.get("optimization"):
            lines += [f"第 {i} 组完成 {arm['complete']} 个版本的同组评估，平均得分变化 {fmt(arm['delta'])}。", ""]
            continue
        best = next((r for r in reversed(rounds) if r["accepted"]), None)
        check = arm.get("verification") or {}
        advice = {"passed": "可进入正式验证", "failed": "保留原版"}.get(check.get("status"), "尚未独立验证，暂不采用")
        sample_text = f"共 {arm['sampleCount']} 个探索样本" if "sampleCount" in arm else "探索样本数未记录"
        lines += [f"第 {i} 组{sample_text}，完成 {len(rounds)} 轮，"
                  f"采纳 {sum(r['accepted'] for r in rounds)} 轮。{advice}。{fmt(check.get('reason') or '') if check else ''}", ""]
        if best:
            lines += ["最终修改 · " + fmt(best["change"]), ""]
            chart = {p["id"]: p for p in arm.get("chart", [])}
            original, final = chart.get("seed", {}), chart.get(arm["best"], {})
            for key, label in AXES.items():
                if key in original and key in final:
                    lines.append(f"- {label}从 {original[key]:.4f} 变为 {final[key]:.4f}")
            saved = original.get("tokens", 0) - final.get("tokens", 0)
            total = (facts.get("usage") or {}).get("values", {}).get("tokens")
            if len(facts["arms"]) == 1 and total and saved > 0 and "tokens" in final:
                lines.append(f"- 按探索集平均节省量，约需 {math.ceil(total/saved)} 次诊断抵消实验 Token 消耗。")
        lines += ["", "停止原因 " + fmt(arm["stop"]), ""]
    if facts.get("budget"):
        b = facts["budget"]
        lines.append(f"独立验证需要 {b['required']} 次，预留 {b['reserved']} 次，已执行 {b['used']} 次。")
    environment = facts.get("environment") or {}
    knowledge = environment.get("knowledge") or {}
    lines += ["", "## 实验版本", "", "代码提交 " + fmt(environment.get("commit")),
              "代码改动摘要 " + fmt(environment.get("codeSummary")),
              "知识库内容摘要 " + fmt(knowledge.get("summary")),
              "知识文件数量 " + fmt(knowledge.get("fileCount")),
              "知识库本地修改 " + (str(len(knowledge.get("localChanges") or [])) if knowledge.get("statusKnown") else "未记录")]
    total = sum(a["versions"] for a in facts["arms"])
    complete = sum(a["complete"] for a in facts["arms"])
    lines += ["", "## 简要总结", "",
              f"共记录 {total} 个版本，其中 {complete} 个完成同组样本评估。版本数不代表优化轮数。",
              "独立验证结果需核对关联记录，搜索评分不代表验证通过。"]
    policy = facts.get("optimization") or {}
    if policy:
        weights = policy.get("weights", {})
        labels = [("tokens", "Token 降幅"), ("steps", "步骤降幅"),
                  ("quality", "均分变化（百分制）"), ("time", "耗时降幅")]
        goals = [f"{label}权重 {weights.get(key, 1)}" for key, label in labels if policy.get(key)]
        lines += ["", "## 怎么打分", "",
                  "成本降幅 =（对照总量 − 新版总量）÷ 对照总量 × 100%。评分变化 =（新版均分 − 对照均分）× 100。",
                  "综合收益 = 各项目标的收益乘以相应权重后求和 ÷ 所选目标权重之和。", "，".join(goals) + "。",
                  f"各项按权重求平均，单轮收益须为正且至少达到 {policy.get('minGain', 3)} 分。逐条样本评分不能下降。",
                  f"相比原始版本，Token 最多增加 {policy.get('tokenTolerance', 5)}%，步骤最多增加 {policy.get('stepTolerance', 5)}%。",
                  "用量依据执行器提供的记录，未独立核算供应商账单。实验 Token 合计覆盖探索和复测，不含评分器。"]
        if facts.get("executor"):
            lines.append("模型调用记录汇总 Token，诊断轨迹统计步骤，父进程计时。执行器摘要 " + fmt(facts["executor"]))
        else:
            lines.append("没有独立执行环境的记录。")
        for limit in facts.get("adjustedRounds", []):
            lines.append(f"运行中将轮数上限调整为 {limit}。")
        for item in facts.get("adjustments", []):
            if "policy" in item:
                status = "尚未生效" if item.get("pending") else "生效"
                lines += ["", f"第 {item['effectiveRound']} 轮配置（{status}） · " + fmt(item["policy"])]
    for index, a in enumerate(facts["arms"], 1):
        lines += ["", f"### 第 {index} 组实验", "",
                  "涉及修改 " + ("、".join(sorted({f for c in a["changes"] for f in c["files"]})) or "未记录文件变化"),
                  "相对原始版本的平均得分变化 " + fmt(a["delta"]),
                  (f"得分提高 {len(a['up'])} 个样本，下降 {len(a['down'])} 个样本。" if a["delta"] is not None else "缺少同组对照。"),
                  "未记录的原因不从得分反推。"]
        verification = a.get("verification") or {}
        lines += ["", "#### 独立样本对照", "",
                  fmt(verification.get("reason") or "尚未独立验证")]
        for i, result in enumerate(verification.get("results") or [], 1):
            values = result.get("cumulative", {})
            terms = [f"{label}降幅 {values[k]:+.2f}%" for k, label in
                     (("tokens", "Token"), ("steps", "步骤"), ("time", "耗时")) if k in values]
            lines.append(f"- 第 {i} 次 · " + fmt(result["reason"]) + " " + "，".join(terms))
            if result.get("regressions"):
                lines.append("  退化样本 " + "、".join(map(fmt, result["regressions"])))
            if "gain" in result:
                lines.append("  综合收益 " + formula({"incremental": values}, policy) + f" ≈ {result['gain']:.4f} 分")
        if a.get("points"):
            lines += ["", f"![平均 Token 与样本均分](frontier-{index}.svg)", "",
                      f"纳入 {len(a['points'])} 个有完整成本和评分的版本。绿色表示成本与均分的前沿，重合的点会叠加。"]
        if a.get("incomplete"):
            lines += ["", "未完成同组评分的版本 · " + "、".join(map(fmt, a["incomplete"]))]
        if a.get("chart"):
            lines += ["", "|版本|平均 Token|平均步骤|平均毫秒|均分|逐题前沿|",
                      "|---|---:|---:|---:|---:|---|"]
            for p in a["chart"]:
                lines.append("|" + fmt(p["id"]) + "|" + "|".join(
                    f"{p[k]:.4f}" if k in p else "缺测" for k in AXES) + "|" + ("是" if p["pareto"] else "—") + "|")
            lines += ["", f"{a['versions']-a['complete']} 个版本评分不完整。缺少任一坐标时该图排除此版本。"]
            for x, y in PAIRS[1:]:
                if any(x in p and y in p for p in a["chart"]):
                    lines += ["", f"![{AXES[x]}与{AXES[y]}](frontier-{index}-{x}-{y}.svg)"]
        rounds = a.get("rounds") or []
        if rounds:
            count = sum(1 for row in rounds if row["accepted"])
            lines += ["", f"共完成 {len(rounds)} 轮，采纳 {count} 轮。",
                      "停止原因 " + fmt(a["stop"]), "",
                      "成本降幅以正数表示节省，负数表示增加。综合收益按选中目标的权重计算。"]
            for row in rounds:
                lines += ["", f"#### 第 {row['number']} 轮 · " + ("采纳" if row["accepted"] else "未采纳"),
                          "", fmt(row["change"]), "", fmt(row["reason"])]
                if "gain" in row:
                    current = row.get("policy", policy)
                    lines.append(f"综合收益 {formula(row, current)} ≈ {row['gain']:.4f} 分，门槛 {current.get('minGain', 3)} 分。")
                recompute = row.get("recompute") or {}
                missing_metrics = recompute.get("missingMetrics")
                if missing_metrics is None and "gain" in row:
                    current = row.get("policy", policy)
                    missing_metrics = [key for key in AXES
                                       if current.get(key)
                                       and key not in (row.get("incremental") or {})]
                if missing_metrics:
                    lines.append("缺少复算所需指标：" + "、".join(missing_metrics) + "，不填零。")
                for field, label in (("attribution", "归因"), ("evidence", "证据"), ("hypothesis", "假设"), ("review", "复盘")):
                    if row.get(field):
                        lines += ["", label + " · " + fmt(row[field])]
                if row.get("regressions"):
                    lines.append("退化样本 " + "、".join(map(fmt, row["regressions"])))
                for key, label in (("incremental", "相比上一最佳版本"), ("cumulative", "相比原始版本")):
                    values = row.get(key, {})
                    terms = [f"{name} {values[k]:+.2f}{unit}" for k, name, unit in (
                        ("tokens", "Token 降幅", "%"), ("steps", "步骤降幅", "%"),
                        ("time", "耗时降幅", "%"), ("quality", "均分变化", " 分（百分制）")) if k in values]
                    if terms:
                        lines += ["", label + "，" + "，".join(terms)]
                    inputs = row.get("inputs", {}).get(key, {})
                    for metric, pair in inputs.items():
                        old, new = pair
                        if old is None or new is None:
                            lines.append("- " + metric + " 缺测")
                        elif metric == "quality":
                            lines.append(f"- 均分变化 = ({new:.6g} − {old:.6g}) × 100")
                        elif old:
                            lines.append(f"- {metric} 降幅 = ({old} − {new}) ÷ {old} × 100%")
                        else:
                            lines.append(f"- {metric} 从 0 变为 {new}，无法计算降幅")
        if rounds:
            rejected = [row for row in rounds if not row["accepted"]]
            lines += ["", "#### 复盘与建议", ""]
            if rejected:
                lines.append("未采纳的原因包括" + "、".join(dict.fromkeys(fmt(r["reason"]) for r in rejected)) + "。")
            if verification.get("status") == "passed":
                lines.append("配对复测达到目标。提交前仍须核对正式验证、目标提交与实际补丁。")
            elif verification.get("status") == "failed":
                lines.append("探索收益未在独立样本上复现。保留原始版本，检查退化和计量缺口。")
            else:
                lines.append("先补充独立样本和对照测量，再判断能否推广。")
        if a["changes"]:
            lines += ["", "每项变化对应整个版本，不能据此归因到某个文件。"]
    lines += ["", "## 核对依据", "", "- 评估边界 " + fmt(facts.get("boundaryId")),
              "- 策略摘要 " + fmt(facts.get("policyHash")),
              "- 配置版本 " + fmt(facts.get("configVersion")),
              "- 公式版本 " + fmt(facts.get("formulaVersion"))]
    for key, value in (facts.get("usage") or {}).get("values", {}).items():
        lines.append("- " + fmt(key) + " " + fmt(value))
    for key in (facts.get("usage") or {}).get("missing", []):
        lines.append("- " + fmt(key) + " 未记录")
    return "\n".join(lines) + "\n"
