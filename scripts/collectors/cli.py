#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""客户现场采集器的只读清单与打包入口。

用法：
  python3 scripts/collectors/cli.py list [--json]
  python3 scripts/collectors/cli.py show <name> [--json]
  python3 scripts/collectors/cli.py bundle <name> [<name> ...] --out-dir <新目录> [--context <brief.json>] [--zip]

这里不执行任何采集，也不访问网络：`bundle` 只把脚本、依赖和说明复制到一个新目录，
需要时再压成单个 ZIP，由工程师交给客户在现场运行。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

from registry import COLLECTORS, UPSTREAM_COMMIT_FULL, UPSTREAM_URL, find, names  # noqa: E402

SCHEMA_VERSION = 1
PACKAGE_SCHEMA_VERSION = 3
AUDIT_SCHEMA_VERSION = 1
AUDIT_FILE = "collector-audit.json"

CONTEXT_REQUIRED = {
    "purpose": "本次采集目的",
    "hypothesis": "待验证的诊断假设",
    "evidence_gap": "当前缺失的证据",
    "target": "目标机器或环境",
}
CONTEXT_OPTIONAL_TEXT = ("environment", "time_window")
DECISIONS = {"recommended", "skipped", "deferred", "needs_confirmation"}
RESERVED_PACKAGE_PATHS = {"README.md", "collector.json", AUDIT_FILE}


def force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO)).replace("\\", "/")


def _source(item: dict, file_entry: dict) -> Path:
    return REPO / file_entry["source"]


def _entry_source(item: dict) -> Path | None:
    entry = item.get("entry")
    if not entry:
        return None
    for file_entry in item["files"]:
        if file_entry["target"] == entry:
            return REPO / file_entry["source"]
    return None


def _command(item: dict, script: str) -> str | None:
    template = item.get("command")
    return template.format(script=script) if template else None


def _payload(item: dict) -> dict:
    entry_source = _entry_source(item)
    entry_target = item.get("entry")
    files = []
    for file_entry in item["files"]:
        source = _source(item, file_entry)
        files.append(
            {
                "source": file_entry["source"],
                "source_absolute": str(source),
                "target": file_entry["target"],
                "exists": source.is_file(),
            }
        )
    source_command = None
    bundle_command = None
    if entry_source is not None and entry_target:
        source_command = _command(item, _rel(entry_source))
        bundle_command = _command(item, entry_target)
    installed = all(file_entry["exists"] for file_entry in files)
    return {
        "name": item["name"],
        "title": item["title"],
        "kind": item["kind"],
        "purpose": item["purpose"],
        "entry": entry_target,
        "entry_source": _rel(entry_source) if entry_source else None,
        "source_command": source_command,
        "bundle_command": bundle_command,
        "environments": item["environments"],
        "privilege": item["privilege"],
        "impact": item["impact"],
        "duration": item["duration"],
        "disk": item.get("disk", ""),
        "cost": item.get("cost", "low"),
        "approval_required": bool(item.get("approval_required", False)),
        "needs_context": item.get("cost") == "high" or bool(item.get("approval_required", False)),
        "requires": item.get("requires") or [],
        "outputs": item["outputs"],
        "sensitive": item["sensitive"],
        "consumer": item.get("consumer"),
        "verification": item["verification"],
        "steps": item.get("steps") or [],
        "notes": item.get("notes") or [],
        "files": files,
        "installed": installed,
        "customer_instructions": _readme(item) if installed else None,
    }


