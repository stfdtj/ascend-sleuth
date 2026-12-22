# -*- coding: utf-8 -*-
"""``experiment arms`` 命令组：组合实验的驱动入口。

多组对照或顺序链都在一个状态文件里：``next`` 返回 ``{arm, loop, action}``，``apply``
按动作回写，``result`` 读每组结果与主组读数。最终合入仍走配对门，不在本组下
结论。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
import sys
from functools import wraps
from pathlib import Path
from exec_log_path import log_lock

import yaml
from typing import Any, Dict, List, Optional

from ..contracts import now_iso
from .. import eval_boundary
from ..experiment_session import ExperimentError, ExperimentSession, init_session
from ..experiment_spec import ExperimentSpecError
from ..loops import LoopError, action_actor, content_digest, get_loop
from ..loops.decisions import DecisionLog
from ..policy import policy_hash
from ..recipes import RecipeError
from ..records import RecordError
from ..samples import SampleStore, StoreError, sample_digest
from ..store import RSIStoreError, open_store, sha256_text
from .common import (PolicyError, action_result, add_action_result_args,
                     evolve_base, git_revision, guard_isolated_samples,
                     policy_for, write_json_atomic, write_state_json)

EXIT_STATE = 1
EXIT_INPUT = 2
RUN_REGISTRATION_SCHEMA = "rsi-run-registration-v1"


def _state_locked(command):
    @wraps(command)
    def guarded(args):
        with log_lock(Path(str(args.state) + ".lock")) as locked:
            if not locked:
                print("error: state lock unavailable", file=sys.stderr)
                return EXIT_STATE
            return command(args)
    return guarded


def _freeze_inputs(session: ExperimentSession) -> str:
    fixed = {"spec": session.spec.to_dict(), "policy": session.config_snapshot,
             "dataset": session.dataset, "limits": session.automation.get("limits")}
    return sha256_text(json.dumps(fixed, sort_keys=True, ensure_ascii=False))


def _check_inputs(session: ExperimentSession, *, initializing: bool = False) -> None:
    # Detect drift in locally prepared runs. This is not an independent evaluator.
    if session.prep.get("bundle"):
        session.prep["memory_policy"] = "disabled"
    snapshot = session.prep.get("inputs")
    if not initializing and not snapshot:
        _verify_boundary(session)
        return  # Existing runs predate this check.
    if initializing and not session.prep:
        return
    if not session.prep.get("bundle"):
        raise ExperimentError("E_INPUT_DRIFT：运行记录缺少执行包路径")
    bundle = Path(session.prep["bundle"]).resolve()
    manifest_path = bundle / "manifest.json"
    if not initializing and (not isinstance(snapshot, dict) or snapshot.get("bundle") != str(bundle)):
        raise ExperimentError("E_INPUT_DRIFT：实验配置包路径已变化，请恢复原状态")
    try:
        text = manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(text)
        if not isinstance(manifest, dict):
            raise ExperimentError("E_INPUT_DRIFT：执行包清单损坏")
        if initializing and manifest.get("schema") != "rsi-prep-v1":
            if bundle.parent.name == "prep" and bundle.parent.parent.name == "workspace":
                raise ExperimentError("E_INPUT_DRIFT：无法识别工作台执行包清单")
            return
        from ..loops.optimization import validate
        options = manifest.get("optimization", {})
        plan = manifest.get("plan")
        if isinstance(plan, dict):
            session.prep["plan"] = plan
            algorithm = str(plan.get("algorithm") or "")
            if algorithm:
                actual = {arm.loop for arm in session.spec.arms
                          if get_loop(arm.loop).kind in ("search", "audit")}
                if algorithm not in actual:
                    raise ExperimentError("实际执行算法与已保存方案不一致")
            expected_split = plan.get("sampleSplit")
            if isinstance(expected_split, dict):
                actual_split = {str(key): list(value)
                                for key, value in session.spec.samples.items()}
                if expected_split != actual_split:
                    raise ExperimentError("实际样本划分与已保存方案不一致")
        validate(options)
        if options and manifest.get("environment"):
            from ..environment import capture
            frozen = manifest["environment"]
            now = capture(Path(manifest["root"]))
            if (now["knowledge"]["summary"] != frozen["knowledge"]["summary"]
                    or now["commit"] != frozen["commit"] or now["codeSummary"] != frozen["codeSummary"]):
                raise ExperimentError("E_INPUT_DRIFT：代码或知识库已变化，请恢复实验基线")
        adjustments = session.automation.get("adjustments", [])
        if options and adjustments:
            active = next((x for x in reversed(adjustments) if not x.get("pending")), None)
            if active:
                options = active.get("policy") or dict(options, maxRounds=active["maxRounds"])
                validate(options)
        session.prep["optimization"] = options
        if initializing and options:
            session.reserve_verification()
        if session.loop and session.loop.id in ("gepa", "reapo") and session.loop.optimization != options:
            raise ExperimentError("E_INPUT_DRIFT：优化规则已变化")
        if not initializing and (snapshot.get("manifest") != sha256_text(text)
                                or snapshot.get("state") != _freeze_inputs(session)):
            raise ExperimentError("E_INPUT_DRIFT：配置、样本分组或预算发生变化，请恢复原文件或新建实验")
        for file, key in (("experiment.yaml", "specSha256"), ("policy.yaml", "policySha256")):
            expected_file = manifest.get(key)
            if expected_file is None:
                # 旧执行包清单没有这两个字段；不能因此把旧状态判成漂移。
                continue
            if sha256_text((bundle / file).read_text(encoding="utf-8")) != expected_file:
                raise ExperimentError(f"E_INPUT_DRIFT：{file} 与执行包摘要不符，请重新生成实验")
        if initializing:
            seed_expected = manifest.get("seedSha256")
            if (seed_expected is not None
                    and content_digest(session.spec.seed_files, session.spec.seed_text)
                    != seed_expected):
                raise ExperimentError("E_INPUT_DRIFT：初始版本与执行包摘要不一致")
            if manifest.get("policySha256") is not None:
                policy_path = session.config_snapshot.get("policy_file")
                if (not policy_path
                        or Path(policy_path).resolve() != (bundle / "policy.yaml").resolve()):
                    raise ExperimentError("E_INPUT_DRIFT：请使用执行包中的 policy.yaml 启动")
        expected = manifest.get("samples")
        if expected is not None:
            actual = session.dataset if initializing else _dataset(
                session.spec, SampleStore(root=Path(manifest["root"])))
            if (actual.get("missing") or actual.get("sample_digests") != expected
                    or actual.get("sample_eligibility") != session.dataset.get("sample_eligibility")
                    or ("sampleEligibility" in manifest and
                        actual.get("sample_eligibility") != manifest["sampleEligibility"])):
                raise ExperimentError("E_INPUT_DRIFT：样本缺失、用途、状态或内容已变化，请恢复原样本或新建实验")
        if initializing:
            session.prep["inputs"] = {"manifest": sha256_text(text), "state": _freeze_inputs(session),
                                      "bundle": str(bundle)}
        if not initializing:
            _verify_boundary(session)
    except ExperimentError:
        raise
    except (OSError, KeyError, TypeError, ValueError, StoreError) as exc:
        raise ExperimentError(f"E_INPUT_DRIFT：无法核对冻结输入，请检查执行包和样本库。{exc}") from exc


def _verify_boundary(session: ExperimentSession) -> None:
    ref = session.evaluation_boundary
    if not isinstance(ref, dict) or not ref:
        return
    report = eval_boundary.check(ref)
    if not report.get("ok"):
        detail = "；".join(
            f"{item.get('code')}: {item.get('detail')}"
            for item in report.get("problems") or [])
        eval_boundary.invalidate(ref, code="E_EVAL_INTEGRITY",
                                 message="评估边界校验失败：" + detail)
        raise ExperimentError("E_EVAL_INTEGRITY：评估边界校验失败：" + detail)
    data = eval_boundary.state(ref)
    if data.get("status") not in ("active", None):
        detail = "；".join(
            f"{item.get('code')}: {item.get('message', '')}"
            for item in data.get("problems") or [])
        raise ExperimentError(
            f"E_EVAL_INTEGRITY：评估边界状态为 {data.get('status')}：{detail or '结果不可信'}")


def _freeze_boundary(root: Path, base: Path, session: ExperimentSession) -> Dict[str, Any]:
    store = SampleStore(base=base)
    roles: Dict[str, List[str]] = {}
    for role, ids in session.spec.samples.items():
        for sample_id in ids:
            roles.setdefault(str(sample_id), []).append(str(role))
    rows: List[Dict[str, Any]] = []
    for sample_id in sorted(roles):
        row: Dict[str, Any] = {"id": sample_id, "role": ",".join(roles[sample_id])}
        try:
            sample = store.require(sample_id)
        except StoreError:
            rows.append(row)
            continue
        path = None
        for candidate in (store.path_for(sample_id), store.core_path_for(sample_id)):
            if candidate.is_file():
                path = candidate
                break
        if path is not None:
            row["livePath"] = str(path.resolve())
        row["content"] = sample.to_dict()
        rows.append(row)
    policy = session.config_snapshot.get("policy")
    definition = {
        "experimentId": session.spec.id,
        "target": session.spec.target,
        "component": session.spec.component,
        "scopeRegions": list(session.spec.scope_regions),
        "baseRev": session.spec.base_rev,
        "seedDigest": content_digest(session.spec.seed_files, session.spec.seed_text),
        "sampleRoles": {role: list(ids) for role, ids in session.spec.samples.items()},
        "policyHash": (policy_hash(policy) if isinstance(policy, dict)
                       else session.config_snapshot.get("policy_hash")),
        "policy": policy if isinstance(policy, dict) else None,
        "budget": {arm.name: dict(arm.budget) for arm in session.spec.arms},
        "limits": dict(session.automation.get("limits") or {}),
        "scoring": {"id": "rsi_search", "version": "v1",
                    "mainMetric": "resolution", "aggregate": "mean_score"},
        "sealedPurposes": list(eval_boundary.SEALED_SEARCH_PURPOSES),
    }
    return eval_boundary.create(
        root, base, kind="search", experiment_id=session.spec.id,
        subjects=[{"kind": "experiment", "id": session.spec.id}],
        definition=definition, samples=rows,
        sealed_purposes=eval_boundary.SEALED_SEARCH_PURPOSES)


def _integrity_code(exc: BaseException) -> str:
    text = str(exc)
    for code in ("E_INPUT_DRIFT", "E_EVAL_INTEGRITY", "E_SEALED_FEEDBACK"):
        if code in text:
            return code
    return ""


def _mark_integrity_failure(state_path: Path, exc: BaseException,
                            evidence: Optional[Dict[str, Any]] = None) -> None:
    """把输入/边界异常落成暂停状态，并在有边界时保留隔离证据。"""
    code = _integrity_code(exc)
    if not code:
        return
    try:
        raw = json.loads(Path(state_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(raw, dict):
        return
    boundary = raw.get("evaluation_boundary")
    if isinstance(boundary, dict) and boundary.get("id"):
        try:
            if code == "E_SEALED_FEEDBACK":
                if eval_boundary.state(boundary).get("status") != "quarantined":
                    eval_boundary.quarantine(boundary, code=code, message=str(exc),
                                             evidence=evidence)
            elif code == "E_EVAL_INTEGRITY":
                # _verify_boundary 已经写入带具体问题的不可信状态，这里只补暂停。
                if eval_boundary.state(boundary).get("status") == "active":
                    eval_boundary.invalidate(boundary, code=code, message=str(exc),
                                             evidence=evidence)
            else:
                eval_boundary.invalidate(boundary, code=code, message=str(exc),
                                         evidence=evidence)
        except (OSError, ValueError):
            pass
    raw["paused"] = True
    automation = raw.get("automation") if isinstance(raw.get("automation"), dict) else {}
    automation["integrity_error"] = {"code": code, "message": str(exc), "at": now_iso()}
    raw["automation"] = automation
    try:
        write_state_json(Path(state_path), raw)
    except OSError:
        pass


def _guard_sealed(session: ExperimentSession, pending: Dict[str, Any]) -> None:
    ref = session.evaluation_boundary
    if not isinstance(ref, dict) or not ref:
        return
    action = pending.get("action") if isinstance(pending.get("action"), dict) else {}
    if action.get("kind") != "evaluate":
        return
    sample_id = str(action.get("sample_id") or action.get("sampleId") or "")
    if not sample_id:
        return
    if sample_id in set(eval_boundary.sealed_ids(ref)):
        eval_boundary.quarantine(ref, code="E_SEALED_FEEDBACK",
                                 message=f"封存样本 {sample_id} 不能进入搜索评估",
                                 evidence={"action": pending})
        raise ExperimentError(
            f"E_SEALED_FEEDBACK：封存样本 {sample_id} 不能进入搜索评估")


def _load(path: Path, *, check_inputs: bool = True) -> ExperimentSession:
    data = json.loads(path.read_text(encoding="utf-8"))
    session = ExperimentSession.from_dict(data)
    if check_inputs:
        _check_inputs(session)
    return session


def _save(path: Path, session: ExperimentSession) -> None:
    write_state_json(path, session.to_dict())


def _candidate_ids(session: ExperimentSession) -> List[str]:
    if session.loop is None:
        return []
    result = session.loop.result()
    rows = result.get("candidates") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        return []
    return [str(item.get("id") or "") for item in rows
            if isinstance(item, dict) and item.get("id")]


def _append_event(session: ExperimentSession, kind: str, **extra: Any) -> None:
    """Append one execution observation to the run's decisions JSONL.

    The event is written by the executor (arms CLI), not by the monitor.
    A failed append must not invalidate the already-persisted action result.
    """
    path = session.decisions_path
    if not path:
        return
    arm = ""
    loop_id = ""
    if 0 <= session.arm_index < len(session.spec.arms):
        arm = session.spec.arms[session.arm_index].name
        loop_id = session.spec.arms[session.arm_index].loop
    record: Dict[str, Any] = {
        "run": f"{session.spec.id}/{arm}" if arm else session.spec.id,
        "loop": loop_id or "experiment",
        "kind": kind,
        "step": 0,
        "candidate": "",
        "parent": "",
        "score": None,
        "baseline": None,
        "accepted": None,
        "reason": "",
        "at": now_iso(),
        "arm": arm,
        "experiment_id": session.spec.id,
    }
    for key, value in extra.items():
        if value is not None:
            record[key] = value
    try:
        DecisionLog(path).append(record)
    except (OSError, ValueError, LoopError) as exc:
        print(f"warning: 运行观测记录没有写入（{path}）：{exc}", file=sys.stderr)


def _action_fields(action: Dict[str, Any]) -> Dict[str, Any]:
    fields: Dict[str, Any] = {"action_kind": str(action.get("kind") or "")}
    for key in ("phase", "variant", "unit_id", "action_id", "verification", "repeat"):
        if action.get(key) is not None:
            fields[key] = str(action[key])
    candidate = action.get("candidate_id") or action.get("candidateId")
    if candidate is not None:
        fields["candidate"] = str(candidate)
    sample = action.get("sample_id") or action.get("sampleId")
    if sample is not None:
        fields["sample_id"] = str(sample)
    return fields


def _append_issued_event(session: ExperimentSession, pending: Dict[str, Any]) -> None:
    action = pending.get("action") if isinstance(pending.get("action"), dict) else {}
    if not action:
        return
    fields = _action_fields(action)
    if pending.get("arm"):
        fields["arm"] = str(pending["arm"])
    if pending.get("loop"):
        fields["loop"] = str(pending.get("loop"))
    if pending.get("eval") is True:
        fields["eval"] = True
    _append_event(session, "action_issued", **fields)


def _append_applied_event(session: ExperimentSession, pending: Dict[str, Any],
                          result: Dict[str, Any], before_ids: List[str]) -> None:
    action = pending.get("action") if isinstance(pending.get("action"), dict) else {}
    kind = str(action.get("kind") or "")
    fields = _action_fields(action)
    if pending.get("arm"):
        fields["arm"] = str(pending["arm"])
    if pending.get("loop"):
        fields["loop"] = str(pending.get("loop"))
    if pending.get("eval") is True:
        fields["eval"] = True
    parent = str(action.get("candidate_id") or action.get("candidateId") or "")
    after_ids = _candidate_ids(session)
    created = [item for item in after_ids if item not in before_ids]
    if created:
        fields["candidate"] = created[-1]
        if parent:
            fields["parent"] = parent
    elif kind in ("reflect", "merge", "optimize") and parent:
        fields["parent"] = parent
    if kind == "evaluate":
        if "score" in result:
            fields["score"] = result.get("score")
        details = result.get("score_details")
        if isinstance(details, dict):
            # Only numeric, evaluator-supplied dimensions. Do not copy raw
            # prompts, expected output, trace bodies or model reasoning.
            from math import isfinite
            def numeric(v):
                return type(v) in (int, float) and -1e12 <= v <= 1e12 and isfinite(v)

            dimensions = []
            parts = details.get("dimensions")
            for part in (parts[:64] if isinstance(parts, list) else []):
                if not isinstance(part, dict) or not isinstance(part.get("name"), str):
                    continue
                if not numeric(part.get("score")):
                    continue
                dimensions.append({"name": part["name"][:80], **{
                    k: part[k] for k in ("score", "weight", "contribution") if numeric(part.get(k))}})
            fields["score_details"] = {
                **{k: details[k][:100] for k in ("scorer", "version", "trace_id")
                   if isinstance(details.get(k), str)},
                "dimensions": dimensions,
            }
        if result.get("feedback") is not None:
            fields["feedback"] = str(result.get("feedback") or "")
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    tokens = result.get("tokens", usage.get("tokens"))
    if type(result.get("steps")) is int:
        fields["steps"] = result["steps"]
    if tokens is not None:
        fields["tokens"] = tokens
    if isinstance(usage, dict) and usage:
        fields["usage"] = dict(usage)
    action_id = action.get("action_id")
    if action_id is not None:
        fields["action_id"] = action_id
    if kind == "evaluate" and action.get("candidate_id") and action.get("sample_id"):
        fields["evaluation_id"] = (
            f"{pending.get('arm') or ''}:{action.get('candidate_id')}:{action.get('sample_id')}")
        if action.get("verification"):
            fields["evaluation_id"] += f":{action['verification']}:{action['repeat']}"
    _append_event(session, kind, **fields)


def _touch_run(session: ExperimentSession, **extra: Any) -> None:
    """Write a light heartbeat to run.json so the monitor can judge freshness."""
    bundle = str((session.prep or {}).get("bundle") or "")
    if not bundle:
        return
    path = Path(bundle) / "run.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"warning: 运行心跳没有写入（{path}）：{exc}", file=sys.stderr)
        return
    if not isinstance(raw, dict):
        print(f"warning: 运行心跳没有写入（{path}）：内容不是 JSON 对象",
              file=sys.stderr)
        return
    stamp = now_iso()
    raw["updated_at"] = stamp
    raw["last_heartbeat_at"] = stamp
    for key, value in extra.items():
        raw[key] = value
    try:
        write_json_atomic(path, raw)
    except OSError as exc:
        print(f"warning: 运行心跳没有写入（{path}）：{exc}", file=sys.stderr)


@_state_locked
def cmd_arms_heartbeat(args: argparse.Namespace) -> int:
    """刷新运行心跳；不改变 pending、预算或任何实验状态。"""
    state = Path(args.state)
    try:
        session = _load(state)
        _touch_run(session)
        print(json.dumps({"experiment": session.spec.id, "heartbeat": True,
                          "pending": session.pending},
                         ensure_ascii=False, indent=2))
    except (ExperimentError, LoopError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_STATE
    return 0


def _sample_digest(sample: Any) -> str:
    """兼容旧调用点；内容摘要的唯一定义在 ``evolve.samples.sample_digest``。"""
    return sample_digest(sample)


def _dataset(spec: Any, store: SampleStore) -> Dict[str, Any]:
    """按 spec 的角色记录样本 id 与内容摘要；本地找不到的样本记为 missing。"""
    roles = {role: list(ids) for role, ids in spec.samples.items()}
    digests: Dict[str, Optional[str]] = {}
    eligibility = {}
    missing: List[str] = []
    for ids in roles.values():
        for sample_id in ids:
            try:
                sample = store.require(sample_id)
            except StoreError:
                digests[sample_id] = None
                missing.append(sample_id)
                continue
            digests[sample_id] = _sample_digest(sample)
            eligibility[sample_id] = [sample.purpose, sample.status]
    return {"roles": roles, "sample_digests": digests, "missing": sorted(missing),
            "sample_eligibility": eligibility}


def _config_snapshot(policy: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    """把 init 时解析出的有效策略与选择来源一起记下，供事后核对。"""
    snapshot: Dict[str, Any] = {"policy_hash": policy_hash(policy), "policy": policy}
    for key, name in (("profile", "profile"), ("pipeline", "pipeline"),
                      ("policy_file", "policy")):
        value = getattr(args, name, None)
        if value:
            snapshot[key] = str(value)
    return snapshot


def _record_source(args: argparse.Namespace) -> Dict[str, Any]:
    """执行者、目的与起始提交：识别不到的字段留空，并写进 missing。"""
    source: Dict[str, Any] = {}
    for key in ("actor", "purpose"):
        value = getattr(args, key, None)
        if value:
            source[key] = str(value)
    revision = args.source_revision or git_revision(Path(args.root or "."))
    if revision:
        source["source_revision"] = revision
    return source


def _prep_bundle(spec_path: str) -> Optional[Path]:
    """实验配置包 = spec 同目录带 manifest.json；手写 spec 没有这一份，不登记运行。"""
    try:
        bundle = Path(spec_path).resolve().parent
    except OSError:
        return None
    return bundle if (bundle / "manifest.json").is_file() else None


def _manifest_id(manifest: Path, fallback: str) -> str:
    """实验配置包 id：manifest 的 id 优先，读不出就用 spec 的 id。"""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback
    if isinstance(data, dict) and str(data.get("id") or "").strip():
        return str(data["id"]).strip()
    return fallback


def _prep_session(args: argparse.Namespace, session: ExperimentSession,
                  started_at: str) -> Optional[Dict[str, Any]]:
    """把本案认作实验配置包运行时填 state.prep，并给出要写的 run.json（手写 spec 返回空）。"""
    bundle = _prep_bundle(args.spec)
    if bundle is None:
        return None
    manifest = bundle / "manifest.json"
    spec_path = Path(args.spec).resolve()
    state_path = Path(args.state).resolve()
    decisions = ""
    if session.decisions_path:
        decisions = str(Path(session.decisions_path).resolve())
    checkout = evolve_base(args).resolve().parent.parent
    session.prep = {
        "id": _manifest_id(manifest, session.spec.id),
        "bundle": str(bundle),
        "memory_policy": "disabled",
        "manifest": str(manifest),
        "spec": str(spec_path),
        "started_at": started_at,
    }
    try:
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        if isinstance(manifest_data.get("plan"), dict):
            session.prep["plan"] = manifest_data["plan"]
    except (OSError, ValueError):
        pass
    run: Dict[str, Any] = {
        "schema": RUN_REGISTRATION_SCHEMA,
        "prep_id": session.prep["id"],
        "experiment_id": session.spec.id,
        "spec": str(spec_path),
        "state": str(state_path),
        "decisions": decisions,
        "root": str(checkout),
        "started_at": started_at,
        "updated_at": started_at,
        "last_heartbeat_at": started_at,
    }
    for key in ("actor", "purpose"):
        value = session.record_source.get(key)
        if value:
            run[key] = str(value)
    run["finished_at"] = None
    run["event_id"] = None
    run["stop_reason"] = None
    if session.prep.get("plan"):
        run["plan"] = session.prep["plan"]
    return run


def _update_run_registration(session: ExperimentSession, event: Dict[str, Any],
                             result: Dict[str, Any]) -> None:
    """``arms result`` 写成记录后回填同一个 run.json：完成时刻、事件 id、停止原因。"""
    bundle = str((session.prep or {}).get("bundle") or "")
    if not bundle:
        return
    path = Path(bundle) / "run.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"warning: 运行登记文件没有更新（{path}）：{exc}", file=sys.stderr)
        return
    if not isinstance(raw, dict):
        print(f"warning: 运行登记文件没有更新（{path}）：内容不是 JSON 对象",
              file=sys.stderr)
        return
    raw["finished_at"] = now_iso()
    raw["event_id"] = str(event.get("event_id") or "")
    raw["stop_reason"] = str(result.get("stop_reason") or "")
    write_json_atomic(path, raw)


@_state_locked
def cmd_arms_init(args: argparse.Namespace) -> int:
    state = Path(args.state)
    if state.exists() and not args.overwrite:
        print(f"error: state exists (use --overwrite): {state}", file=sys.stderr)
        return EXIT_INPUT
    try:
        policy = policy_for(args)
        session = init_session(
            args.spec, seed_file=args.seed_file,
            decisions_path=args.records or (str(state) + ".decisions.jsonl"),
            policy=policy, root=args.root,
        )
        session.dataset = _dataset(session.spec, SampleStore(base=evolve_base(args)))
        session.config_snapshot = _config_snapshot(policy, args)
        session.record_source = _record_source(args)
        mode = getattr(args, "automation_mode", "manual")
        approvals = list(dict.fromkeys(getattr(args, "approve_kind", []) or []))
        session.automation = {"mode": mode, "approvals": approvals}
        limits = {name: getattr(args, name, None) for name in ("max_seconds", "target_score")}
        if limits["max_seconds"] is not None and not 0 < limits["max_seconds"] < float("inf"):
            raise ExperimentError("max-seconds must be positive and finite")
        if limits["target_score"] is not None and not 0 <= limits["target_score"] <= 1:
            raise ExperimentError("target-score must be between 0 and 1")
        if limits["target_score"] is not None and any(arm.loop == "loo" for arm in session.spec.arms):
            raise ExperimentError("LOO audit does not support a best-candidate score threshold")
        session.automation.update(limits=limits, started_epoch=time.time())
        # run.json 与 state.prep 的 started_at 是同一个时刻，两处能对上。
        run = _prep_session(args, session, now_iso())
        _check_inputs(session, initializing=True)
        spec = session.spec
        if any(get_loop(arm.loop).fixed_roles for arm in spec.arms):
            training = {sid for arm in spec.arms for ids in spec.data_for(arm).values() for sid in ids}
            guard_isolated_samples(args, sorted(training), spec.samples[spec.eval_role])
        session.evaluation_boundary = _freeze_boundary(
            Path(args.root or ".").resolve(), evolve_base(args), session)
        _save(state, session)
        if run is not None:
            write_json_atomic(Path(session.prep["bundle"]) / "run.json", run)
        _append_event(session, "run_started", automation_mode=mode,
                      reason=str(session.spec.composition))
    except (ExperimentSpecError, LoopError, PolicyError, RecipeError,
            eval_boundary.BoundaryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_STATE
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    print(json.dumps({"experiment": session.spec.id, "state": str(state),
                      "arms": [arm.name for arm in session.spec.arms],
                      "composition": session.spec.composition,
                      "primary_arm": session.spec.primary_arm},
                     ensure_ascii=False, indent=2))
    return 0


@_state_locked
def cmd_arms_next(args: argparse.Namespace) -> int:
    state = Path(args.state)
    try:
        session = _load(state)
        before = session.pending
        if session.paused:
            action = {"kind": "paused", "pending": session.pending}
        else:
            action = session.next_action()
            _save(state, session)
        if session.pending is not None and session.pending != before:
            _append_issued_event(session, session.pending)
        if not session.paused and session.awaiting_approval():
            action = {"kind": "waiting_approval", "action_key": session.action_key(),
                      "pending": action}
        _touch_run(session)
        print(json.dumps(action, ensure_ascii=False, indent=2))
    except (ExperimentError, LoopError) as exc:
        _mark_integrity_failure(state, exc)
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_STATE
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    return 0


@_state_locked
def cmd_arms_control(args: argparse.Namespace) -> int:
    state = Path(args.state)
    try:
        session = _load(state, check_inputs=args.command not in ("pause", "stop"))
        if args.command == "pause":
            if session.phase == "done":
                raise ExperimentError("experiment has completed")
            session.paused = True
        elif args.command == "stop":
            session.stop()
        elif args.command == "resume":
            if session.stop_reason == "user_stop":
                raise ExperimentError("stopped experiment cannot resume")
            session.paused = False
        elif args.command == "approve":
            session.approve(args.action_key)
        if args.command != "status":
            _save(state, session)
            _append_event(session, "control", reason=args.command, control=args.command)
            _touch_run(session, **({"stop_reason": session.stop_reason}
                                   if args.command == "stop" else {}))
        print(json.dumps({"experiment": session.spec.id, "phase": session.phase,
                          "paused": session.paused,
                          "automation": session.automation,
                          "pending": session.pending,
                          "action_key": session.action_key(),
                          "waiting_approval": session.awaiting_approval()},
                         ensure_ascii=False, indent=2))
    except (ExperimentError, LoopError) as exc:
        _mark_integrity_failure(state, exc)
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_STATE
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    return 0


@_state_locked
def cmd_arms_apply(args: argparse.Namespace) -> int:
    state = Path(args.state)
    try:
        session = _load(state)
        pending = session.pending
        if pending is None:
            raise ExperimentError("no pending action; call next first")
        kind = pending["action"].get("kind")
        if args.kind and args.kind != kind:
            raise ExperimentError(f"pending action is {kind!r}, not {args.kind!r}")
        if session.prep.get("optimization"):
            raise ExperimentError("自主优化须隔离 Memory，必须通过 drive --isolated-executor-dir 执行，禁止手填回执")
        if session.automation.get("executor_digest"):
            raise ExperimentError("独立执行期间不能手工提交回执")
        session.automation["manual_or_external"] = True
        result = action_result(args, kind)
        if kind == "evaluate" and getattr(args, "memory_disabled", False):
            result["memory_disabled"] = True
            result["memory_used"] = False
        if (kind == "evaluate" and isinstance(result, dict)
                and "candidate" not in result and isinstance(pending.get("candidate"), dict)):
            # 本地 CLI 是受信执行者：它执行的正是这个待派发动作，回执绑定该动作的候选摘要。
            result["candidate"] = dict(pending["candidate"])
        action_id = pending["action"].get("action_id")
        if action_id is not None and "action_id" not in result:
            result["action_id"] = action_id
        before_ids = _candidate_ids(session)
        _guard_sealed(session, pending)
        before = session.loop.result() if session.loop and not pending.get("eval") else {}
        session.apply(pending, result)
        notices = []
        if before:
            after = session.loop.result()
            new, old = after.get("best_score"), before.get("best_score")
            if isinstance(new, (int, float)) and (old is None or new > old):
                notices.append({"kind": "new_best" if old is not None else "first_score",
                                "candidate": after.get("best_id"), "score": new, "previous": old})
            old_active, active = before.get("active_id"), after.get("active_id")
            if active and old_active and active != old_active and active in before_ids:
                notices.append({"kind": "active_changed", "from": old_active, "to": active})
            if kind == "evaluate":
                candidate = pending["action"].get("candidate_id")
                row = next((r for r in after.get("candidates") or []
                            if isinstance(r, dict) and r.get("id") == candidate), {})
                parent = next((r for r in after.get("candidates") or []
                               if isinstance(r, dict) and r.get("id") == row.get("parent")), {})
                scores, baseline = row.get("scores") or {}, parent.get("scores") or {}
                if scores and set(scores) == set(baseline) == set(after.get("search_samples") or []):
                    down = sum(1 for k, v in scores.items() if v < baseline[k])
                    if down:
                        notices.append({"kind": "regression", "candidate": candidate,
                                        "parent": row["parent"], "lower_scores": down})
        _save(state, session)
        _append_applied_event(session, pending, result, before_ids)
        _touch_run(session)
        print(json.dumps({"arm": pending["arm"], "applied": kind,
                          **({"progress": notices} if notices else {})},
                         ensure_ascii=False, indent=2))
    except (ExperimentError, LoopError) as exc:
        _mark_integrity_failure(state, exc)
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_STATE
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    return 0


@_state_locked
def cmd_arms_drive(args: argparse.Namespace) -> int:
    """Run registered actions through real external executors, one at a time.

    Each executor receives the pending action as JSON on stdin and returns a JSON
    result on stdout. Only ordinary runs can resume from an external receipt.
    Optimization requires fresh evidence for any action missing from the state.
    """
    state = Path(args.state)
    isolated = getattr(args, "isolated_executor_dir", None)
    receipt_path = Path(str(state) + (".isolated-result.json" if isolated else ".action-result.json"))
    try:
        from ..stage_runner import StageError, load_argv
        commands = {
            "target": load_argv(args.target_command) if args.target_command else None,
            "worker": load_argv(args.worker_command) if args.worker_command else None,
            "judge": load_argv(args.judge_command) if args.judge_command else None,
        }
        for actor, command in commands.items():
            if command is not None and (not command or not all(
                    isinstance(part, str) and part for part in command)):
                raise ExperimentError(f"{actor} command must be non-empty JSON argv")
        if not any(commands.values()):
            raise ExperimentError("at least one external executor command is required")
        if args.max_actions < 1 or args.timeout < 1:
            raise ExperimentError("max-actions and timeout must be positive")
        completed = 0
        while completed < args.max_actions:
            session = _load(state)
            if session.paused:
                status = "paused"
                break
            bound = session.automation.get("executor_digest")
            if session.prep.get("optimization") and not isolated:
                raise ExperimentError("自主优化需要 受信任的本地独立执行器，禁止普通会话执行")
            if isolated:
                from ..isolated_executor import identity
                current = identity(Path(isolated), commands)
                if session.automation.get("manual_or_external") or (bound and current != bound):
                    raise ExperimentError("执行方式或独立执行器发生变化，请重新建立实验")
                session.automation["executor_digest"] = current
            elif bound:
                raise ExperimentError("不能从独立执行切换到普通执行")
            else:
                session.automation["manual_or_external"] = True
            before_pending = session.pending
            pending = session.next_action()
            _save(state, session)
            if session.pending is not None and session.pending != before_pending:
                _append_issued_event(session, session.pending)
            _touch_run(session)
            if pending.get("kind") == "stop":
                status = "done"
                break
            if session.awaiting_approval():
                status = "waiting_approval"
                break
            action = pending["action"]
            actor = action.get("actor")
            if not actor:
                loop = get_loop(str(pending.get("loop") or ""))
                actor = action_actor(loop, str(action.get("kind") or ""))
            if not actor:
                raise ExperimentError(
                    f"action kind {action.get('kind')!r} has no registered actor")
            _guard_sealed(session, pending)
            command = commands.get(actor)
            if command is None:
                status = "missing_executor:" + str(actor)
                break
            key = session.action_key()
            if isolated:
                key = current + ":" + key
            receipt = None
            if not session.prep.get("optimization") and receipt_path.is_file():
                stored = json.loads(receipt_path.read_text(encoding="utf-8"))
                if stored.get("action_key") == key:
                    receipt = stored.get("result")
            if receipt is None:
                if isolated:
                    from ..isolated_executor import dispatch
                    receipt = dispatch(session, pending, actor, command, commands.get("judge"),
                                       Path(isolated), args.timeout)
                else:
                    process = subprocess.run(command, cwd=args.cwd or None,
                                         input=json.dumps(pending, ensure_ascii=False),
                                         capture_output=True, text=True, encoding="utf-8",
                                         timeout=args.timeout, check=False)
                    if process.returncode:
                        raise ExperimentError("external executor failed: " + process.stderr[-1500:])
                    receipt = json.loads(process.stdout)
                if not isinstance(receipt, dict):
                    raise ExperimentError("external executor must return a JSON object")
                session.check_memory(pending, receipt)
                if not session.prep.get("optimization"):
                    write_json_atomic(receipt_path, {"action_key": key, "result": receipt})
            if action.get("action_id") is not None and "action_id" not in receipt:
                receipt = {**receipt, "action_id": action["action_id"]}
            before_ids = _candidate_ids(session)
            _check_inputs(session)
            _guard_sealed(session, pending)
            if isolated and identity(Path(isolated), commands) != current:
                raise ExperimentError("执行期间角色程序发生变化，结果作废")
            if session.prep.get("optimization"):
                session.automation.setdefault("executions", []).append({
                    "action": key, "kind": action["kind"], "sample": action.get("sample_id"), "arm": pending["arm"],
                    "candidate": action.get("candidate_id"), "side": action.get("verification"),
                    "repeat": action.get("repeat"), "calls": receipt["calls"], "step_ids": receipt.get("step_ids", []),
                    "elapsed_ms": receipt["usage"]["elapsed_ms"],
                    "backend": (receipt.get("isolation") or {}).get("backend")})
                if (receipt.get("isolation") or {}).get("backend"):
                    session.automation["isolation_backend"] = receipt["isolation"]["backend"]
            session.apply(pending, receipt)
            _save(state, session)
            _append_applied_event(session, pending, receipt, before_ids)
            _touch_run(session)
            receipt_path.unlink(missing_ok=True)
            completed += 1
        else:
            status = "limit"
        print(json.dumps({"status": status, "applied": completed,
                          "pending": session.pending, "action_key": session.action_key()},
                         ensure_ascii=False, indent=2))
        return 0 if not status.startswith("missing_executor:") else EXIT_STATE
    except (ExperimentError, LoopError, StageError, OSError, ValueError,
            subprocess.SubprocessError) as exc:
        _mark_integrity_failure(state, exc)
        try:
            failed = _load(state, check_inputs=False)
            failed.automation["execution_error"] = str(exc)
            failed.paused = True
            _save(state, failed)
        except (OSError, ValueError, LoopError):
            pass
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_STATE


def _mean(scores: Dict[str, Any]) -> Optional[float]:
    values = [float(value) for value in scores.values()
              if isinstance(value, (int, float)) and not isinstance(value, bool)]
    if not values:
        return None
    return round(sum(values) / len(values), 9)


def _loop_version(loop_id: str) -> str:
    try:
        return get_loop(loop_id).version
    except LoopError:
        return ""


def _arm_round(arm: Dict[str, Any]) -> Dict[str, Any]:
    """每臂一行：算法、预算、停止原因与选中候选。逐动作日志留在 decisions.jsonl。"""
    loop_id = str(arm.get("loop") or "")
    return {
        "arm": str(arm.get("arm") or ""),
        "loop": loop_id,
        "run_id": str(arm.get("run_id") or ""),
        "algorithm_version": _loop_version(loop_id),
        "calls": arm.get("calls"),
        "worker_calls": arm.get("worker_calls"),
        "budget": dict(arm.get("budget") or {}),
        "stop_reason": str(arm.get("stop_reason") or ""),
        "best_id": arm.get("best_id"),
        "best_score": arm.get("best_score"),
        "eval_score": arm.get("eval_score"),
        "seed_digest": arm.get("seed_digest"),
        "search_details": {key: arm[key] for key in (
            "pareto", "search_samples", "select_stage", "propose_stage", "population", "accepted",
            "rejected", "epochs", "epoch", "phase", "batches_done", "active_id",
            "initial_score", "seed_score", "eval_role", "eval_scores", "eval_calls",
            "audit_units", "utilities", "shrink_queue", "shrink_threshold",
            "dev_samples", "train_samples",
        ) if key in arm},
    }


def _candidate_entry(arm: Dict[str, Any], candidate_id: str, parent: Any,
                     scores: Dict[str, Any], mean: Any, text: str,
                     files: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    files = files if isinstance(files, dict) else {}
    return {
        "arm": str(arm.get("arm") or ""),
        "run_id": str(arm.get("run_id") or ""),
        "candidate_id": candidate_id,
        "parent": parent,
        "scores": dict(scores),
        "mean_score": mean,
        "text_digest": content_digest(files, text) if (files or text) else None,
        "files": sorted(str(path) for path in files),
    }


def _arm_candidates(arm: Dict[str, Any]) -> List[Dict[str, Any]]:
    """列出该臂可交接的候选；没有文本的循环只记身份与分数，摘要留空。"""
    rows: List[Dict[str, Any]] = []
    raw = arm.get("candidates")
    if isinstance(raw, list) and raw:
        for item in raw:
            if not isinstance(item, dict):
                continue
            scores = {str(key): float(value)
                      for key, value in (item.get("scores") or {}).items()
                      if isinstance(value, (int, float)) and not isinstance(value, bool)}
            entry = _candidate_entry(
                arm, str(item.get("id") or ""), item.get("parent"),
                scores, _mean(scores), str(item.get("text") or item.get("skill") or ""),
                item.get("files") if isinstance(item.get("files"), dict) else {})
            if isinstance(item.get("feedback"), dict):
                entry["feedback"] = dict(item["feedback"])
            rows.append(entry)
        return rows
    history = arm.get("history")
    if isinstance(history, list) and history:
        # 这类循环的 result() 只给 id/parent/分数；选中候选的文本仍可从
        # best_skill 取到，其余候选的摘要留空，交接校验会因此拒绝关联。
        best_id = str(arm.get("best_id") or "")
        best_skill = str(arm.get("best_skill") or "")
        best_files = arm.get("best_files") if isinstance(arm.get("best_files"), dict) else {}
        for item in history:
            if not isinstance(item, dict):
                continue
            candidate_id = str(item.get("id") or "")
            text = best_skill if candidate_id and candidate_id == best_id else ""
            files = best_files if candidate_id == best_id else {}
            entry = _candidate_entry(
                arm, candidate_id, item.get("parent"), dict(item.get("scores") or {}),
                item.get("score"), text, files)
            if isinstance(item.get("decision"), dict):
                entry["decision"] = dict(item["decision"])
            rows.append(entry)
        return rows
    best_id = str(arm.get("best_id") or "")
    if best_id:
        entry = _candidate_entry(arm, best_id, None, dict(arm.get("scores") or {}),
                                     arm.get("best_score"),
                                     str(arm.get("best_skill") or ""),
                                     arm.get("best_files") if isinstance(arm.get("best_files"), dict) else {})
        if isinstance(arm.get("feedback"), dict):
            entry["feedback"] = dict(arm["feedback"])
        rows.append(entry)
    return rows


def _usage(arms: List[Dict[str, Any]]) -> Dict[str, Any]:
    values: Dict[str, Any] = {"target_runs": 0, "worker_calls": 0}
    tokens = 0
    tokens_known = bool(arms)
    for arm in arms:
        used = (arm.get("budget") or {}).get("used") or {}
        # 每臂跑完后在 dev/eval 上补评一遍，这项执行不在循环预算里，另加。
        values["target_runs"] += int(used.get("target_runs") or 0)
        values["target_runs"] += int(arm.get("eval_calls") or 0)
        values["worker_calls"] += int(used.get("worker_calls") or 0)
        if arm.get("costs"):
            for key in ("measurements", "eval_measurements"):
                m = arm.get(key) or {}
                count = m.get("evaluation_rollouts", 0) + m.get("optimizer_calls", 0)
                if (m.get("usage_coverage") or {}).get("tokens", 0) != count or m.get("partial_history"):
                    tokens_known = False
                tokens += m.get("tokens") or 0
        elif "tokens" in used:
            tokens += int(used.get("tokens") or 0)
        else:
            tokens_known = False
    if tokens_known:
        values["tokens"] = tokens
    missing = [] if tokens_known else ["tokens"]
    return {"values": values, "missing": missing}


def _trace_name(session: ExperimentSession) -> str:
    """实验配置包 manifest 里记录的短名；手写 spec 没有这份 manifest 时返回空。"""
    path = str((session.prep or {}).get("manifest") or "")
    if not path:
        return ""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("traceName") or "").strip() if isinstance(data, dict) else ""


def _search_record(session: ExperimentSession, result: Dict[str, Any]) -> Dict[str, Any]:
    """把一次已完成的搜索实验整理成一条 Store 记录的主体。

    预算、用量、候选与停止原因都从 ``result()`` 原样取，不重算分数。模型由外部
    驱动调用，记录里留空并标进 missing。
    """
    spec = session.spec
    arms = [arm for arm in (result.get("arms") or []) if isinstance(arm, dict)]
    rounds = [_arm_round(arm) for arm in arms]
    candidates: List[Dict[str, Any]] = []
    for arm in arms:
        candidates.extend(_arm_candidates(arm))
    usage = _usage(arms)
    primary = str(result.get("primary_arm") or "")
    primary_arm = next((arm for arm in arms if arm.get("arm") == primary),
                       arms[0] if arms else {})
    loop_id = str(primary_arm.get("loop") or "")
    record_source = dict(session.record_source)
    missing = ["model"] + list(usage.get("missing") or [])
    for key in ("actor", "purpose", "source_revision"):
        if not record_source.get(key):
            missing.append(key)
    record = {
        "target": spec.target,
        "component": spec.component,
        "composition": spec.composition,
        "scope_regions": list(spec.scope_regions),
        "primary_arm": primary,
        "stop_reason": str(result.get("stop_reason") or ""),
        "spec_snapshot": spec.to_dict(),
        "config_snapshot": dict(session.config_snapshot),
        "dataset": dict(session.dataset),
        "random_seed": spec.seed,
        "initial_candidate_digest": content_digest(spec.seed_files, spec.seed_text),
        "initial_candidate_files": sorted(spec.seed_files),
        "algorithm": {"id": loop_id, "version": _loop_version(loop_id)},
        "model": {"id": "", "revision": ""},
        "budget": {str(arm.get("arm") or ""): dict(arm.get("budget") or {})
                   for arm in arms},
        "usage": usage,
        "rounds": rounds,
        "candidates": candidates,
        "missing": missing,
    }
    trace_name = _trace_name(session)
    if trace_name:
        record["trace_name"] = trace_name
    for key in ("actor", "purpose", "source_revision"):
        if record_source.get(key):
            record[key] = str(record_source[key])
    if session.prep:
        # 记录与实验配置包的对应关系：面板据此从记录反查实验配置包。
        record["prep"] = {key: session.prep.get(key) for key in
                          ("id", "bundle", "manifest", "spec", "started_at")}
    if session.evaluation_boundary:
        record["evaluation_boundary"] = eval_boundary.summary(
            session.evaluation_boundary, verify=True)
    return record


def _write_search_report(session: ExperimentSession, result: Dict[str, Any],
                         event_id: str) -> None:
    """Refresh derived facts, preserving Agent notes in the separate report.md."""
    if not session.prep.get("bundle"):
        return
    from _fs import atomic_write_text
    from ..search_report import PAIRS, frontier_svg, render, summarize
    bundle = Path(session.prep["bundle"])
    facts = summarize(result, _arm_candidates, _trace_name(session), event_id)
    facts["boundaryId"] = (session.evaluation_boundary or {}).get("id")
    facts["policyHash"] = session.config_snapshot.get("policy_hash")
    facts["usage"] = _usage(result["arms"])
    facts["generatedAt"] = now_iso()
    manifest_path = bundle / "manifest.json"
    if manifest_path.is_file():
        facts["environment"] = json.loads(manifest_path.read_text(encoding="utf-8")).get("environment")
    # Persist comparison conditions without sending prompts or model outputs to the UI.
    for arm, spec in zip(facts["arms"], session.spec.arms):
        entries = [e for e in session.automation.get("executions", []) if e.get("arm") == spec.name]
        calls = [call for entry in entries for call in entry.get("calls", [])]
        search = [call for entry in entries if not entry.get("side") for call in entry.get("calls", [])]
        arm["comparison"] = {
            "base": session.spec.base_rev, "scope": sorted(session.spec.scope_regions),
            "models": sorted({call["model"] for call in calls}) if calls and all(
                call.get("model") for call in calls) else [],
            "samplesDigest": session.dataset.get("sample_digests") or None,
            "seed": session.spec.seed, "limits": [spec.budget, session.automation.get("limits")],
            "roles": {k: sorted(v) for k, v in session.spec.samples.items()},
            "params": sha256_text(json.dumps([spec.params, spec.recipe], sort_keys=True)),
            "searchTokens": sum(c["input"] + c["output"] for c in search) if search else None,
        }
    for index, arm in enumerate(facts["arms"], 1):
        for x, y in PAIRS[1:]:
            pairs = [[p[x], p[y]] for p in arm["chart"] if x in p and y in p]
            if pairs:
                atomic_write_text(bundle / f"frontier-{index}-{x}-{y}.svg", frontier_svg(pairs, x, y))
        if arm.get("points"):
            atomic_write_text(bundle / f"frontier-{index}.svg", frontier_svg(arm["points"]))
    atomic_write_text(bundle / "report.generated.md", render(facts))
    write_json_atomic(bundle / "report.generated.json", facts)


@_state_locked
def cmd_arms_result(args: argparse.Namespace) -> int:
    try:
        session = _load(Path(args.state))
        result = session.result()
        if result.get("done") and not args.no_record:
            event = open_store(evolve_base(args)).record_search(
                _search_record(session, result),
                experiment_id=session.spec.id,
                run_id=str(result.get("run_id") or ""),
            )
            print(f"search record: {event.get('event_id')}", file=sys.stderr)
            try:
                _update_run_registration(session, event, result)
                _write_search_report(session, result, str(event.get("event_id") or ""))
            except OSError as exc:
                print(f"warning: 搜索已归档，运行登记或报告未更新：{exc}", file=sys.stderr)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ExperimentError, LoopError, RSIStoreError, RecordError) as exc:
        _mark_integrity_failure(Path(args.state), exc)
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_STATE
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    return 0


def register(experiment_subparsers: argparse._SubParsersAction) -> None:
    arms = experiment_subparsers.add_parser(
        "arms", help="多组对照/顺序链组合实验：init / next / apply / result")
    sub = arms.add_subparsers(dest="arms_command", required=True)

    init = sub.add_parser("init", help="按 spec 新建实验状态")
    init.add_argument("--spec", required=True, help="实验 spec YAML")
    init.add_argument("--state", required=True, help="状态 JSON 路径")
    init.add_argument("--seed-file", default=None, help="覆盖 spec 的 seed 文本")
    init.add_argument("--records", default=None, help="决策记录 JSONL；默认 <state>.decisions.jsonl")
    init.add_argument("--root", default=None, help="策略根目录（默认当前目录）")
    init.add_argument("--policy", default=None, help="显式策略文件")
    init.add_argument("--profile", default=None)
    init.add_argument("--pipeline", default=None)
    init.add_argument("--actor", default=None, help="执行者（写进搜索记录，必填才记）")
    init.add_argument("--purpose", default=None, help="本次搜索目的（写进搜索记录）")
    init.add_argument("--source-revision", default=None,
                      help="起始提交（默认取 --root 或当前目录的 HEAD；取不到就不记）")
    init.add_argument("--overwrite", action="store_true")
    init.add_argument("--automation-mode", choices=("manual", "assisted", "automatic"),
                      default="manual")
    init.add_argument("--max-seconds", type=float, default=None)
    init.add_argument("--target-score", type=float, default=None)
    init.add_argument("--approve-kind", action="append", default=[],
                      help="半自动运行中需审批的动作 kind，可重复指定")
    init.set_defaults(func=cmd_arms_init)

    nxt = sub.add_parser("next", help="取下一个 {arm, loop, action}")
    nxt.add_argument("--state", required=True)
    nxt.set_defaults(func=cmd_arms_next)

    heartbeat = sub.add_parser("heartbeat", help="刷新运行心跳，不改变实验状态")
    heartbeat.add_argument("--state", required=True)
    heartbeat.set_defaults(func=cmd_arms_heartbeat)

    for name in ("status", "pause", "resume", "approve", "stop"):
        control = sub.add_parser(name, help="查看或控制实验运行状态")
        control.add_argument("--state", required=True)
        if name == "approve":
            control.add_argument("--action-key", required=True)
        control.set_defaults(func=cmd_arms_control, command=name)

    apply_p = sub.add_parser("apply", help="按动作回写结果")
    apply_p.add_argument("--state", required=True)
    add_action_result_args(apply_p)
    apply_p.add_argument("--memory-disabled", action="store_true",
                         help="确认本次诊断已禁用 Memory 注入和检索")
    apply_p.set_defaults(func=cmd_arms_apply)

    drive = sub.add_parser("drive", help="用外部执行命令推进已初始化实验")
    drive.add_argument("--state", required=True)
    drive.add_argument("--isolated-executor-dir", help="Linux 独立执行器目录，仅含受信任的离线程序及其依赖")
    drive.add_argument("--target-command", default="", help="目标评估器 JSON argv")
    drive.add_argument("--worker-command", default="", help="优化 Worker JSON argv")
    drive.add_argument("--judge-command", default="", help="判分器 JSON argv")
    drive.add_argument("--cwd", default=None, help="外部命令的工作目录")
    drive.add_argument("--timeout", type=float, default=600)
    drive.add_argument("--max-actions", type=int, default=1)
    drive.set_defaults(func=cmd_arms_drive)

    result = sub.add_parser("result", help="输出每组结果与主组读数")
    result.add_argument("--state", required=True)
    result.add_argument("--root", default=None,
                        help="检出根（默认当前目录；决定搜索记录写进哪个 store）")
    result.add_argument("--no-record", action="store_true",
                        help="只读结果，不写搜索实验记录")
    result.set_defaults(func=cmd_arms_result)
