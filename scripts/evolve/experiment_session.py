# -*- coding: utf-8 -*-
"""组合实验状态机：按 spec 跑多组对照或顺序链，产出每组结果与主组读数。

它不调用模型：与搜索循环一样产出动作，驱动按 ``action.actor`` 分派。多组按顺序
执行（v1 不做交错），每组有独立目标执行预算；每组跑完后在共同的 dev/eval
样本上再评一遍，得到可横向比较的读数。最终合入仍由配对门判定，本模块不把
组间均分差当成统计结论。
"""

from __future__ import annotations

from pathlib import Path
import hashlib
import json
import time

import yaml
from typing import Any, Dict, List, Optional

from .experiment_spec import ExperimentSpec
from .contracts import now_iso
from .errors import EvolveError
from .loops import Budget, LoopError, content_digest, get_loop, restore_loop
from .loops.baseline import BaselineLoop
from .loops.measurements import Measurements, read_usage
from .memory_policy import require_memory_receipt
from .recipes import RecipeError, get_recipe
from .store import sha256_text

EXPERIMENT_STATE_SCHEMA = "rsi-experiment-v1"
BINDING_SCHEMA = "candidate-binding-v1"


def candidate_binding(candidate_id: str, text: str = "",
                      files: Optional[Dict[str, Any]] = None,
                      side: str = "") -> Dict[str, Any]:
    """候选标识 + 内容摘要；多文件按路径和正文一起计算。"""
    normalized = {str(path): str(value) for path, value in (files or {}).items()}
    binding = {
        "schema": BINDING_SCHEMA,
        "id": str(candidate_id or "seed"),
        "digest": content_digest(normalized, str(text or "")),
        "files": sorted(normalized),
    }
    if side:
        binding["side"] = str(side)
    return binding


def action_binding(action: Dict[str, Any], side: str = "") -> Dict[str, Any]:
    files = action.get("files") if isinstance(action.get("files"), dict) else {}
    return candidate_binding(str(action.get("candidate_id") or "seed"),
                             str(action.get("skill") or ""), files, side)


def binding_matches(left: Any, right: Any) -> bool:
    return (isinstance(left, dict) and isinstance(right, dict)
            and left.get("schema") == BINDING_SCHEMA
            and right.get("schema") == BINDING_SCHEMA
            and left.get("id") == right.get("id")
            and left.get("digest") == right.get("digest")
            and left.get("side") == right.get("side"))


class ExperimentError(LoopError, EvolveError):
    """实验状态或动作不合法。"""