def cmd_list(args: argparse.Namespace) -> int:
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "name": item["name"],
                        "title": item["title"],
                        "kind": item["kind"],
                        "purpose": item["purpose"],
                        "cost": item.get("cost", "low"),
                        "approval_required": bool(item.get("approval_required", False)),
                        "outputs": item["outputs"],
                        "consumer": item.get("consumer"),
                    }
                    for item in COLLECTORS
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    print(f"{'name':<20} {'kind':<8} {'cost':<7} 用途")
    for item in COLLECTORS:
        purpose = item["purpose"]
        if len(purpose) > 50:
            purpose = purpose[:50] + "…"
        print(f"{item['name']:<20} {item['kind']:<8} {item.get('cost', 'low'):<7} {purpose}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    item = find(args.name)
    if item is None:
        print(f"未知采集器：{args.name}；可用：{', '.join(x['name'] for x in COLLECTORS)}", file=sys.stderr)
        return 2
    payload = _payload(item)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload["installed"] else 1

    print(f"采集器：{payload['name']}（{payload['title']}）")
    print(f"类型：{'脚本' if payload['kind'] == 'script' else '人工操作'}")
    print(f"用途：{payload['purpose']}")
    print("适用环境：")
    for value in payload["environments"]:
        print(f"  - {value}")
    print(f"权限：{payload['privilege']}")
    print(f"运行影响：{payload['impact']}")
    print(f"预计耗时：{payload['duration']}")
    if payload["disk"]:
        print(f"磁盘开销：{payload['disk']}")
    print(f"成本等级：{payload['cost']}；需工程师审核：{'是' if payload['approval_required'] else '否'}")
    if payload["requires"]:
        print(f"上下文必填：{', '.join(payload['requires'])}")
    if payload["installed"] and payload["bundle_command"] and payload["needs_context"]:
        print(
            "高成本采集：清单里不直接给可执行命令；用 bundle --context <brief.json> --zip "
            "生成交付包，并完成工程师审核。命令模板："
        )
        print(f"  {payload['bundle_command']}")
    elif payload["installed"] and payload["bundle_command"]:
        print(f"客户执行命令（在收到的文件目录内）：{payload['bundle_command']}")
    if payload["installed"] and payload["steps"]:
        print("执行步骤：")
        for index, step in enumerate(payload["steps"], 1):
            print(f"  {index}. {step}")
    print("脚本文件：" if payload["kind"] == "script" else "交付文件：")
    for file_entry in payload["files"]:
        mark = "" if file_entry["exists"] else "（缺失）"
        print(f"  - {file_entry['target']} ← {file_entry['source_absolute']}{mark}")
    print("客户需要返回：")
    for value in payload["outputs"]:
        print(f"  - {value}")
    if payload["consumer"]:
        print(f"内部分析入口：python3 scripts/analyzers/cli.py run {payload['consumer']}"
              ' --inputs "<回传材料绝对路径>"')
    else:
        print("采集后交给：无自动适配器；由诊断 agent 直接读 JSON 证据")
    print(f"回传后验证：{payload['verification']}")
    print(f"敏感信息：{payload['sensitive']}")
    if payload["notes"]:
        print("注意：")
        for value in payload["notes"]:
            print(f"  - {value}")
    return 0 if payload["installed"] else 1


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _readme(item: dict) -> str:
    lines = [
        f"# {item['title']}",
        "",
        "交付校验：`collector.json` 记录文件 SHA-256 与来源，不需要修改。",
        "",
        "## 用途",
        "",
        item["purpose"],
        "",
        "## 适用环境",
        "",
    ]
    lines += [f"- {value}" for value in item["environments"]]
    lines += [
        "",
        "## 权限",
        "",
        item["privilege"],
        "",
        "## 运行影响",
        "",
        item["impact"],
        "",
        f"预计耗时：{item['duration']}",
        "",
    ]
    if item.get("disk"):
        lines += [f"磁盘开销：{item['disk']}", ""]
    lines += ["## 附件", ""]
    lines += [f"- `{entry['target']}`" for entry in item["files"]]
    lines += [""]
    if item["kind"] == "script":
        lines += [
            "## 执行命令", "",
            "把附件放在一个新的可写目录，保留上面列出的子目录。进入该目录后运行命令。",
            "", "```bash", _command(item, item["entry"]), "```", "",
            "命令生成的文件保存在当前目录。", "",
        ]
    else:
        lines += ["## 执行步骤", ""]
        lines += [f"{index}. {step}" for index, step in enumerate(item.get("steps") or [], 1)]
        lines += [""]
    lines += ["## 客户需要返回", ""]
    lines += [f"- {value}" for value in item["outputs"]]
    lines += [
        "",
        "请把上述结果发给请求采集的工程师，并注明执行节点、采集时间和时区。"
        "有文件未生成时，请一并发回报错或终端输出。",
        "",
        "## 敏感信息",
        "",
        item["sensitive"],
        "",
    ]
    if item.get("notes"):
        lines += ["## 注意", ""]
        lines += [f"- {value}" for value in item["notes"]]
        lines += [""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 上下文相关的 ZIP 采集包
# ---------------------------------------------------------------------------


def _norm_rel(value: str) -> str:
    value = value.replace("\\", "/")
    if not value or value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ValueError(f"包内路径必须是相对路径：{value}")
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"包内路径不能为空或包含 ..：{value}")
    return PurePosixPath(*parts).as_posix()


def _write_text(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _load_context(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(f"读不到上下文文件 {path}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"上下文文件不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("上下文文件顶层必须是 JSON 对象")
    return data


def _context_value(context: dict, name: str, key: str):
    params = context.get("params")
    if isinstance(params, dict):
        per_collector = params.get(name)
        if isinstance(per_collector, dict) and per_collector.get(key) not in (None, ""):
            return per_collector[key]
    if key == "justification":
        value = (context.get("justifications") or {}).get(name)
    elif key == "approval":
        value = (context.get("approvals") or {}).get(name)
        if value in (None, ""):
            value = context.get("approval")
    else:
        value = None
    if value not in (None, ""):
        return value
    return context.get(key)


def _decision_for(context: dict, name: str) -> dict | None:
    for decision in context.get("decisions") or []:
        if decision.get("collector") == name:
            return decision
    return None


def _validate_context(context: dict) -> None:
    for key, label in CONTEXT_REQUIRED.items():
        value = context.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"上下文缺必填字段 {key}（{label}）")
    for key in CONTEXT_OPTIONAL_TEXT:
        value = context.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"上下文字段 {key} 必须是字符串")
    for key in ("justification", "approval"):
        value = context.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"上下文字段 {key} 必须是非空字符串")
    existing = context.get("existing_evidence")
    if existing is not None and (
        not isinstance(existing, list) or any(not isinstance(item, str) for item in existing)
    ):
        raise ValueError("existing_evidence 必须是字符串列表")
    already = context.get("already_collected")
    if already is not None and (
        not isinstance(already, list) or any(not isinstance(item, str) for item in already)
    ):
        raise ValueError("already_collected 必须是字符串列表")
    known = set(names())
    for name in already or []:
        if name not in known:
            raise ValueError(f"already_collected 含未知采集器：{name}")
    decisions = context.get("decisions")
    if decisions is not None:
        if not isinstance(decisions, list):
            raise ValueError("decisions 必须是列表")
        seen_decisions: set[str] = set()
        for index, decision in enumerate(decisions, 1):
            if not isinstance(decision, dict):
                raise ValueError(f"decisions 第 {index} 项必须是对象")
            name = decision.get("collector")
            if name not in known:
                raise ValueError(f"decisions 第 {index} 项含未知采集器：{name}")
            if name in seen_decisions:
                raise ValueError(f"decisions 里 {name} 出现多次；每个采集器只写一条决策")
            seen_decisions.add(name)
            value = decision.get("decision")
            if value not in DECISIONS:
                raise ValueError(f"decisions 第 {index} 项的 decision 必须是 {'/'.join(sorted(DECISIONS))}")
            if value in {"skipped", "deferred", "needs_confirmation"} and not str(
                decision.get("reason") or ""
            ).strip():
                raise ValueError(f"decisions 第 {index} 项（{name}，{value}）必须写 reason")
    for field in ("params", "justifications", "approvals"):
        if field in context and not isinstance(context[field], dict):
            raise ValueError(f"上下文字段 {field} 必须是对象")
    for name, values in (context.get("params") or {}).items():
        if name not in known:
            raise ValueError(f"params 含未知采集器：{name}")
        if not isinstance(values, dict):
            raise ValueError(f"params.{name} 必须是对象")
        for key in ("justification", "approval"):
            value = values.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"params.{name}.{key} 必须是非空字符串")
    for field in ("justifications", "approvals"):
        for name, value in (context.get(field) or {}).items():
            if name not in known:
                raise ValueError(f"{field} 含未知采集器：{name}")
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field}.{name} 必须是非空字符串")


