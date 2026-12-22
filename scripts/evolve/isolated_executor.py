"""Offline executor protocol. No repository, workspace or inherited credentials in the child."""
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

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
            if path.is_file():
                digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
                with path.open("rb") as stream:
                    content = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        content.update(block)
                    digest.update(content.digest())
    return digest.hexdigest()


def invoke(directory, role, command, payload, timeout):
    sandbox = shutil.which("bwrap")
    if sys.platform != "linux" or not sandbox:
        raise ValueError("独立执行需要 Linux 与 bubblewrap，未降级为普通执行")
    if role not in ("worker", "target", "judge") or not command:
        raise ValueError("独立执行缺少角色或命令")
    assets = directory.resolve() / role
    if assets.is_symlink() or not assets.is_dir():
        raise ValueError("请提供独立的角色程序目录")
    argv = [sandbox, "--die-with-parent", "--new-session", "--unshare-all",
            "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for name in ("/usr", "/bin", "/lib", "/lib64"):
        if Path(name).is_dir():
            argv += ["--ro-bind", name, name]
    argv += ["--ro-bind", str(assets), "/executor", "--chdir", "/tmp", "--", *command]
    process = subprocess.run(argv, input=json.dumps(payload), capture_output=True,
                             text=True, encoding="utf-8", timeout=timeout,
                             env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    if process.returncode:
        raise ValueError(f"独立执行失败，角色 {role}，退出码 {process.returncode}")
    result = json.loads(process.stdout)
    if not isinstance(result, dict):
        raise ValueError("执行回执必须为对象")
    return result


def dispatch(session, pending, actor, command, judge, directory, timeout):
    if not session.prep.get("bundle") or not session.evaluation_boundary:
        raise ValueError("独立执行要求已冻结的工作台执行包")
    action = pending["action"]
    if action["kind"] != "evaluate":
        if actor != "worker":
            raise ValueError("不支持该角色的独立动作")
        return invoke(directory, actor, command, pending, timeout)
    if not judge:
        raise ValueError("独立执行需要独立的评分命令")
    base = Path(session.prep["bundle"]).resolve().parents[2]
    sample = SampleStore(base=base).require(action["sample_id"])
    # The target cannot see the identifier, expected answer or which side is being tested.
    payload = {"input": sample.input, "candidate": {
        key: action[key] for key in ("skill", "files") if key in action}}
    start = time.monotonic()
    answer = invoke(directory, "target", command, payload, timeout)
    elapsed = round((time.monotonic() - start) * 1000)
    if answer.get("memory_used") or answer.get("memory_disabled") is False:
        raise ValueError("诊断执行器报告 Memory 未禁用，拒绝评分")
    if "output" not in answer:
        raise ValueError("诊断执行器必须返回 output")
    verdict = invoke(directory, "judge", judge, {
        "input": sample.input, "expected": sample.expected, "output": answer["output"]}, timeout)
    result = {"memory_disabled": True, "score": verdict.get("score"), "usage": {"elapsed_ms": elapsed}}
    if not pending.get("eval") and isinstance(verdict.get("feedback"), str):
        result["feedback"] = verdict["feedback"]
    for key in ("tokens", "steps"):
        value = answer.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
    if "tokens" in result:
        result["usage"]["tokens"] = result["tokens"]
    return result
