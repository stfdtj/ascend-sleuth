"""GEPA paired decisions for explicitly configured workbench runs."""


GOALS = ("tokens", "steps", "quality", "time")


def validate(options):
    if not isinstance(options, dict):
        raise ValueError("优化设置必须为对象")
    if not options:
        return
    if "searchTokens" in options and (type(options["searchTokens"]) is not int or options["searchTokens"] <= 0):
        raise ValueError("探索 Token 上限必须为正整数")
    budget = options.get("verificationBudget", 1)
    if type(budget) is not int or budget <= 0:
        raise ValueError("验证次数上限必须是正整数")
    repeats = options.get("repetitions", 1)
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("验证重复次数须为 1 到 20")
    for key in GOALS:
        if type(options.get(key, False)) is not bool:
            raise ValueError("目标设置必须为布尔值")
    if not any(options.get(k) for k in GOALS):
        raise ValueError("请至少选择一个优化目标")
    for key in ("maxRounds", "noGainRounds"):
        value = options.get(key, 5 if key == "maxRounds" else 3)
        if type(value) is not int or not 1 <= value <= 1000:
            raise ValueError("轮数必须是 1 到 1000 的整数")
    for key in ("tokenTolerance", "stepTolerance", "minGain", "targetGain"):
        value = options.get(key, 0)
        if type(value) not in (int, float) or not 0 <= value <= 1000:
            raise ValueError("收益或成本设置超出范围")
    weights = options.get("weights", {})
    if not isinstance(weights, dict) or any(
            type(v) not in (int, float) or not 0 < v <= 1000 for v in weights.values()):
        raise ValueError("目标权重必须大于零且不超过 1000")


def reached_target(policy, rounds):
    target = policy.get("targetGain", 0)
    if not target:
        return False
    goals = [key for key in GOALS if policy.get(key)]
    weights = policy.get("weights", {})
    for row in reversed(rounds):
        if row["accepted"]:
            gains = row["cumulative"]
            return all(k in gains for k in goals) and sum(
                (gains[k] - target) * weights.get(k, 1) for k in goals) >= -1e-10
    return False


def decide(loop, candidate):
    policy = loop.optimization
    initial = loop.candidates[0]
    previous = loop.best() if hasattr(loop, "best") else loop._best()
    required = [key for key in GOALS if policy.get(key)]
    weights = policy.get("weights", {})
    record = dict(number=len(loop.rounds)+1, candidate=candidate.id, previous=previous.id,
                  accepted=False, cumulative={}, incremental={},
                  change=loop.notes.get(candidate.id, "修改思路未记录"))
    record["policy"] = dict(policy)
    record["inputs"] = {}
    if hasattr(loop, "pareto_ids"):
        record["pareto"] = loop.pareto_ids()
    record["regressions"] = [s for s in loop.samples
                             if candidate.scores[s] < max(initial.scores[s], previous.scores[s])]
    record["review"] = "修正假设后复测"
    if loop.rounds and not loop.rounds[-1]["accepted"]:
        record["review"] = "连续未改善，重新归因并更换方向"
    def reject(message):
        return dict(record, reason=message)

    def total(row, metric):
        data = loop.costs.get(row.id, {})
        values = [data.get(s, {}).get(metric) for s in loop.samples]
        if all(type(v) is int and v >= 0 for v in values):
            return sum(values)
        return None

    for base, output in ((initial, "cumulative"), (previous, "incremental")):
        delta = record[output]
        record["inputs"][output] = {
            "quality": [sum(row.scores.values())/len(loop.samples) for row in (base, candidate)]}
        delta["quality"] = 100 * sum(candidate.scores[s]-base.scores[s] for s in loop.samples)/len(loop.samples)
        for metric in ("steps", "tokens", "time"):
            old, new = total(base, metric), total(candidate, metric)
            record["inputs"][output][metric] = [old, new]
            if old is not None and new is not None and old:
                delta[metric] = 100*(old-new)/old

    if record["regressions"]:
        return reject("存在逐样本评分退化")
    for key, limit in (("steps", "stepTolerance"), ("tokens", "tokenTolerance")):
        if key not in record["cumulative"]:
            return reject("缺少可比的" + ("诊断步骤" if key == "steps" else "Token") + "数据")
        if record["cumulative"][key] < -policy.get(limit, 5):
            return reject(("诊断步骤" if key == "steps" else "Token") + "超过原始版本的允许增幅")
    if not all(k in record["incremental"] for k in required):
        return reject("缺少目标的可比数据")
    gain = sum(record["incremental"][k]*weights.get(k, 1) for k in required)/sum(weights.get(k, 1) for k in required)
    record["gain"] = round(gain, 8)
    if gain <= 0 or gain + 1e-10 < policy.get("minGain", 3):
        return reject("综合收益未达到要求")
    return dict(record, accepted=True, review="沿用本轮修改，复查剩余开销", reason="满足成本与逐样本约束，综合收益达标")

def paired_decision(policy, samples, baseline, candidate):
    """Score a fresh pair independently of the search population."""
    from types import SimpleNamespace
    def side(key, values):
        return SimpleNamespace(id=key, scores={s: values[s]["score"] for s in samples})
    seed = side("seed", baseline)
    view = SimpleNamespace(optimization=policy, samples=samples, candidates=[seed],
                           costs={"seed": baseline, "final": candidate},
                           best=lambda: seed, rounds=[], notes={})
    result = decide(view, side("final", candidate))
    return {k: result[k] for k in ("accepted", "reason", "gain", "cumulative", "regressions", "inputs") if k in result}


def measured(result):
    usage = result.get("usage") or {}
    return {"tokens": usage.get("tokens", result.get("tokens")),
            "steps": result.get("steps"), "time": usage.get("elapsed_ms"),
            "score": result.get("score")}