def _missing_conditions(item: dict, context: dict, name: str, decision: dict | None) -> list[str]:
    missing: list[str] = []

    def add(label: str) -> None:
        if label not in missing:
            missing.append(label)

    labels = item.get("require_labels") or {}
    for key in item.get("requires") or []:
        if _context_value(context, name, key) in (None, ""):
            add(labels.get(key, key))
    if item.get("cost") == "high":
        if _context_value(context, name, "justification") in (None, ""):
            add("必要性说明（为什么必须采这项证据）")
        if _context_value(context, name, "approval") in (None, ""):
            add("工程师授权（采集窗口与业务影响已确认）")
    if decision and decision.get("decision") == "needs_confirmation":
        add(f"待确认：{decision.get('reason')}")
    return missing


def _command_for(item: dict, entry_path: str | None, context: dict, name: str) -> tuple[str | None, list[str]]:
    template = item.get("command")
    if not template or not entry_path:
        return None, []
    command = template.format(script=entry_path)
    labels = item.get("require_labels") or {}
    missing: list[str] = []
    for placeholder, key in (item.get("placeholders") or {}).items():
        value = _context_value(context, name, key)
        if value in (None, ""):
            missing.append(labels.get(key, f"命令参数 {placeholder}"))
        else:
            command = command.replace(placeholder, str(value))
    leftover = re.findall(r"<[^<>\s]+>", command)
    for value in leftover:
        missing.append(f"命令参数 {value}")
    if leftover:
        return None, missing
    return command, missing


def _exclusion_reason(context: dict, name: str, decision: dict | None) -> str | None:
    if name in (context.get("already_collected") or []):
        return "已有材料覆盖该采集器的输出，不重复采集"
    if decision and decision.get("decision") in {"skipped", "deferred"}:
        label = "跳过" if decision["decision"] == "skipped" else "延迟"
        return f"{label}：{decision.get('reason')}"
    return None


def _context_manifest(context: dict) -> dict:
    kept = {}
    for key in (
        "purpose",
        "hypothesis",
        "evidence_gap",
        "target",
        "environment",
        "time_window",
        "existing_evidence",
    ):
        value = context.get(key)
        if value not in (None, "", []):
            kept[key] = value
    return kept


def _package_entry_path(item: dict, multi: bool) -> str | None:
    entry = item.get("entry")
    if not entry:
        return None
    return f"collectors/{item['name']}/{entry}" if multi else entry