class ExperimentSession:
    def __init__(self, spec: ExperimentSpec, decisions_path: Optional[str] = None):
        self.spec = spec.validate()
        self.decisions_path = decisions_path
        self.arm_index = 0
        self.phase = "arm"  # arm | eval | done
        self.loop: Any = None
        self.pair = {}
        self.eval_loop: Any = None
        self.eval_arm: str = ""
        self.arm_results: List[Dict[str, Any]] = []
        self.pending: Optional[Dict[str, Any]] = None
        self.stop_reason: Optional[str] = None
        # 记录来源：搜索实验写进 Store 时用得到；旧状态文件没有这三项。
        self.dataset: Dict[str, Any] = {}
        self.config_snapshot: Dict[str, Any] = {}
        self.record_source: Dict[str, Any] = {}
        # 本次运行对应的实验配置包；手写 spec 没有实验配置包，保持为空。
        self.prep: Dict[str, Any] = {}
        # 评估边界引用；旧状态文件没有这一项，保持为空并由调用方跳过边界校验。
        self.evaluation_boundary: Dict[str, Any] = {}
        self._arm_seed_text = ""
        self._arm_seed_files: Dict[str, str] = {}
        self.measurements = Measurements()
        self.automation: Dict[str, Any] = {}
        self.paused = False
        self.approved_action: Optional[str] = None
        self.approvals: List[Dict[str, str]] = []
        # 顺序链的初始版本来源：记录上一臂的最优候选，供监控展示继承关系。
        self.arm_seed_sources: Dict[str, Dict[str, Any]] = {}
        # 候选标识与内容摘要的绑定；旧状态文件没有这一项，由恢复路径标记待重验。
        self.bindings: Dict[str, Dict[str, Any]] = {}
        self.eval_binding: Dict[str, Any] = {}

    # -- 状态推进 -------------------------------------------------------
    def reserve_verification(self):
        # Separate verification pool, never exposed to the search loop's Budget.
        policy = self.prep["optimization"]
        ids = self.spec.samples[self.spec.eval_role]
        groups = [arm for arm in self.spec.arms if arm.loop in ("gepa", "reapo", "skillopt")]
        required = 2 * len(ids) * policy.get("repetitions", 1) * len(groups)
        limit = policy.get("verificationBudget", required)
        separate = all(not set(ids).intersection(s for rows in self.spec.data_for(arm).values()
                                                  for s in rows) for arm in groups)
        self.automation["verification"] = {
            "required": required, "limit": limit, "separate": separate,
            "reserved": required if separate and required <= limit else 0,
            "used": self.automation.get("verification", {}).get("used", 0)}

    def activate_adjustment(self):
        changes = self.automation.get("adjustments", [])
        if changes and changes[-1].get("pending"):
            item = changes[-1]
            item["pending"] = False
            self.prep["optimization"] = item["policy"]
            if self.loop:
                self.loop.optimization = dict(item["policy"])
            self.reserve_verification()

    def next_action(self) -> Dict[str, Any]:
        if self.phase == "done" or self.stop_reason in ("user_stop", "time_limit", "target_score"):
            return {"kind": "stop", "reason": self.stop_reason or "complete"}
        limits = self.automation.get("limits") or {}
        seconds = limits.get("max_seconds")
        if seconds and time.time() - self.automation.get("started_epoch", self.measurements.started) >= seconds:
            self.stop("time_limit")
        score = limits.get("target_score")
        if (score is not None and self.loop is not None
                and (not self.spec.primary_arm or self.spec.arms[self.arm_index].name == self.spec.primary_arm)):
            # The algorithm decides which fully evaluated snapshot is best.
            best = self.loop.result().get("best_score")
            if best is not None and best >= score:
                self.stop("target_score")
        if self.stop_reason in ("user_stop", "time_limit", "target_score"):
            return {"kind": "stop", "reason": self.stop_reason}
        if self.pending is not None:
            return self.pending
        if self.phase == "done":
            return {"kind": "stop", "reason": self.stop_reason or "complete"}
        if self.phase == "arm" and self.loop is None:
            self._start_arm()
        if self.phase == "arm":
            token_limit = (self.prep.get("optimization") or {}).get("searchTokens")
            if token_limit and self.measurements.coverage.get("tokens", 0) != (
                    self.measurements.evaluation_rollouts + self.measurements.optimizer_calls):
                action = {"kind": "stop", "reason": "missing_token_usage"}
            elif token_limit and self.measurements.totals.get("tokens", 0) >= token_limit:
                action = {"kind": "stop", "reason": "tokens_budget"}
            else:
                action = self.loop.next_action()
            if self.loop.id == "skillopt" and self.prep.get("optimization") and action.get("phase") == "train":
                limit = self.prep["optimization"].get("noGainRounds", 3)
                if self.loop.batches_done >= limit and not any(
                        item.meta.get("dev_decision", {}).get("accepted") for item in self.loop.history[-limit:]):
                    action = {"kind": "stop", "reason": "no_gain"}
            if self.loop.id == "loo" and self.prep.get("optimization") and action["kind"] == "evaluate":
                rule = next(u.label for u in self.loop.units if u.id == action["unit_id"])
                text = self._arm_seed_text
                if not rule or text.count(rule) != 1:
                    raise ExperimentError("待审计规则缺失或无法唯一定位")
                action["skill"] = text if action["variant"] == "full" else text.replace(rule, "", 1)
                action["candidate_id"] = action["variant"]
            if self.loop.id == "skillopt" and action["kind"] in ("reflect", "merge") and self.prep.get("optimization"):
                action["optimization"] = dict(self.prep["optimization"])
                action["required_review"] = ["attribution", "evidence", "hypothesis"]
            elif action["kind"] in ("reflect", "optimize") and self.prep.get("optimization"):
                action["optimization"] = dict(self.loop.optimization)
                action["previous_decisions"] = self.loop.rounds[-2:]
                action["observations"] = self.loop.costs.get(action.get("candidate_id"), {})
                action["required_review"] = ["attribution", "evidence", "hypothesis"]
                action["change_direction"] = len(self.loop.rounds) >= 2 and not any(x["accepted"] for x in self.loop.rounds[-2:])
                updates = [x for x in self.automation.get("adjustments", []) if not x.get("pending")]
                action["user_update"] = updates[-1]["instruction"] if updates else ""
                if self.loop.id == "reapo":
                    self.loop.pending = dict(action)
            if action.get("kind") == "stop":
                self._finish_loop(str(action.get("reason") or "complete"))
            else:
                self.pending = {
                    "arm": self.spec.arms[self.arm_index].name,
                    "loop": self.spec.arms[self.arm_index].loop,
                    "action": action,
                }
                if action["kind"] == "evaluate":
                    self.pending["candidate"] = action_binding(action)
                if action["kind"] == "evaluate" and self.prep.get("memory_policy") == "disabled":
                    self.pending["memory_policy"] = "disabled"
                return self.pending
        if self.phase == "eval":
            action = self.eval_loop.next_action()
            side = str(self.pair.get("side") or "candidate") if self.pair else "candidate"
            if self.pair and action["kind"] != "stop":
                budget = self.automation.get("verification")
                if budget and budget["used"] >= budget["reserved"]:
                    raise ExperimentError("独立验证预算已用尽，禁止继续派发")
                action["verification"] = self.pair["side"]
                action["repeat"] = len(self.pair["results"]) + 1
            if action.get("kind") == "stop":
                self._finish_eval()
            else:
                expected = (self.pair.get("bindings", {}).get(side)
                            if self.pair else self.eval_binding)
                if not isinstance(expected, dict) or not expected.get("digest"):
                    raise ExperimentError(
                        "旧记录缺少候选摘要绑定，不能继续评估；请重新验证")
                actual = action_binding(action, str(expected.get("side") or ""))
                if not binding_matches(actual, expected):
                    raise ExperimentError(
                        "评估候选文件摘要与已选候选不一致，拒绝派发"
                        f"（期望 {expected.get('side') or '-'}:{expected.get('id')}:{str(expected.get('digest'))[:12]}"
                        f"，实际 {actual.get('side') or '-'}:{actual.get('id')}:{str(actual.get('digest'))[:12]}）")
                self.pending = {
                    "arm": self.eval_arm, "loop": "baseline", "eval": True,
                    "action": action,
                    "candidate": dict(expected),
                }
                if action["kind"] == "evaluate" and self.prep.get("memory_policy") == "disabled":
                    self.pending["memory_policy"] = "disabled"
                return self.pending
        return self.next_action()

    def check_memory(self, pending, result):
        if (self.prep.get("memory_policy") == "disabled"
                and pending["action"]["kind"] == "evaluate"):
            try:
                require_memory_receipt(result)
            except ValueError as exc:
                raise ExperimentError(str(exc) + "，请在无记忆环境重新诊断") from exc

    def apply(self, pending: Dict[str, Any], result: Dict[str, Any]) -> None:
        if self.stop_reason in ("user_stop", "time_limit", "target_score"):
            raise ExperimentError("experiment was stopped by user")
        if self.paused:
            raise ExperimentError("experiment is paused")
        if self.awaiting_approval():
            raise ExperimentError("pending action requires approval")
        if self.pending is None:
            raise ExperimentError("no pending action")
        if pending != self.pending:
            raise ExperimentError("pending action mismatch; call next first")
        if not isinstance(result, dict):
            raise ExperimentError("result must be an object")
        action = pending["action"]
        self.check_memory(pending, result)
        if action["kind"] == "evaluate":
            expected = pending.get("candidate")
            receipt = result.get("candidate")
            if pending.get("eval"):
                if not isinstance(expected, dict) or expected.get("schema") != BINDING_SCHEMA:
                    raise ExperimentError("缺少已选候选的摘要绑定，拒绝写入评估得分")
                if not isinstance(receipt, dict) or not receipt.get("digest"):
                    raise ExperimentError("评估回执缺少候选摘要与标识，拒绝写入得分")
            if isinstance(expected, dict) and isinstance(receipt, dict):
                if not binding_matches(receipt, expected):
                    raise ExperimentError("受评文件摘要或候选标识与已选候选不一致，拒绝写入得分")
        if self.prep.get("bundle") and self.prep.get("optimization"):
            if action["kind"] == "evaluate" and not (self.automation.get("executor_digest") and result.get("calls")):
                raise ExperimentError("自主优化缺少隔离诊断调用记录")
            if action["kind"] == "reflect" or (action["kind"] == "optimize" and result.get("tool") == "revise"):
                review = {}
                for key in ("attribution", "evidence", "hypothesis"):
                    value = result.get(key)
                    if not isinstance(value, str) or not value.strip():
                        raise ExperimentError("本轮缺少归因、证据或可验证假设 " + key)
                    review[key] = value.strip()[:500]
                if self.loop.id == "skillopt":
                    self.automation.setdefault("batch_reviews", []).append(
                        dict(review, batch=action.get("batch"), epoch=action.get("epoch")))
                else:
                    self.automation["review"] = review
        usage = read_usage(result)
        if pending.get("eval"):
            if self.pair and "tokens" not in usage and type(result.get("tokens")) is int and result["tokens"] >= 0:
                usage = dict(usage, tokens=result["tokens"])
            self.eval_loop.apply(action, result)
            if self.pair:
                ledger = self.automation.get("verification")
                if ledger:
                    ledger["used"] += 1
                from .loops.optimization import measured
                self.pair[self.pair["side"]][action["sample_id"]] = measured(result)
        else:
            before = len(getattr(self.loop, "rounds", []) or []) if self.prep.get("optimization") else 0
            self.loop.apply(action, result)
            if self.prep.get("optimization") and len(getattr(self.loop, "rounds", [])) > before:
                self.loop.rounds[-1].update(self.automation.pop("review", {}))
                self.activate_adjustment()
        self.measurements.record(action, usage)
        self.pending = None
        self.approved_action = None

    def stop(self, reason="user_stop") -> None:
        """Keep partial loop and candidates for inspection; disallow late results."""
        self.stop_reason = reason
        self.pending = None
        self.approved_action = None
        self.paused = False
        self.measurements.finish()

    def action_key(self) -> Optional[str]:
        if self.pending is None:
            return None
        content = json.dumps(self.pending, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def awaiting_approval(self) -> bool:
        if self.pending is None or not self.automation:
            return False
        kind = str(self.pending.get("action", {}).get("kind") or "")
        return (kind in self.automation.get("approvals", [])
                and self.approved_action != self.action_key())

    def approve(self, action_key: str) -> None:
        if self.paused:
            raise ExperimentError("experiment is paused")
        if not self.awaiting_approval() or action_key != self.action_key():
            raise ExperimentError("approval does not match pending action")
        self.approved_action = action_key
        self.approvals.append({"action_key": action_key,
                               "kind": str(self.pending["action"].get("kind") or ""),
                               "approved_at": now_iso()})

    # -- 组的起止 -------------------------------------------------------
    def _start_arm(self) -> None:
        arm = self.spec.arms[self.arm_index]
        seed_text = self.spec.seed_text
        seed_files = dict(self.spec.seed_files)
        if self.spec.composition == "sequential" and self.arm_index > 0:
            previous = self.arm_results[-1]
            seed_text = str(previous.get("best_skill") or "")
            previous_files = previous.get("best_files")
            seed_files = dict(previous_files) if isinstance(previous_files, dict) else {}
            if not seed_text and not seed_files:
                raise ExperimentError(
                    f"sequential arm {arm.name!r} has no previous snapshot to seed"
                )
            self.arm_seed_sources[arm.name] = {
                "sourceArm": str(previous.get("arm") or ""),
                "sourceCandidateId": str(previous.get("best_id") or ""),
                "sourceRunId": str(previous.get("run_id") or ""),
                "textDigest": content_digest(seed_files, seed_text),
            }
        spec = get_loop(arm.loop)
        cfg: Dict[str, Any] = dict(arm.params)
        cfg.update({
            "seed_text": seed_text,
            "seed_files": seed_files or None,
            "data": self.spec.data_for(arm),
            "target": self.spec.target,
            "component": self.spec.component,
            "seed": self.spec.seed,
            "run_id": f"{self.spec.id}/{arm.name}",
        })
        if self.decisions_path:
            cfg["decision_log"] = self.decisions_path
        cfg["target_runs"] = int(arm.budget.get("target_runs") or 12)
        cfg["worker_calls"] = arm.budget.get("worker_calls")
        cfg["tokens"] = arm.budget.get("tokens")
        self._arm_seed_text = seed_text
        self._arm_seed_files = seed_files
        if arm.loop == "skillopt" and self.prep.get("optimization"):
            cap = self.prep["optimization"].get("maxRounds", 5)
            cfg["max_steps"] = min(cfg.get("max_steps") or cap, cap)
        self.loop = spec.factory(cfg)
        if self.loop.id in ("gepa", "reapo"):
            self.loop.optimization = dict(self.prep.get("optimization") or {})

        self.measurements = Measurements()
        self.phase = "arm"

    def _finish_loop(self, stop_reason: str = "") -> None:
        self.measurements.finish()
        result = self.loop.result()
        if self.prep.get("optimization"):
            result["measurements"] = self.measurements.result()
        else:
            result.setdefault("measurements", self.measurements.result())
        result["arm"] = self.spec.arms[self.arm_index].name
        result["loop"] = self.spec.arms[self.arm_index].loop
        result["run_id"] = f"{self.spec.id}/{self.spec.arms[self.arm_index].name}"
        arm_name = self.spec.arms[self.arm_index].name
        initial_binding = candidate_binding(
            "seed", self._arm_seed_text, self._arm_seed_files)
        best_files = result.get("best_files") if isinstance(result.get("best_files"), dict) else {}
        best_binding = candidate_binding(
            str(result.get("best_id") or "seed"),
            str(result.get("best_skill") or ""), best_files)
        self.bindings[f"arm.{arm_name}.initial"] = initial_binding
        self.bindings[f"arm.{arm_name}.best"] = best_binding
        result["initial_binding"] = initial_binding
        result["candidate_binding"] = best_binding
        if self._arm_seed_text:
            # 旧状态文件没有保存本臂的起始文本；拿不到就不写摘要，不拿空串冒充。
            result["seed_digest"] = sha256_text(self._arm_seed_text)
        elif self._arm_seed_files:
            result["seed_files_digest"] = content_digest(self._arm_seed_files)
        result["stop_reason"] = stop_reason or str(result.get("stop_reason") or "")
        if result["loop"] == "skillopt" and self.prep.get("optimization"):
            result["search_samples"] = result["dev_samples"]
            result["batch_reviews"] = self.automation.pop("batch_reviews", [])
        self.arm_results.append(result)
        if self.prep.get("optimization") and result.get("loop") in ("gepa", "reapo", "skillopt"):
            if "verification" not in self.automation:
                self.reserve_verification()
            ids = self.spec.samples[self.spec.eval_role]
            if not result.get("best_id") or result["best_id"] == "seed":
                result["verification"] = {"status": "unverified", "reason": "没有已采纳的修改"}
            elif not ids or not result.get("search_samples") or set(ids).intersection(
                    result["search_samples"] + list(result.get("train_samples") or [])):
                result["verification"] = {"status": "unverified", "reason": "缺少与探索集分开的验证样本"}
            elif not self.automation["verification"]["reserved"]:
                result["verification"] = {"status": "unverified", "reason": "独立验证预算不足，未启动对照"}
            else:
                self.pair = {
                    "side": "baseline", "baseline": {}, "candidate": {}, "results": [],
                    "bindings": {
                        "baseline": dict(initial_binding, side="baseline"),
                        "candidate": dict(best_binding, side="candidate"),
                    },
                }
                self._start_eval(result)
                return
            self._advance_arm()
        elif self._wants_eval(result):
            self._start_eval(result)
        else:
            self._advance_arm()

    def _wants_eval(self, result: Dict[str, Any]) -> bool:
        if self.spec.eval_role not in self.spec.samples:
            return False
        return bool(result.get("best_skill") or result.get("best_files")) \
            and bool(self.spec.samples[self.spec.eval_role])

    def _start_eval(self, result: Dict[str, Any]) -> None:
        self.eval_arm = result["arm"]
        samples = list(self.spec.samples[self.spec.eval_role])
        arm_name = str(result.get("arm") or "")
        stored_best = self.bindings.get(f"arm.{arm_name}.best")
        stored_initial = self.bindings.get(f"arm.{arm_name}.initial")
        actual_best = candidate_binding(
            str(result.get("best_id") or "seed"),
            str(result.get("best_skill") or ""),
            result.get("best_files") if isinstance(result.get("best_files"), dict) else {},
        )
        if stored_best is not None and not binding_matches(stored_best, actual_best):
            raise ExperimentError("最佳候选文件摘要已变化，不能派发评估；请重新选择候选")
        best_binding = stored_best or actual_best
        initial_binding = stored_initial or candidate_binding(
            "seed", self._arm_seed_text, self._arm_seed_files)
        if self.pair:
            pair_bindings = self.pair.setdefault("bindings", {})
            if self.pair.get("side") == "baseline":
                pair_bindings.setdefault("baseline", dict(initial_binding, side="baseline"))
                pair_bindings.setdefault("candidate", dict(best_binding, side="candidate"))
                if not binding_matches(pair_bindings["baseline"],
                                       dict(initial_binding, side="baseline")):
                    raise ExperimentError("原版对照摘要与已固定原版不一致，拒绝派发评估")
                seed_text, seed_files = self._arm_seed_text, self._arm_seed_files
                binding = pair_bindings["baseline"]
            else:
                pair_bindings.setdefault("candidate", dict(best_binding, side="candidate"))
                if not binding_matches(pair_bindings["candidate"],
                                       dict(best_binding, side="candidate")):
                    raise ExperimentError("候选文件摘要与已选候选不一致，拒绝派发评估")
                seed_text = str(result.get("best_skill") or "")
                seed_files = dict(result["best_files"]) if isinstance(result.get("best_files"), dict) else {}
                binding = pair_bindings["candidate"]
        else:
            self.eval_binding = best_binding
            seed_text = str(result.get("best_skill") or "")
            seed_files = dict(result["best_files"]) if isinstance(result.get("best_files"), dict) else {}
            binding = best_binding
        self.eval_loop = BaselineLoop(
            seed_skill=seed_text, samples=samples,
            seed_files=seed_files or None,
            target=self.spec.target, component=self.spec.component,
            budget=Budget(target_runs=len(samples)),
        )
        self.eval_loop.snapshot.id = str(binding.get("id") or "seed")
        if self.phase != "eval":
            self.measurements = Measurements()
        self.phase = "eval"

    def _finish_eval(self) -> None:
        averaged = None
        evaluated_snapshot = self.eval_loop.snapshot
        expected_binding = (self.pair.get("bindings", {}).get("candidate")
                            if self.pair else self.eval_binding)
        expected_side = (str(expected_binding.get("side") or "")
                         if isinstance(expected_binding, dict) else "")
        evaluated_binding = candidate_binding(
            str(evaluated_snapshot.id), str(evaluated_snapshot.text),
            dict(evaluated_snapshot.files) if evaluated_snapshot.files else {},
            expected_side)
        if self.pair:
            from .loops.optimization import paired_decision
            result = self.arm_results[-1]
            pair = self.pair
            if pair["side"] == "baseline":
                pair["side"] = "candidate"
                self._start_eval(result)
                return
            policy = self.prep["optimization"]
            ids = self.spec.samples[self.spec.eval_role]
            comparison = paired_decision(policy, ids, pair["baseline"], pair["candidate"])
            for side in ("baseline", "candidate"):
                comparison[side] = {sid: pair[side][sid]["score"] for sid in ids}
            comparison["measurements"] = {k: pair[k] for k in ("baseline", "candidate")}
            pair["results"].append(comparison)
            if len(pair["results"]) < policy.get("repetitions", 1):
                pair.update(side="baseline", baseline={}, candidate={})
                self._start_eval(result)
                return
            if all("candidate" in row for row in pair["results"]):
                averaged = {sid: sum(row["candidate"][sid] for row in pair["results"]) /
                            len(pair["results"]) for sid in ids}
            failed = next((r for r in pair["results"] if not r["accepted"]), None)
            bindings = pair.get("bindings") if isinstance(pair.get("bindings"), dict) else {}
            bound = all(isinstance(bindings.get(side), dict)
                        and bindings[side].get("schema") == BINDING_SCHEMA
                        and bindings[side].get("digest")
                        for side in ("baseline", "candidate"))
            if bound and expected_binding is not None and not binding_matches(
                    expected_binding, evaluated_binding):
                raise ExperimentError("实际受评文件摘要与已选候选不一致，拒绝写入评估得分")
            result["verification"] = {
                "status": ("failed" if failed else "passed") if bound else "pending_revalidation",
                "reason": failed["reason"] if failed else "所有配对复测均达标",
                "results": pair["results"], "samples": len(ids),
                "binding": ({"status": "verified", "schema": BINDING_SCHEMA,
                             "baseline": dict(bindings.get("baseline") or {}),
                             "candidate": dict(bindings.get("candidate") or {})}
                            if bound else {"status": "pending_revalidation",
                                           "reason": "旧记录缺少候选摘要对应关系，需要重验"})}
            if not bound:
                result["verification"]["reason"] = "旧记录缺少候选摘要对应关系，需要重验"
            self.pair = {}
        evaluated = self.eval_loop.result()
        scores = averaged or dict(evaluated.get("scores") or {})
        mean = (round(sum(scores.values()) / len(scores), 9) if scores else None)
        if self.arm_results:
            self.arm_results[-1]["eval_role"] = self.spec.eval_role
            bound = isinstance(expected_binding, dict) and expected_binding.get("digest")
            if bound and not binding_matches(expected_binding, evaluated_binding):
                raise ExperimentError("实际受评文件摘要与已选候选不一致，拒绝写入 eval_scores")
            self.arm_results[-1]["eval_binding"] = dict(evaluated_binding)
            self.arm_results[-1]["binding_status"] = "verified" if bound else "pending_revalidation"
            if not bound:
                self.arm_results[-1]["binding_reason"] = "旧记录缺少候选摘要对应关系，需要重验"
            self.arm_results[-1]["eval_scores"] = scores
            self.arm_results[-1]["eval_score"] = mean
            self.arm_results[-1]["eval_calls"] = self.measurements.evaluation_rollouts or evaluated.get("calls")
            self.measurements.finish()
            self.arm_results[-1]["eval_measurements"] = self.measurements.result()
        self.eval_loop = None
        self.eval_arm = ""
        self.eval_binding = {}
        self._advance_arm()

    def _advance_arm(self) -> None:
        self.loop = None
        self.arm_index += 1
        if self.arm_index >= len(self.spec.arms):
            self.phase = "done"
            self.stop_reason = "complete"
        else:
            self.phase = "arm"

    # -- 结果 -----------------------------------------------------------
    def result(self) -> Dict[str, Any]:
        stopped = self.stop_reason in ("user_stop", "time_limit", "target_score")
        arms = list(self.arm_results)
        if stopped and self.phase == "eval" and self.pair:
            arms[-1] = dict(arms[-1], verification={"status": "unverified",
                "reason": "独立验证中断", "results": self.pair["results"]})
        if stopped and self.phase == "arm" and self.loop is not None:
            arm = self.spec.arms[self.arm_index]
            arms.append(dict(self.loop.result(), arm=arm.name, loop=arm.loop,
                             run_id=f"{self.spec.id}/{arm.name}", stop_reason=self.stop_reason))
        for item in arms:
            if item.get("eval_scores") is not None and item.get("binding_status") != "verified":
                item["binding_status"] = "pending_revalidation"
                item.setdefault(
                    "binding_reason",
                    "旧记录缺少候选摘要与受评版本绑定，需要重新验证")
            verification = item.get("verification")
            if (isinstance(verification, dict)
                    and item.get("eval_scores") is not None
                    and not isinstance(verification.get("binding"), dict)):
                verification["binding"] = {
                    "status": "pending_revalidation",
                    "reason": "旧记录缺少候选摘要对应关系，需要重验",
                }
                if verification.get("status") in ("passed", "failed"):
                    verification["status"] = "pending_revalidation"
        primary = self.spec.primary_arm or None
        primary_result = None
        if primary:
            for item in self.arm_results:
                if item.get("arm") == primary:
                    primary_result = item
                    break
        return {
            "experiment": self.spec.id,
            "run_id": f"{self.spec.id}/search",
            "target": self.spec.target,
            "component": self.spec.component,
            "composition": self.spec.composition,
            "eval_role": self.spec.eval_role,
            "primary_arm": primary,
            "optimization": self.prep.get("optimization") or {},
            "plan": dict(self.prep.get("plan") or {}),
            "executor_digest": self.automation.get("executor_digest"),
            "verification_budget": self.automation.get("verification"),
            "adjustments": self.automation.get("adjustments", []),
            "adjusted_rounds": [a["maxRounds"] for a in self.automation.get("adjustments", [])],
            "primary_eval_score": (primary_result or {}).get("eval_score"),
            "arms": arms,
            "done": self.phase == "done" or stopped,
            "stop_reason": self.stop_reason,
            "remaining": [arm.name for arm in self.spec.arms[self.arm_index:]],
            "dataset": dict(self.dataset),
            "record_source": dict(self.record_source),
        }

    # -- 持久化 ---------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "state_schema": EXPERIMENT_STATE_SCHEMA,
            "spec": self.spec.to_dict(),
            "arm_index": self.arm_index,
            "phase": self.phase,
            "loop": ({"id": self.spec.arms[self.arm_index].loop,
                      "state": self.loop.to_dict()}
                     if self.loop is not None and self.arm_index < len(self.spec.arms)
                     else None),
            "pair": self.pair,
            "eval_loop": (self.eval_loop.to_dict() if self.eval_loop is not None else None),
            "eval_arm": self.eval_arm,
            "arm_results": list(self.arm_results),
            "pending": self.pending,
            "stop_reason": self.stop_reason,
            "measurements": self.measurements.to_dict(),
            "decisions_path": self.decisions_path,
            "dataset": dict(self.dataset),
            "config_snapshot": dict(self.config_snapshot),
            "record_source": dict(self.record_source),
            "prep": dict(self.prep),
            "evaluation_boundary": dict(self.evaluation_boundary),
            "arm_seed_text": self._arm_seed_text,
            "arm_seed_files": dict(self._arm_seed_files),
            "automation": dict(self.automation),
            "paused": self.paused,
            "approved_action": self.approved_action,
            "approvals": list(self.approvals),
            "arm_seed_sources": {key: dict(value)
                                 for key, value in self.arm_seed_sources.items()},
            "bindings": {key: dict(value) for key, value in self.bindings.items()},
            "eval_binding": dict(self.eval_binding),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExperimentSession":
        if data.get("state_schema") not in (None, EXPERIMENT_STATE_SCHEMA):
            raise ExperimentError("experiment state schema mismatch")
        if not isinstance(data.get("spec"), dict):
            raise ExperimentError("experiment state requires spec")
        session = cls(ExperimentSpec.from_dict(data["spec"]).validate(),
                      decisions_path=data.get("decisions_path"))
        session.arm_index = int(data.get("arm_index") or 0)
        session.phase = str(data.get("phase") or "arm")
        if session.phase not in ("arm", "eval", "done"):
            raise ExperimentError(f"unknown experiment phase {session.phase!r}")
        if not 0 <= session.arm_index <= len(session.spec.arms):
            raise ExperimentError("experiment arm_index is out of range")
        raw_loop = data.get("loop")
        if raw_loop:
            if not isinstance(raw_loop, dict) or not raw_loop.get("state"):
                raise ExperimentError("experiment loop state must be an object")
            session.loop = restore_loop(str(raw_loop.get("id") or ""), raw_loop["state"])
        session.pair = data.get("pair") or {}
        raw_eval = data.get("eval_loop")
        session.eval_loop = BaselineLoop.from_dict(raw_eval) if raw_eval else None
        session.eval_arm = str(data.get("eval_arm") or "")
        session.arm_results = list(data.get("arm_results") or [])
        session.pending = data.get("pending")
        session.stop_reason = data.get("stop_reason")
        automation = data.get("automation") or {}
        if not isinstance(automation, dict):
            raise ExperimentError("experiment automation must be an object")
        session.automation = dict(automation)
        session.paused = data.get("paused", False)
        if not isinstance(session.paused, bool):
            raise ExperimentError("experiment paused must be a boolean")
        session.approved_action = data.get("approved_action")
        approvals = data.get("approvals") or []
        if not isinstance(approvals, list) or any(not isinstance(row, dict) for row in approvals):
            raise ExperimentError("experiment approvals must be a list of objects")
        session.approvals = list(approvals)
        sources = data.get("arm_seed_sources") or {}
        if not isinstance(sources, dict) or any(
                not isinstance(value, dict) for value in sources.values()):
            raise ExperimentError("experiment arm_seed_sources must be an object of objects")
        session.arm_seed_sources = {str(key): dict(value)
                                    for key, value in sources.items()}
        for name in ("dataset", "config_snapshot", "record_source", "prep"):
            value = data.get(name)
            if value is not None and not isinstance(value, dict):
                raise ExperimentError(f"experiment state {name} must be an object")
            setattr(session, name, dict(value or {}))
        boundary = data.get("evaluation_boundary") or {}
        if not isinstance(boundary, dict):
            raise ExperimentError("experiment state evaluation_boundary must be an object")
        session.evaluation_boundary = dict(boundary)
        bindings = data.get("bindings") or {}
        if not isinstance(bindings, dict) or any(
                not isinstance(value, dict) for value in bindings.values()):
            raise ExperimentError("experiment bindings must be an object of objects")
        session.bindings = {str(key): dict(value) for key, value in bindings.items()}
        eval_binding = data.get("eval_binding") or {}
        if not isinstance(eval_binding, dict):
            raise ExperimentError("experiment eval_binding must be an object")
        session.eval_binding = dict(eval_binding)
        session._arm_seed_text = str(data.get("arm_seed_text") or "")
        seed_files = data.get("arm_seed_files") or {}
        if not isinstance(seed_files, dict) or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in seed_files.items()):
            raise ExperimentError("experiment arm_seed_files must be a path->text object")
        session._arm_seed_files = {str(key): str(value) for key, value in seed_files.items()}
        if data.get("measurements"):
            session.measurements = Measurements.from_dict(data["measurements"])
        elif session.phase in ("arm", "eval"):
            active = session.eval_loop if session.phase == "eval" else session.loop
            if active is not None:
                session.measurements = Measurements(
                    evaluation_rollouts=active.budget.spent("target_runs"),
                    optimizer_calls=active.budget.spent("worker_calls"),
                    partial_history=True,
                )
        return session


