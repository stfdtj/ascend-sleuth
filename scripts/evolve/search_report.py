"""Derived local experiment summaries. No prompts, answers or candidate bodies."""
import math


def _score(x):
    return type(x) in (int, float) and math.isfinite(x)


def summarize(result, candidates, title, event_id):
    facts = {"schema": 1, "experiment": result["experiment"], "eventId": event_id,
             "title": title or result["experiment"], "target": result.get("target"),
             "component": result.get("component"), "stop": result.get("stop_reason"),
             "optimization": result.get("optimization") or {},
             "executor": result.get("executor_digest"),
             "adjustedRounds": result.get("adjusted_rounds") or [],
             "arms": []}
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
        points = []
        usage = arm.get("token_usage") or {}
        for cid, values in scores.items():
            costs = usage.get(cid) or {}
            if set(costs) == required and all(type(v) is int and v >= 0 for v in costs.values()):
                points.append([sum(costs.values())/len(required), sum(values.values())/len(required)])
        facts["arms"].append({"points": points, "verification": arm.get("verification"),"name": arm.get("arm"), "loop": arm.get("loop"),
                              "stop": arm.get("stop_reason"), "versions": len(rows),
                              "rounds": arm.get("optimization_rounds") or [],
                              "complete": len(scores), "best": best, "score": arm.get("best_score"),
                              "delta": change, "down": losses, "up": gains, "changes": changes,
                              "rejected": [r["candidate_id"] for r in rows
                                           if (r.get("decision") or {}).get("accepted") is False]})
    return facts


def frontier_svg(points):
    """Paired cost and quality only. No sample names or candidate text."""
    low, high = min(x for x, y in points), max(x for x, y in points)
    def xy(x, y):
        px = 330 if high == low else 65 + 530*(x-low)/(high-low)
        return round(px, 2), round(241-210*y, 2)
    front = []
    for x, y in sorted(points, key=lambda pair: (pair[0], -pair[1])):
        if not front or y > front[-1][1]:
            front.append((x, y))
    path = " ".join(f"{x},{y}" for x, y in (xy(*pair) for pair in front))
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 660 310">',
             '<rect width="660" height="310" fill="white"/>',
             '<g font-family="sans-serif" font-size="13" fill="#24364b">',
             '<text x="18" y="18">样本均分</text><text x="300" y="295">平均 Token</text>']
    for v in (0, .25, .5, .75, 1):
        y = xy(low, v)[1]
        lines.append(f'<path d="M65 {y}h530" stroke="#d6dfe7"/><text x="23" y="{y+4}">{v}</text>')
    for v in sorted({low, high}):
        lines.append(f'<text text-anchor="middle" x="{xy(v, 0)[0]}" y="264">{v:.1f}</text>')
    lines.append(f'<polyline points="{path}" fill="none" stroke="#07846c" stroke-width="2"/>')
    for pair in points:
        x, y = xy(*pair)
        color = "#07846c" if tuple(pair) in front else "#57769b"
        lines.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{color}"/>')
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
                  "Token 和步骤由执行器上报，未独立核算。"]
        if facts.get("executor"):
            lines.append("独立执行，耗时由外部计时。执行器摘要 " + fmt(facts["executor"]))
        else:
            lines.append("没有独立执行环境的记录。")
        for limit in facts.get("adjustedRounds", []):
            lines.append(f"运行中将轮数上限调整为 {limit}。")
    for index, a in enumerate(facts["arms"], 1):
        lines += ["", f"### 第 {index} 组实验", "",
                  "涉及修改 " + ("、".join(sorted({f for c in a["changes"] for f in c["files"]})) or "未记录文件变化"),
                  "相对原始版本的平均得分变化 " + fmt(a["delta"]),
                  (f"得分提高 {len(a['up'])} 个样本，下降 {len(a['down'])} 个样本。" if a["delta"] is not None else "缺少同组对照。"),
                  "修改原因与逐轮决策请阅读 report.md；未记录的原因不从得分反推。"]
        verification = a.get("verification") or {}
        lines += ["", "#### 独立样本对照", "",
                  fmt(verification.get("reason") or "尚未独立验证")]
        for i, result in enumerate(verification.get("results") or [], 1):
            values = result.get("cumulative", {})
            terms = [f"{label}降幅 {values[k]:+.2f}%" for k, label in
                     (("tokens", "Token"), ("steps", "步骤"), ("time", "耗时")) if k in values]
            lines.append(f"- 第 {i} 次 · " + fmt(result["reason"]) + " " + "，".join(terms))
        if a.get("points"):
            lines += ["", f"![平均 Token 与样本均分](frontier-{index}.svg)", "",
                      f"纳入 {len(a['points'])} 个有完整成本和评分的版本。绿色表示成本与均分的前沿，重合的点会叠加。"]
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
                    lines.append(f"综合收益 {row['gain']:.2f} 分")
                for key, label in (("incremental", "相比上一最佳版本"), ("cumulative", "相比原始版本")):
                    values = row.get(key, {})
                    terms = [f"{name} {values[k]:+.2f}{unit}" for k, name, unit in (
                        ("tokens", "Token 降幅", "%"), ("steps", "步骤降幅", "%"),
                        ("time", "耗时降幅", "%"), ("quality", "均分变化", " 分（百分制）")) if k in values]
                    if terms:
                        lines += ["", label + "，" + "，".join(terms)]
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
              "- 策略摘要 " + fmt(facts.get("policyHash"))]
    for key, value in (facts.get("usage") or {}).get("values", {}).items():
        lines.append("- " + fmt(key) + " " + fmt(value))
    for key in (facts.get("usage") or {}).get("missing", []):
        lines.append("- " + fmt(key) + " 未记录")
    return "\n".join(lines) + "\n"