def _package_readme(context: dict, included: list[dict], excluded: list[dict]) -> str:
    lines = [
        "# 客户现场采集包",
        "",
        "本包用于在客户现场补齐诊断缺少的证据。采集由客户执行，文件由请求采集的工程师转交。",
        "本包不执行采集、不联网、不上传数据。`collector.json` 是交付校验清单，供工程师核对，不需要客户修改。",
        "",
        "包含的采集器："
        + "、".join(f"`{entry['item']['name']}`" for entry in included)
        + "。",
        "",
        "## 1. 本次采集目的",
        "",
        context["purpose"].strip(),
        "",
        "## 2. 待验证的诊断假设",
        "",
        context["hypothesis"].strip(),
        "",
        "## 3. 当前缺失的证据",
        "",
        context["evidence_gap"].strip(),
        "",
        "## 4. 已有材料与不重复采集",
        "",
    ]
    existing = context.get("existing_evidence") or []
    if existing:
        lines += [f"- {value}" for value in existing]
    else:
        lines.append("- 未提供已有材料清单。")
    if excluded:
        lines += ["", "已排除的采集项："]
        lines += [f"- `{entry['collector']}`：{entry['reason']}" for entry in excluded]
    included_names = {entry["item"]["name"] for entry in included}
    excluded_names = {entry["collector"] for entry in excluded}
    other_decisions = [
        decision
        for decision in (context.get("decisions") or [])
        if decision.get("collector") not in included_names
        and decision.get("collector") not in excluded_names
        and decision.get("decision") in {"skipped", "deferred", "needs_confirmation"}
    ]
    if other_decisions:
        lines += ["", "本轮未采集的项："]
        for decision in other_decisions:
            label = {"skipped": "跳过", "deferred": "延迟", "needs_confirmation": "待确认"}.get(
                decision.get("decision"), decision.get("decision")
            )
            lines += [f"- `{decision['collector']}`：{label}，{decision.get('reason')}"]
    lines += ["", "## 5. 执行位置", ""]
    lines += [f"- 目标机器：{context['target'].strip()}"]
    environment = context.get("environment")
    lines.append(
        f"- 环境：{environment.strip() if isinstance(environment, str) and environment.strip() else '见各采集器的适用环境'}"
    )
    window = context.get("time_window")
    lines.append(
        f"- 时间窗：{window.strip() if isinstance(window, str) and window.strip() else '未限定，按各采集器说明确定'}"
    )
    lines += ["", "## 6. 采集项与命令", ""]
    for index, entry in enumerate(included, 1):
        item = entry["item"]
        lines += [f"### 6.{index} `{item['name']}`：{item['title']}", ""]
        lines += [f"状态：{'可执行' if entry['status'] == 'ready' else '待确认'}", ""]
        lines += [f"用途：{item['purpose']}", ""]
        lines += ["包内文件：", ""]
        for file_entry in entry["files"]:
            role = "入口" if file_entry["path"] == entry["entry_path"] else "依赖"
            if item["kind"] == "manual":
                role = "说明"
            lines += [f"- `{file_entry['path']}`（{role}）"]
        lines += [""]
        if entry["status"] == "needs_confirmation":
            lines += ["当前不要执行。待补齐以下条件：", ""]
            lines += [f"- {value}" for value in entry["missing"]]
            lines += ["", "补齐后由请求采集的工程师重新生成采集包，再按新包执行。", ""]
        elif item["kind"] == "script":
            lines += ["在解压后的包根目录执行：", "", "```bash", entry["command"], "```", ""]
            lines += ["命令生成的文件保存在当前目录。", ""]
        else:
            lines += ["按以下步骤操作：", ""]
            lines += [f"{step_index}. {step}" for step_index, step in enumerate(item.get("steps") or [], 1)]
            lines += [""]
        if item.get("notes"):
            lines += ["参数与操作说明：", ""]
            lines += [f"- {value}" for value in item["notes"]]
            lines += [""]
        lines += ["适用环境：", ""]
        lines += [f"- {value}" for value in item["environments"]]
        lines += [""]
    lines += ["## 7. 权限与依赖", ""]
    for entry in included:
        item = entry["item"]
        lines += [f"### `{item['name']}`", ""]
        lines += [f"- 权限：{item['privilege']}"]
        lines += [f"- 依赖：{'；'.join(item['environments'])}"]
        lines += [""]
    lines += ["## 8. 预计耗时、磁盘开销与业务影响", ""]
    for entry in included:
        item = entry["item"]
        lines += [f"### `{item['name']}`", ""]
        lines += [f"- 预计耗时：{item['duration']}"]
        lines += [f"- 磁盘开销：{item.get('disk') or '见采集器说明'}"]
        lines += [f"- 业务影响：{item['impact']}"]
        lines += [""]
    lines += ["## 9. 需要返回的文件", ""]
    for entry in included:
        item = entry["item"]
        lines += [f"### `{item['name']}`", ""]
        lines += [f"- {value}" for value in item["outputs"]]
        lines += [""]
    lines += ["请把上述结果发给请求采集的工程师，并注明执行节点、采集时间和时区。", ""]
    lines += [
        "## 10. 采集失败时",
        "",
        "- 命令报错：保留完整终端输出、退出码和执行时间，一并回传。",
        "- 文件未生成：说明执行到哪一步、报错原文；不要用其他时间窗的数据顶替。",
        "- 权限不足：按客户现场审批流程补权限，不绕过权限限制。",
        "- 采集超时或影响业务：停止采集，保留已生成文件，并通知请求采集的工程师。",
        "",
    ]
    lines += ["## 11. 敏感信息", ""]
    for entry in included:
        item = entry["item"]
        lines += [f"- `{item['name']}`：{item['sensitive']}"]
    lines += ["", "脚本的脱敏不是分享许可；回传前按客户要求复核 IP、路径、模型名、账号与业务数据。", ""]
    lines += ["## 12. 审核与授权", ""]
    high = [
        entry
        for entry in included
        if entry["item"].get("cost") == "high" or entry["item"].get("approval_required")
    ]
    if high:
        for entry in high:
            item = entry["item"]
            lines += [f"- `{item['name']}` 标记为高成本或高风险采集，执行前须由工程师审核并确认现场授权窗口与业务影响。"]
            if entry.get("justification"):
                lines += [f"  - 诊断价值（必要性）：{entry['justification']}"]
            if entry.get("approval"):
                lines += [f"  - 授权情况：{entry['approval']}"]
        lines += ["", "本包不会在客户环境自动执行任何采集脚本。"]
    else:
        lines += ["本包没有标记为高成本或高风险的采集项。执行前仍由工程师确认现场窗口与权限。"]
    lines += [""]
    return "\n".join(lines)


