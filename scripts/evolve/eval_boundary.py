# -*- coding: utf-8 -*-
"""评估边界：冻结评估条件、保护评分器与评估数据、隔离输入异常。

设计问题见设计访谈 Q89–Q94：

- Q89：优化与评估分离，候选不能控制评估环境、数据和结果；封存评测的反馈与
  复用受限。
- Q90：评分器及依赖、公式、权重、阈值、样本与划分、失败和超时规则、模型环境、
  基线、正式预算与重复次数在开始前冻结；改变口径必须新建评估版本并重评基线。
- Q93/Q94：输入或评分器被改写时不能继续当作有效结果；可疑候选隔离留证，
  完整性受损时标记受影响结果不可信并阻断交付。

本模块把评估需要的条件与评分器源码复制到运行目录下的独立区域
（``<base>/eval-boundaries/<id>/``），清单记录每个文件与样本内容的摘要。
调用方在读取/写入评估结果前核对清单与线上文件：

- 受保护副本被改写 → 清单摘要失配，边界不可信。
- 线上评分器或样本在冻结后发生变化 → 边界不可信，已产生的结果不能用于交付。
- 交付前按提案/实验关联检查边界状态，不可信或已隔离时拒绝交付。

边界不是操作系统级沙箱：同一用户对运行目录仍有写权限，拥有同等权限的进程
可以同时改写清单与副本。本模块保证的是「改写可见、结果会被标记为不可信、
交付会被阻断」；真正抵抗恶意候选的隔离环境属于 Wild Mode 的前置条件，在
隔离环境具备之前不开放 Wild Mode。边界只冻结与评估有关的代码与数据，不复制
候选正文，也不修改搜索算法、统计检验或判定阈值。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import yaml

from _fs import atomic_write_text
from .errors import EvolveError

SCHEMA = "rsi-eval-boundary-v1"
STATE_SCHEMA = "rsi-eval-boundary-state-v1"
DIR_NAME = "eval-boundaries"
SEALED_PURPOSES = ("test", "holdout", "regression")
SEALED_SEARCH_PURPOSES = ("test", "holdout")
CODE_REPO = Path(__file__).resolve().parents[2]

# 评估决策与 judge 实际会用到的入口与依赖；不复制整个仓库。
TOP_LEVEL_EVALUATOR_FILES = (
    "scripts/evolve.py",
    "scripts/_cli.py",
    "scripts/_stdio.py",
    "scripts/_fs.py",
    "scripts/exec_log_path.py",
    "scripts/sleuth_config.py",
    "scripts/_pr_status.py",
    "scripts/judge_adapter.py",
    "scripts/agent_adapter.py",
    "scripts/eval_arena.py",
    "scripts/holdout.py",
    "scripts/smoke_runner.py",
)


class BoundaryError(EvolveError, ValueError):
    """评估边界缺失、摘要不符或状态不允许继续。"""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}：{message}")
        self.code = code
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> Optional[str]:
    try:
        return _sha_bytes(Path(path).read_bytes())
    except OSError:
        return None


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _read_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _boundary_dir(base: Any, boundary_id: str) -> Path:
    return Path(base) / DIR_NAME / boundary_id


def _resolve(ref: Any, base: Any = None) -> Tuple[Path, Optional[Dict[str, Any]]]:
    """把 ref（边界引用）、目录或 base 下的边界 id 解析成目录与清单。"""
    if isinstance(ref, dict):
        if ref.get("path"):
            path = Path(ref["path"])
        elif ref.get("id"):
            path = _boundary_dir(ref.get("base") or base, str(ref["id"]))
        else:
            raise BoundaryError("E_BOUNDARY_REF", "边界引用缺少 path/id")
    elif isinstance(ref, Path):
        path = ref
    else:
        text = str(ref or "").strip()
        if not text:
            raise BoundaryError("E_BOUNDARY_REF", "缺少评估边界引用")
        candidate = Path(text)
        if candidate.exists() or candidate.suffix == ".json" or "\\" in text or "/" in text:
            path = candidate
        elif base is not None:
            path = _boundary_dir(base, text.split("#")[-1])
        else:
            path = candidate
    if path.name == "manifest.json":
        path = path.parent
    if path.name == "state.json":
        path = path.parent
    manifest = _read_json(path / "manifest.json")
    return path, manifest if isinstance(manifest, dict) else None


def _manifest_body(manifest: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in manifest.items() if key != "id"}


def _collect_code(code_root: Path) -> List[Tuple[str, bytes]]:
    root = Path(code_root)
    found: List[Tuple[str, bytes]] = []
    seen = set()

    def add(path: Path) -> None:
        try:
            if not path.is_file():
                return
            rel = path.relative_to(root).as_posix()
            if rel in seen:
                return
            found.append((rel, path.read_bytes()))
            seen.add(rel)
        except OSError:
            return

    for rel in TOP_LEVEL_EVALUATOR_FILES:
        add(root / rel)
    package = root / "scripts" / "evolve"
    if package.is_dir():
        for path in sorted(package.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            add(path)
    recipes = root / "config" / "rsi"
    if recipes.is_dir():
        for suffix in ("*.yaml", "*.yml", "*.json"):
            for path in sorted(recipes.rglob(suffix)):
                add(path)
    return found


def _sample_entries(rows: Iterable[Dict[str, Any]],
                    sample_files: Iterable[Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """把样本整理成含完整内容的记录与快照条目。"""
    records: List[Dict[str, Any]] = []
    entries: List[Dict[str, Any]] = []

    def add_record(record: Dict[str, Any]) -> None:
        if not isinstance(record, dict):
            return
        sample_id = str(record.get("id") or "").strip()
        if not sample_id:
            return
        if any(item.get("id") == sample_id for item in records):
            return
        records.append(record)

    for raw in sample_files or []:
        path = Path(raw)
        content: Optional[Dict[str, Any]] = None
        raw_bytes = None
        try:
            raw_bytes = path.read_bytes()
            parsed = yaml.safe_load(raw_bytes.decode("utf-8"))
            if isinstance(parsed, dict):
                content = parsed
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            content = None
        record = dict(content or {})
        if not record.get("id"):
            record["id"] = path.stem
        record["_livePath"] = str(path.resolve())
        if raw_bytes is not None:
            record["_liveSha256"] = _sha_bytes(raw_bytes)
        add_record(record)

    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        outer = dict(raw)
        live_path = outer.pop("_livePath", None) or outer.pop("livePath", None)
        content = outer.get("content")
        if isinstance(content, dict):
            merged = dict(content)
            for key in ("id", "purpose", "status", "digest", "role"):
                if outer.get(key) is not None:
                    merged.setdefault(key, outer.get(key))
            record = merged
        else:
            record = outer
        if live_path:
            record["_livePath"] = str(Path(str(live_path)).resolve())
        add_record(record)

    for record in records:
        sample_id = str(record["id"])
        live_path = record.pop("_livePath", None)
        live_sha = record.pop("_liveSha256", None)
        if live_sha is None and live_path:
            live_sha = _sha_file(Path(str(live_path)))
        content = {key: value for key, value in record.items()
                   if not str(key).startswith("_")}
        snapshot = _canonical(content).encode("utf-8")
        entry = {
            "role": "sample",
            "path": f"samples/{sample_id}.json",
            "sha256": _sha_bytes(snapshot),
            "bytes": len(snapshot),
            "sampleId": sample_id,
            "purpose": str(content.get("purpose") or ""),
            "status": str(content.get("status") or ""),
            "livePath": str(live_path) if live_path else None,
            "liveSha256": live_sha,
        }
        entries.append(entry)
    return records, entries


def create(root: Any, base: Any, *, kind: str, experiment_id: str = "",
           subjects: Optional[Sequence[Dict[str, Any]]] = None,
           definition: Optional[Dict[str, Any]] = None,
           samples: Optional[Iterable[Dict[str, Any]]] = None,
           sample_files: Optional[Iterable[Any]] = None,
           sealed_purposes: Sequence[str] = SEALED_PURPOSES,
           code_root: Optional[Any] = None) -> Dict[str, Any]:
    """冻结一次评估的条件、评分器源码与样本内容。

    返回的引用可存进运行状态、任务文件或记录；同一引用被 ``check`` 验证。
    """
    root = Path(root).resolve()
    base = Path(base).resolve()
    code_root = Path(code_root or CODE_REPO).resolve()
    kind = str(kind or "").strip()
    if not kind:
        raise BoundaryError("E_BOUNDARY_ARGS", "评估边界需要 kind")
    if not isinstance(definition, dict):
        raise BoundaryError("E_BOUNDARY_ARGS", "评估边界需要 definition 对象")

    record_rows, sample_entries = _sample_entries(samples or [], sample_files or [])
    sample_meta = [
        {key: row.get(key) for key in ("id", "purpose", "status", "digest", "role")}
        for row in record_rows
    ]
    sealed_ids = [
        str(row.get("id")) for row in record_rows
        if str(row.get("purpose") or "") in set(str(item) for item in sealed_purposes)
    ]

    code_files = _collect_code(code_root)
    if not any(rel == "scripts/evolve.py" for rel, _ in code_files):
        raise BoundaryError("E_BOUNDARY_CODE", f"评分器代码根目录缺少 scripts/evolve.py：{code_root}")
    code_tree = _sha_text(_canonical({
        rel: _sha_bytes(data) for rel, data in code_files
    }))
    frozen_definition = copy.deepcopy(definition)
    evaluator_meta = (dict(frozen_definition.get("evaluator") or {})
                      if isinstance(frozen_definition.get("evaluator"), dict) else {})
    evaluator_meta.setdefault("root", str(code_root))
    evaluator_meta.setdefault("treeSha256", code_tree)
    evaluator_meta.setdefault("protocol", _code_protocol(code_files))
    frozen_definition["evaluator"] = evaluator_meta
    files: List[Dict[str, Any]] = []
    code_bytes: Dict[str, bytes] = {}
    for rel, data in code_files:
        code_bytes[rel] = data
        files.append({
            "role": "evaluator",
            "path": f"code/{rel}",
            "sha256": _sha_bytes(data),
            "bytes": len(data),
            "livePath": str((code_root / rel).resolve()),
            "liveSha256": _sha_bytes(data),
        })
    for entry in sample_entries:
        files.append(entry)

    body: Dict[str, Any] = {
        "schema": SCHEMA,
        # 微秒级时间戳让同一份输入的两个边界目录不会撞名。
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "experimentId": str(experiment_id or ""),
        "subjects": [dict(item) for item in subjects or [] if isinstance(item, dict)],
        "definition": frozen_definition,
        "samples": sample_meta,
        "sealed": {"sampleIds": sorted(set(sealed_ids)),
                   "purposes": [str(item) for item in sealed_purposes]},
        "files": files,
        "roots": {"repo": str(root), "base": str(base)},
    }
    boundary_id = _sha_text(_canonical(body))
    path = _boundary_dir(base, boundary_id)
    if path.exists():
        raise BoundaryError("E_BOUNDARY_EXISTS", f"评估边界目录已存在：{path}")
    path.mkdir(parents=True)

    # 先写副本，最后写清单；中途失败不会留下可被当作完整边界的清单。
    for entry in files:
        target = path / entry["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if entry["role"] == "evaluator":
            target.write_bytes(code_bytes[entry["path"].removeprefix("code/")])
        elif entry["role"] == "sample":
            sample_id = entry["sampleId"]
            content = next((row for row in record_rows if str(row.get("id")) == sample_id), {})
            clean = {key: value for key, value in content.items()
                     if not str(key).startswith("_")}
            target.write_text(_canonical(clean), encoding="utf-8")
    manifest = dict(body, id=boundary_id)
    _write_json(path / "manifest.json", manifest)
    _write_json(path / "state.json", {
        "schema": STATE_SCHEMA,
        "boundaryId": boundary_id,
        # Preserve just enough provenance to block delivery if the manifest is lost.
        "links": {"subjects": body["subjects"], "experimentId": body["experimentId"],
                  "definition": {key: frozen_definition[key] for key in
                                 ("proposalId", "proposal_id", "proposal", "proposalRef", "proposal_ref",
                                  "experimentId", "experiment_id", "sourceExperimentId", "source_experiment_id")
                                 if key in frozen_definition}},
        "status": "active",
        "problems": [],
        "sealedUses": [],
        "updatedAt": _now(),
    })
    return {
        "schema": SCHEMA,
        "id": boundary_id,
        "base": str(base),
        "path": str(path),
        "kind": kind,
        "subjects": [dict(item) for item in body["subjects"]],
    }


def _code_protocol(code_files: List[Tuple[str, bytes]]) -> Dict[str, str]:
    wanted = {
        "scripts/evolve.py": "cli",
        "scripts/evolve/decision.py": "decision",
        "scripts/evolve/pilot.py": "pilot",
        "scripts/evolve/stage_runner.py": "stage",
        "scripts/judge_adapter.py": "judge",
    }
    out = {}
    for rel, data in code_files:
        if rel in wanted:
            out[wanted[rel]] = f"sha256:{_sha_bytes(data)}"
    return out


def check(ref: Any, *, base: Any = None, compare_live: bool = True,
          root: Any = None) -> Dict[str, Any]:
    """核对受保护副本、清单完整性与线上文件；不改状态。"""
    try:
        path, manifest = _resolve(ref, base)
    except BoundaryError as exc:
        return {"ok": False, "problems": [{"code": "boundary_unreadable",
                                           "detail": exc.message}], "manifest": None}
    problems: List[Dict[str, Any]] = []
    if manifest is None:
        return {"ok": False, "problems": [{"code": "manifest_missing",
                                           "detail": f"清单缺失或不是对象：{path / 'manifest.json'}"}],
                "manifest": None}
    expected_id = _sha_text(_canonical(_manifest_body(manifest)))
    if manifest.get("id") != expected_id:
        problems.append({"code": "manifest_changed",
                         "detail": "清单内容与边界 id 不一致"})
    if path.name != str(manifest.get("id") or ""):
        problems.append({"code": "boundary_path_changed",
                         "detail": "边界目录名与清单 id 不一致"})
    for entry in manifest.get("files") or []:
        if not isinstance(entry, dict):
            continue
        target = path / str(entry.get("path") or "")
        try:
            data = target.read_bytes()
        except OSError:
            problems.append({"code": "frozen_file_missing",
                             "detail": str(entry.get("path") or "")})
            continue
        if _sha_bytes(data) != entry.get("sha256"):
            problems.append({"code": "frozen_file_changed",
                             "detail": str(entry.get("path") or "")})
        if not compare_live:
            continue
        live_path = entry.get("livePath")
        if entry.get("role") == "evaluator":
            live = Path(str(live_path)) if live_path else None
            if live is None or not live.is_file():
                problems.append({"code": "evaluator_missing",
                                 "detail": str(entry.get("livePath") or entry.get("path"))})
            elif _sha_file(live) != entry.get("liveSha256"):
                problems.append({"code": "evaluator_changed",
                                 "detail": str(live_path)})
        elif entry.get("role") == "sample":
            live_sha = entry.get("liveSha256")
            if live_sha and live_path:
                live = Path(str(live_path))
                if not live.is_file() or _sha_file(live) != live_sha:
                    problems.append({"code": "sample_changed",
                                     "detail": str(live_path)})
    state = _read_json(path / "state.json")
    status = (state or {}).get("status") if isinstance(state, dict) else None
    return {"ok": not problems, "problems": problems, "manifest": manifest,
            "path": str(path), "status": status or "unknown"}


def state(ref: Any, *, base: Any = None) -> Dict[str, Any]:
    path, _manifest = _resolve(ref, base)
    data = _read_json(path / "state.json")
    if not isinstance(data, dict):
        return {"schema": STATE_SCHEMA, "status": "unknown", "problems": [],
                "sealedUses": [], "path": str(path)}
    data.setdefault("schema", STATE_SCHEMA)
    data.setdefault("problems", [])
    data.setdefault("sealedUses", [])
    return data


def _write_state(path: Path, data: Dict[str, Any]) -> None:
    data["updatedAt"] = _now()
    _write_json(path / "state.json", data)


def record_problem(ref: Any, *,
                   code: str, message: str,
                   evidence: Optional[Dict[str, Any]] = None,
                   quarantine: bool = False,
                   base: Any = None) -> Dict[str, Any]:
    """把边界标为不可信（或隔离），并保留问题与可选证据。"""
    path, manifest = _resolve(ref, base)
    if manifest is None:
        raise BoundaryError("E_BOUNDARY_MISSING", f"找不到评估边界清单：{path}")
    data = state({"path": str(path)})
    problem = {"code": str(code), "message": str(message), "at": _now()}
    if not any(item.get("code") == problem["code"] and item.get("message") == problem["message"]
               for item in data.get("problems") or []):
        data["problems"] = list(data.get("problems") or []) + [problem]
    if quarantine:
        data["status"] = "quarantined"
        if evidence is not None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            qdir = path / "quarantine"
            qdir.mkdir(parents=True, exist_ok=True)
            qpath = qdir / f"{stamp}-{str(code).replace('/', '_')}.json"
            _write_json(qpath, {"code": code, "message": message,
                                "at": problem["at"], "evidence": evidence})
            data.setdefault("quarantine", []).append(str(qpath.relative_to(path)))
    else:
        data["status"] = "untrusted"
    _write_state(path, data)
    return data


def invalidate(ref: Any, *, code: str = "E_EVAL_INTEGRITY", message: str = "",
               evidence: Optional[Dict[str, Any]] = None, base: Any = None) -> Dict[str, Any]:
    return record_problem(ref, code=code, message=message, evidence=evidence,
                          quarantine=False, base=base)


def quarantine(ref: Any, *, code: str = "E_EVAL_QUARANTINE", message: str = "",
               evidence: Optional[Dict[str, Any]] = None, base: Any = None) -> Dict[str, Any]:
    return record_problem(ref, code=code, message=message, evidence=evidence,
                          quarantine=True, base=base)


def ensure(ref: Any, *, base: Any = None, compare_live: bool = True,
           root: Any = None) -> Dict[str, Any]:
    """核对边界；任何不一致都会落成不可信状态并抛出 ``BoundaryError``。"""
    report = check(ref, base=base, compare_live=compare_live, root=root)
    if not report.get("ok"):
        detail = "; ".join(f"{item.get('code')}: {item.get('detail')}"
                           for item in report.get("problems") or [])
        path = report.get("path")
        if path:
            invalidate({"path": path}, code="E_EVAL_INTEGRITY",
                       message="评估边界校验失败：" + detail)
        raise BoundaryError("E_EVAL_INTEGRITY", "评估边界校验失败：" + detail)
    status = state(ref, base=base)
    if status.get("boundaryId") != report["manifest"]["id"]:
        raise BoundaryError("E_EVAL_INTEGRITY", "边界状态缺失或标识与清单不一致")
    if status.get("status") != "active":
        problems = "; ".join(
            f"{item.get('code')}: {item.get('message', '')}"
            for item in status.get("problems") or [])
        raise BoundaryError("E_EVAL_INTEGRITY",
                            f"评估边界状态为 {status.get('status')}：{problems or '已不可信'}")
    return report


def sealed_ids(ref: Any, base: Any = None) -> List[str]:
    _path, manifest = _resolve(ref, base)
    if manifest is None:
        return []
    sealed = manifest.get("sealed") if isinstance(manifest.get("sealed"), dict) else {}
    ids = sealed.get("sampleIds")
    return [str(item) for item in ids] if isinstance(ids, list) else []


def sealed_purposes(ref: Any, base: Any = None) -> List[str]:
    _path, manifest = _resolve(ref, base)
    if manifest is None:
        return []
    sealed = manifest.get("sealed") if isinstance(manifest.get("sealed"), dict) else {}
    values = sealed.get("purposes")
    return [str(item) for item in values] if isinstance(values, list) else []


def sample_expected(ref: Any, sample_id: str, base: Any = None) -> Any:
    """读取冻结样本的 expected；找不到返回 ``None``，不默认构造答案。"""
    path, manifest = _resolve(ref, base)
    if manifest is None:
        return None
    entry = next((item for item in manifest.get("files") or []
                  if isinstance(item, dict) and item.get("role") == "sample"
                  and str(item.get("sampleId")) == str(sample_id)), None)
    if entry is None:
        return None
    try:
        data = json.loads((path / str(entry["path"])).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("expected") if isinstance(data, dict) else None


def frozen_script(ref: Any, rel: str, base: Any = None) -> Optional[Path]:
    """受保护副本中的脚本路径；不存在返回 ``None``，调用方不得回退到未校验路径。"""
    path, manifest = _resolve(ref, base)
    if manifest is None:
        return None
    rel = str(rel).replace("\\", "/")
    entry = next((item for item in manifest.get("files") or []
                  if isinstance(item, dict) and item.get("role") == "evaluator"
                  and str(item.get("path")) == "code/" + rel), None)
    if entry is None:
        return None
    target = path / entry["path"]
    return target if target.is_file() else None


def run_protected(ref: Any, script: str, argv: Sequence[str], *,
                  base: Any = None, cwd: Any = None, env: Optional[Dict[str, str]] = None,
                  timeout: float = 600.0) -> subprocess.CompletedProcess:
    """用受保护副本运行评估脚本。脚本与依赖来自边界快照，不使用工作区里的同名文件。"""
    target = frozen_script(ref, script, base)
    if target is None:
        raise BoundaryError("E_EVAL_INTEGRITY", f"边界缺少评分脚本：{script}")
    ensure(ref, base=base, compare_live=True)
    child_env = dict(os.environ if env is None else env)
    # 冻结副本的 sys.path 自带 scripts 目录；不把工作区脚本目录注入子进程。
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    child_env.setdefault("PYTHONUTF8", "1")
    return subprocess.run([sys.executable, str(target), *argv], cwd=str(cwd) if cwd else None,
                          env=child_env, timeout=timeout, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=False)


def record_sealed_use(ref: Any, *, candidate: str = "", experiment: str = "",
                      at: str = "", base: Any = None) -> Dict[str, Any]:
    path, manifest = _resolve(ref, base)
    if manifest is None:
        raise BoundaryError("E_BOUNDARY_MISSING", f"找不到评估边界清单：{path}")
    data = state({"path": str(path)})
    uses = list(data.get("sealedUses") or [])
    entry = {"at": at or _now(), "candidate": str(candidate or ""),
             "experiment": str(experiment or ""), "uses": len(uses) + 1}
    uses.append(entry)
    data["sealedUses"] = uses
    _write_state(path, data)
    return {"uses": len(uses), "entry": entry, "sealedSamples": sealed_ids({"path": str(path)})}


def summary(ref: Any, *, base: Any = None, verify: bool = False,
            compare_live: bool = True) -> Dict[str, Any]:
    path, manifest = _resolve(ref, base)
    if manifest is None:
        return {"schema": SCHEMA, "id": "", "status": "missing", "trusted": False,
                "problems": [{"code": "manifest_missing", "message": "边界清单不可读"}],
                "sealedSamples": [], "path": str(path)}
    data = state({"path": str(path)})
    problems = list(data.get("problems") or [])
    trusted = data.get("status") == "active" and not problems
    if verify:
        report = check(ref, base=base, compare_live=compare_live)
        if not report.get("ok"):
            issues = [{"code": item.get("code"), "message": item.get("detail")}
                      for item in report.get("problems") or []]
            if trusted:
                invalidate({"path": str(path)}, code="E_EVAL_INTEGRITY",
                           message="评估边界校验失败", evidence={"problems": issues})
            problems = problems + [item for item in issues
                                   if item not in problems]
            trusted = False
    definition = manifest.get("definition") if isinstance(manifest.get("definition"), dict) else {}
    evaluator = definition.get("evaluator") if isinstance(definition.get("evaluator"), dict) else {}
    return {
        "schema": SCHEMA,
        "id": str(manifest.get("id") or ""),
        "kind": str(manifest.get("kind") or ""),
        "experimentId": str(manifest.get("experimentId") or ""),
        "status": str(data.get("status") or "unknown"),
        "trusted": bool(trusted),
        "problems": problems,
        "sealedSamples": sealed_ids({"path": str(path)}),
        "sealedUses": len(data.get("sealedUses") or []),
        "evaluator": {"treeSha256": evaluator.get("treeSha256", ""),
                      "protocol": evaluator.get("protocol", {})},
        "subjects": list(manifest.get("subjects") or []),
        "createdAt": str(manifest.get("createdAt") or ""),
        "path": str(path),
    }


def _proposal_ids(proposal: Any) -> Tuple[str, Dict[str, Any]]:
    if proposal is None:
        return "", {}
    proposal_id = str(getattr(proposal, "id", "") or "")
    artifact = getattr(proposal, "artifact", None)
    reference: Dict[str, Any] = {}
    if proposal_id:
        reference["id"] = proposal_id
    if isinstance(artifact, dict):
        for key, name in (("base_rev", "base_rev"), ("sha256", "patch_sha256")):
            if artifact.get(key):
                reference[name] = str(artifact[key])
    return proposal_id, reference


def _subject_matches(manifest: Dict[str, Any], proposal_id: str,
                     proposal_ref: Dict[str, Any], experiment_ids: Iterable[str]) -> bool:
    experiment_ids = {str(item) for item in experiment_ids if item}
    if str(manifest.get("experimentId") or "") in experiment_ids:
        return True
    definition = manifest.get("definition") if isinstance(manifest.get("definition"), dict) else {}
    if proposal_id:
        for key in ("proposalId", "proposal_id", "proposal"):
            if str(definition.get(key) or "") == proposal_id:
                return True
        ref = definition.get("proposalRef") or definition.get("proposal_ref")
        if isinstance(ref, dict) and str(ref.get("id") or "") == proposal_id:
            return True
        if proposal_ref:
            if (isinstance(ref, dict)
                    and all(str(ref.get(k) or "") == str(v)
                            for k, v in proposal_ref.items())):
                return True
    for subject in manifest.get("subjects") or []:
        if not isinstance(subject, dict):
            continue
        kind = str(subject.get("kind") or "")
        if kind == "proposal":
            if proposal_id and str(subject.get("id") or "") == proposal_id:
                return True
            if proposal_ref and all(str(subject.get(k) or "") == str(v)
                                    for k, v in proposal_ref.items()):
                return True
        elif kind == "experiment":
            if str(subject.get("id") or "") in experiment_ids:
                return True
        elif kind == "proposal_ref":
            if proposal_ref and all(str(subject.get(k) or "") == str(v)
                                    for k, v in proposal_ref.items()):
                return True
        elif kind == "candidate":
            # 固定候选由补丁摘要识别；同一补丁的提案继承该次评估的不可信状态。
            if (proposal_ref and subject.get("patch_sha256")
                    and str(subject.get("patch_sha256")) == str(proposal_ref.get("patch_sha256"))
                    and (not subject.get("base_rev")
                         or not proposal_ref.get("base_rev")
                         or str(subject.get("base_rev")) == str(proposal_ref.get("base_rev")))):
                return True
    for key in ("experimentId", "experiment_id", "sourceExperimentId", "source_experiment_id"):
        if str(definition.get(key) or "") in experiment_ids:
            return True
    return False


def _proposal_related_experiments(base: Path, proposal_id: str,
                                  proposal_ref: Dict[str, Any]) -> List[str]:
    ids: List[str] = []
    try:
        from .store import open_store
        rows = open_store(base).read("experiment")
    except Exception:
        rows = []
    for row in rows:
        if str(row.get("proposal_id") or "") != proposal_id:
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        proposal = data.get("proposal") if isinstance(data.get("proposal"), dict) else {}
        reference = proposal.get("artifact") if isinstance(proposal.get("artifact"), dict) else None
        if proposal_ref and reference:
            if any(str(reference.get(src_key) or "") != str(value)
                   for src_key, value in (("base_rev", proposal_ref.get("base_rev")),
                                          ("sha256", proposal_ref.get("patch_sha256")))
                   if value):
                continue
        for value in (row.get("experiment_id"),
                      (data.get("source_experiment") or {}).get("experiment_id")
                      if isinstance(data.get("source_experiment"), dict) else None,
                      (proposal.get("source") or {}).get("experiment_id")
                      if isinstance(proposal.get("source"), dict) else None,
                      data.get("source_experiment_id")):
            if value:
                ids.append(str(value))
    return list(dict.fromkeys(ids))


def delivery_blockers(base: Any, proposal: Any = None, *,
                      proposal_id: str = "", proposal_ref: Optional[Dict[str, Any]] = None,
                      experiment_ids: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """列出与提案/实验关联且已不可信或已隔离的评估边界。"""
    base = Path(base)
    pid, ref = _proposal_ids(proposal)
    if not pid:
        pid = str(proposal_id or "")
    if proposal_ref:
        ref = dict(proposal_ref)
    experiments = {str(item) for item in experiment_ids if item}
    if proposal is not None:
        source = getattr(proposal, "source", None)
        if isinstance(source, dict) and source.get("experiment_id"):
            experiments.add(str(source["experiment_id"]))
    if pid:
        experiments.update(_proposal_related_experiments(base, pid, ref))
    blockers: List[Dict[str, Any]] = []
    directory = base / DIR_NAME
    if not directory.is_dir():
        return blockers
    for child in sorted(directory.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        manifest = _read_json(child / "manifest.json")
        data = _read_json(child / "state.json")
        data = data if isinstance(data, dict) else {}
        links = data.get("links")
        if not any(isinstance(source, dict) and _subject_matches(source, pid, ref, experiments)
                   for source in (manifest, links)):
            continue
        if not isinstance(manifest, dict) or data.get("boundaryId") != child.name:
            blockers.append({"boundaryId": child.name, "path": str(child),
                             "status": "untrusted", "code": "E_EVAL_INTEGRITY",
                             "message": "评估清单缺失或状态标识不符，结果不可用于交付",
                             "problems": []})
            continue
        status = str(data.get("status") or "unknown")
        if status not in ("active",):
            blockers.append({
                "boundaryId": str(manifest.get("id") or child.name),
                "path": str(child),
                "status": status,
                "code": "E_EVAL_UNTRUSTED",
                "message": "评估边界状态为 {}，结果不可用于交付：{}".format(
                    status,
                    "; ".join(f"{item.get('code')}: {item.get('message', '')}"
                              for item in data.get("problems") or []) or "评估边界已不可信"),
                "problems": list(data.get("problems") or []),
            })
            continue
        report = check({"path": str(child)}, compare_live=False)
        if not report.get("ok"):
            detail = "; ".join(f"{item.get('code')}: {item.get('detail')}"
                               for item in report.get("problems") or [])
            invalidate({"path": str(child)}, code="E_EVAL_INTEGRITY",
                       message="评估边界校验失败：" + detail)
            blockers.append({
                "boundaryId": str(manifest.get("id") or child.name),
                "path": str(child),
                "status": "untrusted",
                "code": "E_EVAL_INTEGRITY",
                "message": "评估边界校验失败：" + detail,
                "problems": report.get("problems") or [],
            })
    return blockers


def delivery_error(base: Any, proposal: Any = None, *,
                   proposal_id: str = "", proposal_ref: Optional[Dict[str, Any]] = None,
                   experiment_ids: Iterable[str] = ()) -> Optional[str]:
    blockers = delivery_blockers(base, proposal, proposal_id=proposal_id,
                                proposal_ref=proposal_ref,
                                experiment_ids=experiment_ids)
    if not blockers:
        return None
    return "评估完整性受损，不能交付：" + "；".join(
        f"{item['boundaryId'][:12]} {item['message']}" for item in blockers)


__all__ = [
    "SCHEMA", "STATE_SCHEMA", "DIR_NAME", "SEALED_PURPOSES",
    "SEALED_SEARCH_PURPOSES", "BoundaryError", "create",
    "check", "ensure", "state", "invalidate", "quarantine", "record_problem",
    "sealed_ids", "sealed_purposes", "sample_expected", "frozen_script",
    "run_protected", "record_sealed_use", "summary", "delivery_blockers",
    "delivery_error",
]
