"""Trusted local role processes with fresh profiles, not an OS security boundary."""
import hashlib
import json
import os
import tempfile
import subprocess
import time
from pathlib import Path

from .experiment_session import action_binding, binding_matches
from .memory_policy import require_memory_receipt
from .samples import SampleStore


def identity(directory, commands):
    """Bind each restart to the same role programs and command lines."""
    digest = hashlib.sha256(json.dumps(commands, sort_keys=True).encode())
    for role, command in sorted(commands.items()):
        if not command:
            continue
        folder = directory / role
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("缺少独立执行目录 " + role)
        for path in sorted(folder.rglob("*")):
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise ValueError("独立执行目录仅允许普通文件和目录")
            if path.name.lower() in {"memory.md", "project_memory.md", ".codex", ".claude", ".dsh", "memories", "memory", ".git"}:
                raise ValueError("执行目录含历史记录或 Memory 文件")
            if path.is_file():
                digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
                with path.open("rb") as stream:
                    content = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        content.update(block)
                    digest.update(content.digest())
    return digest.hexdigest()


def invoke(directory, role, command, payload, timeout):
    if role not in ("worker", "target", "judge") or not command:
        raise ValueError("独立执行缺少角色或命令")
    assets = directory.resolve() / role
    if assets.is_symlink() or not assets.is_dir():
        raise ValueError("请提供独立的角色程序目录")
    # Keep existing role-relative command lines usable without a mount.
    argv = [str(assets / arg[len("/executor/"):]) if arg.startswith("/executor/") else arg
            for arg in command]
    with tempfile.TemporaryDirectory(prefix="rsi-") as home:
        env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR", "PATHEXT")
               if key in os.environ}
        env.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                                  "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "TMP", "TEMP", "TMPDIR"), home))
        env.update(LANG="C.UTF-8", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                   PYTHONIOENCODING="utf-8")
        process = subprocess.run(argv, cwd=assets, env=env, input=json.dumps(payload),
                                 capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if process.returncode:
        raise ValueError(f"独立执行失败，角色 {role}，退出码 {process.returncode}")
    result = json.loads(process.stdout)
    if not isinstance(result, dict):
        raise ValueError("执行回执必须为对象")
    result["_isolation"] = {"backend": "local-process"}
    return result


def meter(events):
    """Aggregate provider completions independently of diagnosis steps. Only persist counts and opaque event hashes."""
    if not isinstance(events, list) or not events:
        raise ValueError("缺少诊断模型调用记录")
    calls = {}
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("模型调用记录格式错误")
        key = event.get("request_id")
        values = [event.get(k) for k in ("input_tokens", "output_tokens")]
        if (not isinstance(key, str) or not key.strip() or key in calls
                or any(type(v) is not int or v < 0 for v in values) or not sum(values)):
            raise ValueError("模型调用记录重复或缺少有效用量")
        calls[key] = (values, event.get("model"))
    return [{"id": hashlib.sha256(k.encode()).hexdigest(), "input": v[0], "output": v[1],
             **({"model": model.strip()} if isinstance(model, str) and model.strip() else {})}
            for k, (v, model) in calls.items()]


def fresh_calls(session, events):
    calls = meter(events)
    seen = {c["id"] for entry in session.automation.get("executions", []) for c in entry["calls"]}
    if any(c["id"] in seen for c in calls):
        raise ValueError("模型调用记录已使用，拒绝重复计费")
    return calls


def dispatch(session, pending, actor, command, judge, directory, timeout):
    if not session.prep.get("bundle") or not session.evaluation_boundary:
        raise ValueError("独立执行要求已冻结的工作台执行包")
    action = pending["action"]
    expected_binding = pending.get("candidate")
    if isinstance(expected_binding, dict):
        actual_binding = action_binding(action, str(expected_binding.get("side") or ""))
        if not binding_matches(expected_binding, actual_binding):
            raise ValueError("待执行候选的文件摘要与已绑定候选不一致，拒绝执行")
    if action["kind"] != "evaluate":
        if actor != "worker":
            raise ValueError("不支持该角色的独立动作")
        start = time.monotonic()
        result = invoke(directory, actor, command, pending, timeout)
        isolation = result.pop("_isolation", None)
        if session.prep.get("optimization"):
            elapsed = round((time.monotonic() - start) * 1000)
            calls = fresh_calls(session, result.pop("events", None))
            tokens = sum(c["input"] + c["output"] for c in calls)
            result.update(calls=calls, usage={"tokens": tokens, "elapsed_ms": elapsed})
        if isolation:
            result["isolation"] = isolation
        return result
    if not judge:
        raise ValueError("独立执行需要独立的评分命令")
    base = Path(session.prep["bundle"]).resolve().parents[2]
    sample = SampleStore(base=base).require(action["sample_id"])
    # The target cannot see the identifier, expected answer or which side is being tested.
    payload = {"input": sample.input, "candidate": {
        key: action[key] for key in ("skill", "files") if key in action}}
    start = time.monotonic()
    answer = invoke(directory, "target", command, payload, timeout)
    isolation = answer.pop("_isolation", None)
    elapsed = round((time.monotonic() - start) * 1000)
    memory = require_memory_receipt(answer)
    if "output" not in answer:
        raise ValueError("诊断执行器必须返回 output")
    calls = fresh_calls(session, answer.get("events")) if session.prep.get("optimization") else []
    if calls:
        trace = answer.get("diagnosis_steps")
        if (not isinstance(trace, list) or not trace
                or any(not isinstance(s, str) or not s.strip() for s in trace)
                or len(set(trace)) != len(trace)):
            raise ValueError("缺少独立的诊断步骤记录或步骤编号重复")
    verdict = invoke(directory, "judge", judge, {
        "input": sample.input, "expected": sample.expected, "output": answer["output"]}, timeout)
    if isolation is None:
        isolation = verdict.pop("_isolation", None)
    else:
        verdict.pop("_isolation", None)
    result = {"memory_disabled": memory["memory_disabled"],
              "memory_used": memory["memory_used"],
              "score": verdict.get("score"), "usage": {"elapsed_ms": elapsed}}
    if isolation:
        result["isolation"] = isolation
    if isinstance(expected_binding, dict):
        result["candidate"] = dict(expected_binding)
    if not pending.get("eval") and isinstance(verdict.get("feedback"), str):
        result["feedback"] = verdict["feedback"]
    if calls:
        result.update(calls=calls, steps=len(trace), step_ids=trace,
                      tokens=sum(c["input"] + c["output"] for c in calls))
        result["usage"]["tokens"] = result["tokens"]
        return result
    for key in ("tokens", "steps"):
        value = answer.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
    if "tokens" in result:
        result["usage"]["tokens"] = result["tokens"]
    return result