def _customer_collector(entry: dict) -> dict:
    item = entry["item"]
    return {
        "name": item["name"],
        "title": item["title"],
        "kind": item["kind"],
        "version": UPSTREAM_COMMIT_FULL[:7],
        "purpose": item["purpose"],
        "entry": entry["entry_path"],
        "command": entry["command"],
        "status": entry["status"],
        "missing": entry["missing"],
        "cost": item.get("cost", "low"),
        "approval_required": bool(item.get("approval_required", False)),
        "requires": item.get("requires") or [],
        "environments": item["environments"],
        "privilege": item["privilege"],
        "impact": item["impact"],
        "duration": item["duration"],
        "disk": item.get("disk", ""),
        "outputs": item["outputs"],
        "steps": item.get("steps") or [],
        "files": [
            {
                "path": file_entry["path"],
                "target": file_entry["target"],
                "sha256": file_entry["sha256"],
                "bytes": file_entry["bytes"],
                "source": file_entry["source"],
            }
            for file_entry in entry["files"]
        ],
    }


def _audit_collector(entry: dict) -> dict:
    item = entry["item"]
    collector = _customer_collector(entry)
    collector.update(
        {
            "consumer": item.get("consumer"),
            "verification": item["verification"],
            "notes": item.get("notes") or [],
            "sensitive": item["sensitive"],
            "justification": entry.get("justification"),
            "approval": entry.get("approval"),
            "files": [
                {**file_entry, "source_absolute": str(REPO / file_entry["source"])}
                for file_entry in entry["files"]
            ],
        }
    )
    return collector


def _customer_manifest(
    package_name: str,
    context: dict,
    included: list[dict],
    multi: bool,
    zip_name: str | None,
    generated_at: str,
) -> dict:
    collectors = [_customer_collector(entry) for entry in included]
    manifest = {
        "schema_version": PACKAGE_SCHEMA_VERSION,
        "name": package_name,
        "package": {
            "name": package_name,
            "layout": "collectors/<name>" if multi else "flat",
            "collectors": [entry["item"]["name"] for entry in included],
            "zip": zip_name,
            "generated_at": generated_at,
        },
        "context": _context_manifest(context),
        "collectors": collectors,
        "files": [file_entry for collector in collectors for file_entry in collector["files"]],
        "provenance": {
            "repository": UPSTREAM_URL,
            "commit": UPSTREAM_COMMIT_FULL,
            "license": "none-declared",
        },
    }
    manifest["upstream"] = manifest["provenance"]
    if len(collectors) == 1:
        one = collectors[0]
        for key in (
            "name",
            "title",
            "kind",
            "purpose",
            "command",
            "status",
            "missing",
            "entry",
            "environments",
            "privilege",
            "impact",
            "duration",
            "disk",
            "cost",
            "approval_required",
            "outputs",
            "steps",
            "files",
        ):
            manifest[key] = one.get(key)
    return manifest