def init_session(spec_path: str, seed_file: Optional[str] = None,
                 decisions_path: Optional[str] = None,
                 policy: Optional[Dict[str, Any]] = None,
                 root: Optional[str] = None) -> ExperimentSession:
    try:
        raw = yaml.safe_load(Path(spec_path).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ExperimentError(f"spec YAML is invalid: {exc}") from exc
    if not isinstance(raw, dict):
        raise ExperimentError("experiment spec must be an object")
    spec = ExperimentSpec.from_dict(raw)
    if policy is not None:
        experiment = policy.get("experiment") or {}
        default_recipe = str(experiment.get("recipe") or "")
        default_loop = str(experiment.get("loop") or "")
        configured = experiment.get("loops") or {}
        for arm in spec.arms:
            recipe_name = arm.recipe or ("" if arm.loop else default_recipe)
            if recipe_name:
                recipe = get_recipe(recipe_name, root=root)
                if arm.loop and arm.loop != recipe.loop:
                    raise ExperimentError(
                        f"arm {arm.name!r}: recipe {recipe_name!r} uses loop "
                        f"{recipe.loop!r}, not {arm.loop!r}"
                    )
                arm.loop = recipe.loop
                roles = dict(recipe.roles)
                roles.update(arm.roles)
                arm.roles = roles
                params = dict(recipe.params)
                params.update(arm.params)
                arm.params = params
                budget = dict(recipe.budget)
                budget.update(arm.budget)
                arm.budget = budget
                continue
            if not arm.loop:
                arm.loop = default_loop
            defaults = configured.get(arm.loop) or {}
            params = dict(defaults.get("params") or {})
            params.update(arm.params)
            arm.params = params
            budget = dict(defaults.get("budget") or {})
            budget.update(arm.budget)
            arm.budget = budget
    seed_path = seed_file or raw.get("seed_file")
    if seed_path:
        spec.seed_text = Path(str(seed_path)).read_text(encoding="utf-8")
    return ExperimentSession(spec.validate(), decisions_path=decisions_path)
