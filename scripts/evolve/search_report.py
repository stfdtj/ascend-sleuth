"""Derived local experiment summaries. No prompts, answers or candidate bodies."""
import math


def _score(x):
    return type(x) in (int, float) and math.isfinite(x)


def summarize(result, candidates, title, event_id):
    facts = {"schema": 1, "experiment": result["experiment"], "eventId": event_id,
             "title": title or result["experiment"], "target": result.get("target"),
             "component": result.get("component"), "stop": result.get("stop_reason"),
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
        facts["arms"].append({"name": arm.get("arm"), "loop": arm.get("loop"),
                              "stop": arm.get("stop_reason"), "versions": len(rows),
                              "complete": len(scores), "best": best, "score": arm.get("best_score"),
                              "delta": change, "down": losses, "up": gains, "changes": changes,
                              "rejected": [r["candidate_id"] for r in rows
                                           if (r.get("decision") or {}).get("accepted") is False]})
    return facts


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
    for index, a in enumerate(facts["arms"], 1):
        lines += ["", f"### 第 {index} 组实验", "",
                  "涉及修改 " + ("、".join(sorted({f for c in a["changes"] for f in c["files"]})) or "未记录文件变化"),
                  "相对原始版本的平均得分变化 " + fmt(a["delta"]),
                  f"得分提高 {len(a['up'])} 个样本，下降 {len(a['down'])} 个样本。",
                  "修改原因与逐轮决策请阅读 report.md；未记录的原因不从得分反推。"]
    lines += ["", "## 搜索记录明细", ""]
    for a in facts["arms"]:
        lines += ["", "## " + fmt(a["name"]) + " · " + fmt(a["loop"]), "",
                  f"- 记录版本 {a['versions']} 个，确认完整评估 {a['complete']} 个。",
                  "- 搜索最优 " + fmt(a["best"]) + "，算法评分 " + fmt(a["score"]),
                  "- 算法停止原因 " + fmt(a["stop"]),
                  "- 相对初始版的同组样本均分变化 " + fmt(a["delta"])]
        if a["delta"] is not None:
            lines += ["- 得分上升的样本 " + (fmt("、".join(a["up"])) if a["up"] else "无"),
                      "- 得分下降的样本 " + (fmt("、".join(a["down"])) if a["down"] else "无")]
        if a["rejected"]:
            lines.append("- 明确拒绝的候选 " + fmt("、".join(a["rejected"])))
        if a["changes"]:
            lines += ["", "### 文件与版本变化", "", "每项变化对应整个版本，不能据此归因到某个文件。", ""]
            for item in a["changes"]:
                lines.append("- " + fmt(item["parent"]) + " → " + fmt(item["id"]) +
                             "，均分变化 " + fmt(item["delta"]) + "，涉及 " + fmt("、".join(item["files"])))
    lines += ["", "## 核对依据", "", "- 评估边界 " + fmt(facts.get("boundaryId")),
              "- 策略摘要 " + fmt(facts.get("policyHash"))]
    for key, value in (facts.get("usage") or {}).get("values", {}).items():
        lines.append("- " + fmt(key) + " " + fmt(value))
    for key in (facts.get("usage") or {}).get("missing", []):
        lines.append("- " + fmt(key) + " 未记录")
    return "\n".join(lines) + "\n"