def _audit_manifest(
    package_name: str,
    context: dict,
    included: list[dict],
    excluded: list[dict],
    multi: bool,
    zip_name: str | None,
    warnings: list[str],
    out_dir: Path,
    zip_path: Path | None,
    generated_at: str,
) -> dict:
    collectors = [_audit_collector(entry) for entry in included]
    manifest = {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "package": {
            "name": package_name,
            "layout": "collectors/<name>" if multi else "flat",
            "collectors": [entry["item"]["name"] for entry in included],
            "excluded": excluded,
            "decisions": context.get("decisions") or [],
            "warnings": warnings,
            "zip": zip_name if zip_path else None,
            "generated_at": generated_at,
            "bundle_dir": str(out_dir),
        },
        "context": {key: value for key, value in context.items()},
        "collectors": collectors,
        "files": [file_entry for collector in collectors for file_entry in collector["files"]],
        "provenance": {
            "repository": UPSTREAM_URL,
            "commit": UPSTREAM_COMMIT_FULL,
            "license": "none-declared",
            "authorization": "作者口头授权迁入与再分发；尚无书面许可记录",
        },
        "bundle_dir": str(out_dir),
        "zip": str(zip_path) if zip_path else None,
        "generated_at": generated_at,
    }
    manifest["upstream"] = manifest["provenance"]
    return manifest


def _write_zip(zip_path: Path, out_dir: Path, files: list[Path]) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            rel = path.relative_to(out_dir).as_posix()
            info = zipfile.ZipInfo(rel)
            info.date_time = (1980, 1, 1, 0, 0, 0)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if path.suffix in {".sh", ".py", ".pyz"} else 0o644
            info.external_attr = ((0o100000 | mode) & 0xFFFF) << 16
            archive.writestr(info, path.read_bytes())


def _build_package(
    items: list[dict],
    out_dir: Path,
    context: dict,
    zip_enabled: bool,
    zip_name: str | None,
) -> dict:
    selected: list[tuple[dict, dict | None]] = []
    excluded: list[dict] = []
    for item in items:
        name = item["name"]
        decision = _decision_for(context, name)
        exclusion = _exclusion_reason(context, name, decision)
        if exclusion:
            excluded.append({"collector": name, "reason": exclusion})
        else:
            selected.append((item, decision))
    if not selected:
        raise ValueError("没有可打包的采集器：所选采集器都已被已有材料或决定排除")

    multi = len(selected) > 1
    package_name = selected[0][0]["name"] if len(selected) == 1 else "collector-package"
    zip_name = zip_name or f"{package_name}.zip"
    if not zip_name.endswith(".zip") or "/" in zip_name or "\\" in zip_name:
        raise ValueError("--zip-name 必须是不带路径的 .zip 文件名")

    included: list[dict] = []
    used_paths: set[str] = set()
    for item, decision in selected:
        name = item["name"]
        files = []
        for file_entry in item["files"]:
            target = _norm_rel(file_entry["target"])
            package_path = f"collectors/{name}/{target}" if multi else target
            if package_path in RESERVED_PACKAGE_PATHS or package_path in used_paths:
                raise ValueError(f"包内路径冲突：{package_path}（采集器 {name}）")
            used_paths.add(package_path)
            files.append(
                {
                    "source": _source(item, file_entry),
                    "source_rel": file_entry["source"],
                    "target": target,
                    "path": package_path,
                }
            )
        entry_path = _package_entry_path(item, multi)
        missing = _missing_conditions(item, context, name, decision)
        command, command_missing = _command_for(item, entry_path, context, name)
        for label in command_missing:
            if label not in missing:
                missing.append(label)
        status = "needs_confirmation" if missing else "ready"
        included.append(
            {
                "item": item,
                "files": files,
                "entry_path": entry_path,
                "command": command,
                "status": status,
                "missing": missing,
                "justification": _context_value(context, name, "justification"),
                "approval": _context_value(context, name, "approval"),
            }
        )

    if zip_name in RESERVED_PACKAGE_PATHS or zip_name in used_paths:
        raise ValueError(f"ZIP 文件名与包内文件冲突：{zip_name}")

    for entry in included:
        for file_entry in entry["files"]:
            target = out_dir / file_entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file_entry["source"], target)
            if target.suffix in {".sh", ".py", ".pyz"}:
                try:
                    target.chmod(0o755)
                except OSError:
                    pass
            file_entry["sha256"] = _sha256(target)
            file_entry["bytes"] = target.stat().st_size
            file_entry["source"] = file_entry["source_rel"]
            del file_entry["source_rel"]

    warnings: list[str] = []
    for entry in included:
        name = entry["item"]["name"]
        if entry["status"] == "needs_confirmation":
            warnings.append(f"`{name}` 待确认：{'；'.join(entry['missing'])}")
        if entry["item"].get("cost") == "high":
            warnings.append(f"`{name}` 是高成本采集，执行前须工程师审核")
    for record in excluded:
        warnings.append(f"`{record['collector']}` 未打包：{record['reason']}")

    generated_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    readme_path = out_dir / "README.md"
    _write_text(readme_path, _package_readme(context, included, excluded))
    customer_manifest = _customer_manifest(
        package_name, context, included, multi, zip_name if zip_enabled else None, generated_at
    )
    manifest_path = out_dir / "collector.json"
    _write_text(manifest_path, json.dumps(customer_manifest, ensure_ascii=False, indent=2))

    zip_path = None
    if zip_enabled:
        zip_path = out_dir / zip_name
        files = sorted(
            path for path in out_dir.rglob("*") if path.is_file() and path != zip_path
        )
        _write_zip(zip_path, out_dir, files)

    audit_manifest = _audit_manifest(
        package_name,
        context,
        included,
        excluded,
        multi,
        zip_name if zip_enabled else None,
        warnings,
        out_dir,
        zip_path,
        generated_at,
    )
    audit_path = out_dir / AUDIT_FILE
    _write_text(audit_path, json.dumps(audit_manifest, ensure_ascii=False, indent=2))

    delivery_files = []
    if zip_path is not None:
        delivery_files.append({"path": zip_name, "absolute_path": str(zip_path), "kind": "zip"})
    else:
        delivery_files = [
            {
                "path": file_entry["path"],
                "absolute_path": str(out_dir / file_entry["path"]),
                "kind": "file",
            }
            for entry in included
            for file_entry in entry["files"]
        ]
        delivery_files.append(
            {"path": "collector.json", "absolute_path": str(manifest_path), "kind": "manifest"}
        )
        delivery_files.append(
            {"path": "README.md", "absolute_path": str(readme_path), "kind": "readme"}
        )

    return {
        "bundle_dir": str(out_dir),
        "zip": str(zip_path) if zip_path else None,
        "files": [
            {
                "path": file_entry["path"],
                "source": file_entry["source"],
                "sha256": file_entry["sha256"],
                "bytes": file_entry["bytes"],
            }
            for entry in included
            for file_entry in entry["files"]
        ],
        "delivery_files": delivery_files,
        "internal_audit": str(audit_path),
        "collectors": [
            {
                "name": entry["item"]["name"],
                "status": entry["status"],
                "missing": entry["missing"],
                "command": entry["command"],
                "entry": entry["entry_path"],
            }
            for entry in included
        ],
        "excluded": excluded,
        "needs_confirmation": [
            entry["item"]["name"] for entry in included if entry["status"] != "ready"
        ],
        "warnings": warnings,
    }


def _validate_out_dir(out_dir: Path) -> int:
    if out_dir.exists():
        if not out_dir.is_dir():
            print(f"输出路径不是目录：{out_dir}", file=sys.stderr)
            return 1
        if any(out_dir.iterdir()):
            print(f"输出目录不是空目录，拒绝覆盖：{out_dir}", file=sys.stderr)
            return 1
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"无法创建输出目录：{out_dir}：{exc}", file=sys.stderr)
        return 1
    return 0


def cmd_bundle(args: argparse.Namespace) -> int:
    names_in_order: list[str] = []
    for name in args.names:
        if name not in names_in_order:
            names_in_order.append(name)
    items = []
    for name in names_in_order:
        item = find(name)
        if item is None:
            print(f"未知采集器：{name}；可用：{', '.join(x['name'] for x in COLLECTORS)}", file=sys.stderr)
            return 2
        items.append(item)
    payloads = [_payload(item) for item in items]
    missing = [
        file_entry["source_absolute"]
        for payload in payloads
        for file_entry in payload["files"]
        if not file_entry["exists"]
    ]
    if missing:
        print("以下源文件缺失，未生成采集包：" + "；".join(missing), file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_existed = out_dir.exists()
    needs_context = bool(args.zip or args.context or len(items) > 1)
    high_cost = [
        item["name"]
        for item in items
        if item.get("cost") == "high" or item.get("approval_required")
    ]
    if not needs_context and high_cost:
        print(
            "高成本或高风险采集不能用无上下文的 bundle："
            + "、".join(high_cost)
            + "；请用 --context 提供必要性说明与工程师授权，并加 --zip",
            file=sys.stderr,
        )
        return 2
    context = None
    if needs_context:
        if not args.context:
            print("多采集器或 --zip 必须用 --context 提供本次故障的采集上下文", file=sys.stderr)
            return 2
        try:
            context = _load_context(Path(args.context).expanduser())
            _validate_context(context)
        except ValueError as exc:
            print(f"读取采集上下文失败：{exc}", file=sys.stderr)
            return 2
    if _validate_out_dir(out_dir) != 0:
        return 1

    if not needs_context:
        item = items[0]
        payload = payloads[0]
        files = []
        used_paths: set[str] = set()
        for file_entry in item["files"]:
            try:
                target_rel = _norm_rel(file_entry["target"])
            except ValueError as exc:
                print(f"生成采集包失败：{exc}", file=sys.stderr)
                return 1
            if target_rel in RESERVED_PACKAGE_PATHS or target_rel in used_paths:
                print(f"生成采集包失败：包内路径冲突：{target_rel}", file=sys.stderr)
                return 1
            used_paths.add(target_rel)
            source = _source(item, file_entry)
            target = out_dir / target_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if target.suffix in (".sh", ".py", ".pyz"):
                try:
                    target.chmod(0o755)
                except OSError:
                    pass
            record = {
                "path": target_rel,
                "target": target_rel,
                "sha256": _sha256(target),
                "bytes": target.stat().st_size,
                "source": file_entry["source"],
            }
            files.append(record)
        generated_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        readme_path = out_dir / "README.md"
        readme_path.write_text(payload["customer_instructions"], encoding="utf-8")
        customer_manifest = {
            "schema_version": SCHEMA_VERSION,
            "name": item["name"],
            "title": item["title"],
            "kind": item["kind"],
            "purpose": item["purpose"],
            "command": _command(item, item["entry"]) if item.get("entry") else None,
            "environments": item["environments"],
            "privilege": item["privilege"],
            "impact": item["impact"],
            "duration": item["duration"],
            "disk": item.get("disk", ""),
            "cost": item.get("cost", "low"),
            "approval_required": bool(item.get("approval_required", False)),
            "outputs": item["outputs"],
            "steps": item.get("steps") or [],
            "files": files,
            "upstream": {
                "repository": UPSTREAM_URL,
                "commit": UPSTREAM_COMMIT_FULL,
                "license": "none-declared",
            },
            "generated_at": generated_at,
        }
        manifest_path = out_dir / "collector.json"
        manifest_path.write_text(
            json.dumps(customer_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        legacy_entry = {
            "item": item,
            "files": files,
            "entry_path": item.get("entry"),
            "command": _command(item, item["entry"]) if item.get("entry") else None,
            "status": "ready",
            "missing": [],
            "justification": None,
            "approval": None,
        }
        audit_collectors = [_audit_collector(legacy_entry)]
        audit_manifest = {
            "schema_version": AUDIT_SCHEMA_VERSION,
            "package": {
                "name": item["name"],
                "layout": "flat",
                "collectors": [item["name"]],
                "excluded": [],
                "decisions": [],
                "warnings": [],
                "zip": None,
                "generated_at": generated_at,
                "bundle_dir": str(out_dir),
            },
            "context": {},
            "collectors": audit_collectors,
            "files": audit_collectors[0]["files"],
            "provenance": {
                "repository": UPSTREAM_URL,
                "commit": UPSTREAM_COMMIT_FULL,
                "license": "none-declared",
                "authorization": "作者口头授权迁入与再分发；尚无书面许可记录",
            },
            "bundle_dir": str(out_dir),
            "zip": None,
            "generated_at": generated_at,
        }
        audit_manifest["upstream"] = audit_manifest["provenance"]
        audit_path = out_dir / AUDIT_FILE
        audit_path.write_text(
            json.dumps(audit_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        delivery_files = [
            {"path": name, "absolute_path": str(out_dir / name)}
            for name in [
                *(file_entry["path"] for file_entry in files),
                manifest_path.name,
                readme_path.name,
            ]
        ]
        if args.json:
            print(json.dumps({
                "bundle_dir": str(out_dir), "files": files, "delivery_files": delivery_files,
                "internal_audit": str(audit_path),
            }, ensure_ascii=False, indent=2))
        else:
            print(f"采集包：{out_dir}")
            print("发给客户（保留子目录）：")
            for file_entry in delivery_files:
                print(f"  - {file_entry['path']} ← {file_entry['absolute_path']}")
            print(f"内部审计：{audit_path}")
            print(f"BUNDLE_DIR={out_dir}")
        return 0

    try:
        result = _build_package(items, out_dir, context, args.zip, args.zip_name)
    except (OSError, ValueError) as exc:
        if not out_existed:
            try:
                if out_dir.is_dir() and not any(out_dir.iterdir()):
                    out_dir.rmdir()
            except OSError:
                pass
        print(f"生成采集包失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"采集包目录：{result['bundle_dir']}")
    if result["zip"]:
        print(f"交付 ZIP：{result['zip']}")
    else:
        print("交付文件（保留子目录）：")
        for file_entry in result["delivery_files"]:
            print(f"  - {file_entry['path']} ← {file_entry['absolute_path']}")
    print(f"内部审计：{result['internal_audit']}")
    if result["needs_confirmation"]:
        print("待确认，先不要执行：" + "、".join(result["needs_confirmation"]))
    return 0


def main(argv: list[str] | None = None) -> int:
    force_utf8()
    parser = argparse.ArgumentParser(description="Sleuth 客户现场采集器清单")
    sub = parser.add_subparsers(dest="command", required=True)

    listing = sub.add_parser("list", help="列出全部采集器")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_list)

    show = sub.add_parser("show", help="查看一个采集器的完整交付说明")
    show.add_argument("name")
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=cmd_show)

    bundle = sub.add_parser("bundle", help="把脚本、依赖与说明复制到新目录，可压成单个 ZIP")
    bundle.add_argument("names", nargs="+", help="一个或多个采集器名称")
    bundle.add_argument("--out-dir", required=True, help="必须是不存在或空的新目录")
    bundle.add_argument("--context", help="本次故障的采集上下文 JSON；多采集器与 --zip 必填")
    bundle.add_argument("--zip", action="store_true", help="在输出目录内生成单个 ZIP")
    bundle.add_argument("--zip-name", help="ZIP 文件名，默认 <采集器名>.zip 或 collector-package.zip")
    bundle.add_argument("--json", action="store_true")
    bundle.set_defaults(func=cmd_bundle)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
