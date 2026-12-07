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

TERM_HELP = {
    "宿主机": "运行业务的物理服务器，不是容器。",
    "root 权限": "Linux 管理员权限；命令前有 sudo 时使用。",
    "逻辑 CPU 编号": "操作系统看到的 CPU 编号；可用 `lscpu -e` 查看全部 CPU，业务核范围再用 `taskset -pc <PID>` 或容器 cpuset 核对。",
    "IRQ affinity": "中断由哪些 CPU 处理；用于判断网卡中断是否集中在少数 CPU。",
    "NUMA": "CPU 与内存的分组；跨组访问通常更慢。",
    "ftrace": "Linux 内核跟踪工具，用于记录调度和中断事件。",
    "governor": "CPU 调频策略，决定 CPU 按性能还是省电模式运行。",
    "iBMC": "服务器的带外管理界面，操作系统未启动时也能查看硬件状态。",
    "带外管理": "通过独立管理网口查看硬件，不经过业务操作系统。",
}


def _output_dir(name: str) -> str:
    return f"collector-results/{name}"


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
    needs_context = item.get("cost") == "high" or bool(item.get("approval_required", False))
    customer_command = None
    if installed and entry_target:
        customer_command, _ = _command_for(
            item, entry_target, {}, item["name"], _output_dir(item["name"])
        )
    return {
        "name": item["name"],
        "title": item["title"],
        "kind": item["kind"],
        "purpose": item["purpose"],
        "entry": entry_target,
        "entry_source": _rel(entry_source) if entry_source else None,
        "source_command": source_command,
        "bundle_command": bundle_command,
        "customer_command": customer_command,
        "environments": item["environments"],
        "privilege": item["privilege"],
        "impact": item["impact"],
        "duration": item["duration"],
        "disk": item.get("disk", ""),
        "cost": item.get("cost", "low"),
        "approval_required": bool(item.get("approval_required", False)),
        "needs_context": needs_context,
        "requires": item.get("requires") or [],
        "outputs": item["outputs"],
        "sensitive": item["sensitive"],
        "consumer": item.get("consumer"),
        "verification": item["verification"],
        "steps": item.get("steps") or [],
        "notes": item.get("notes") or [],
        "files": files,
        "installed": installed,
        "customer_instructions": _readme(item) if installed and not needs_context else None,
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
            "生成交付包，并完成工程师审核。包内 README 会按 root/sudo 身份分支生成命令，不要转发这里的 sudo 模板。"
        )
    elif payload["installed"] and payload["customer_command"]:
        print(f"客户执行命令（在收到的文件目录内）：{payload['customer_command']}")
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
    """兼容旧的无上下文单采集器目录：只生成客户操作指南。"""
    entry = {
        "item": item,
        "files": [{"path": file_entry["target"]} for file_entry in item["files"]],
        "command": _command(item, item["entry"]) if item.get("entry") else None,
        "status": "ready",
        "missing": [],
        "output_dir": "",
    }
    return _customer_readme([entry], {}, None)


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


def _command_for(
    item: dict,
    entry_path: str | None,
    context: dict,
    name: str,
    output_dir: str = "",
) -> tuple[str | None, list[str]]:
    template = item.get("customer_command") if output_dir else item.get("command")
    if not template or not entry_path:
        return None, []
    command = template.format(script=entry_path, output_dir=output_dir)
    labels = item.get("require_labels") or {}
    missing: list[str] = []
    for placeholder, key in (item.get("placeholders") or {}).items():
        value = _context_value(context, name, key)
        if value in (None, ""):
            missing.append(labels.get(key, f"命令参数 {placeholder}"))
        else:
            command = command.replace(placeholder, str(value))
    mapped = set((item.get("placeholders") or {}).keys())
    leftover = [value for value in re.findall(r"<[^<>\s]+>", command) if value not in mapped]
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


def _customer_execution(context: dict) -> dict:
    """客户清单只保留执行位置，不写诊断目的、假设或证据缺口。"""
    kept = {}
    for key in ("target", "environment", "time_window"):
        value = context.get(key)
        if value not in (None, ""):
            kept[key] = value
    return kept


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


def _customer_summary(item: dict) -> str:
    return str(item.get("customer_summary") or item.get("purpose") or "").strip()


def _result_paths(entry: dict, field: str = "result_globs") -> list[str]:
    item = entry["item"]
    prefix = entry.get("output_dir") or ""
    base = f"{prefix}/" if prefix else ""
    return [base + value for value in (item.get(field) or [])]


def _archive_glob(value: str) -> bool:
    lower = value.lower()
    return lower.endswith((".tar.gz", ".tgz", ".zip", ".tar"))


def _command_flags(item: dict, command: str | None) -> list[str]:
    if not command:
        return []
    return [flag for flag in (item.get("param_help") or {}) if flag in command]


def _customer_checks(item: dict) -> list[dict]:
    return list(item.get("env_checks") or [])


def _customer_missing(missing: list[str]) -> list[str]:
    """把内部待确认项翻成客户可理解的条件；必要性论证不发给客户。"""
    mapped = []
    for value in missing:
        text = str(value)
        if text.startswith("必要性说明"):
            continue
        if text.startswith("待确认："):
            text = "待确认执行条件（由请求采集的工程师确认）"
        elif text.startswith("工程师授权"):
            text = "现场授权（采集窗口与权限）"
        elif text.startswith("命令参数"):
            text = "业务参数（见第 4 节）"
        if text not in mapped:
            mapped.append(text)
    return mapped or ["等待请求采集的工程师确认执行条件"]


def _customer_readme(entries: list[dict], execution: dict, zip_name: str | None) -> str:
    """生成客户侧操作指南；不写诊断假设、证据缺口、必要性或内部决策。"""
    lines = [
        "# 客户现场采集操作指南",
        "",
        "本指南只说明如何执行采集和回传结果。开始前请确认第 2 节的前置条件。",
        "",
        "## 1. 采集内容",
        "",
    ]
    for entry in entries:
        lines += [f"- `{entry['item']['name']}`：{_customer_summary(entry['item'])}"]
    lines += ["", "## 2. 前置条件", ""]
    target = str(execution.get("target") or "").strip() or "按请求采集的工程师确认的目标机器"
    environment = str(execution.get("environment") or "").strip()
    window = str(execution.get("time_window") or "").strip()
    lines += [f"- 目标机器：{target}"]
    lines += [f"- 环境：{environment or '见下方各采集器的适用环境'}"]
    lines += [f"- 业务窗口：{window or '按请求采集的工程师确认的时间窗'}"]
    lines += [
        "- 如果当前时间已超过上面写的业务窗口：实时采集器不要按旧窗口执行，先联系请求采集的工程师确认新的窗口；日志类采集按故障时间窗收集历史日志，不需要等到窗口内。",
    ]
    for entry in entries:
        item = entry["item"]
        lines += ["", f"### `{item['name']}`", ""]
        lines += [f"- 适用环境：{'；'.join(item['environments'])}"]
        lines += [f"- 权限：{item['privilege']}"]
        lines += [f"- 磁盘空间：{item.get('customer_disk') or item.get('disk') or '按实际输出预留空间'}"]
        if item.get("approval_required"):
            lines += ["- 现场授权：执行前须由现场负责人确认采集窗口和 root 权限。"]
    lines += [
        "",
        "## 3. 环境检查",
        "",
        "在目标机器或客户侧执行以下检查；任一项不通过时先停下，把输出发给请求采集的工程师。",
    ]
    if zip_name:
        lines += [
            "",
            "先确认解压工具可用：",
            "",
            "```bash",
            "command -v unzip",
            "```",
            "期望：能找到 `unzip`；不满足：安装 unzip，或联系工程师换一种交付方式。",
        ]
    for entry in entries:
        item = entry["item"]
        lines += ["", f"### `{item['name']}`", ""]
        checks = _customer_checks(item)
        if not checks:
            lines += ["- 没有额外的自动检查；按第 2 节确认条件。"]
        for check in checks:
            command = check.get("command")
            on_fail = check.get("on_fail") or "停止并联系工程师。"
            if command:
                lines += ["", "```bash", str(command), "```"]
                lines += [f"期望：{check.get('expect') or '返回 0'}；不满足：{on_fail}"]
            else:
                lines += [f"- {check.get('instruction') or '确认现场条件'}；不满足：{on_fail}"]
    lines += ["", "## 4. 执行步骤", "", "### 4.1 上传与解压", ""]
    if zip_name:
        lines += [
            f"把收到的 `{zip_name}` 上传到目标机器上的可写目录，执行：",
            "",
            "```bash",
            f'unzip "{zip_name}" -d collector-package',
            "cd collector-package",
            "```",
        ]
    else:
        lines += [
            "把收到的全部文件放到同一个包根目录，保留原有的相对路径和子目录（例如 `collectors/<采集器名>/`），不要打平目录。"
        ]
    lines += [
        "",
        "如果当前目录已经有上次的 `collector-results`，先把它改名保留；本次使用新的 `collector-results`，避免旧文件混进回传包。",
    ]
    for index, entry in enumerate(entries, 1):
        item = entry["item"]
        lines += ["", f"### 4.{index + 1} `{item['name']}`", ""]
        if entry["status"] != "ready":
            lines += ["状态：待确认，当前不要执行。", "", "需要先确认："]
            lines += [f"- {value}" for value in _customer_missing(entry["missing"])]
            lines += ["", "确认后请请求采集的工程师重新生成采集包，再按新包执行。"]
            continue
        if item["kind"] == "manual":
            if entry.get("output_dir"):
                lines += [
                    f"先创建目录：`mkdir -p {entry['output_dir']}`（也可以用文件管理器新建同名目录）。",
                    "",
                ]
            if entry.get("files"):
                lines += [f"包内说明：`{entry['files'][0]['path']}`", ""]
            if item["name"] == "ibmc-dump":
                lines += [
                    "iBMC 管理地址和账号由现场提供。浏览器在跳板机或笔记本时，先把导出的压缩包传到目标机（或负责回传的机器），再放到上面的目录；浏览器和目标机是同一台时，直接移动到该目录。",
                    "",
                ]
            if item["name"] == "ascend-logs":
                lines += [
                    f"`ascend-logs.md` 中的命令会在当前目录生成文件。先进入 `{entry['output_dir']}/` 再执行；完成后用 `cd ../..` 回到包根目录。",
                    "",
                ]
            lines += ["按以下步骤操作：", ""]
            lines += [f"{step_index}. {step}" for step_index, step in enumerate(item.get("steps") or [], 1)]
            if entry.get("output_dir"):
                lines += ["", f"把导出的文件保存到 `{entry['output_dir']}/`。"]
        else:
            output_dir = entry.get("output_dir") or ""
            if output_dir:
                lines += [f"输出目录：`{output_dir}/`（以下命令在包根目录执行）", "", "```bash", f"mkdir -p {output_dir}", entry["command"], "```"]
            else:
                lines += ["把附件放在一个新的可写目录，保留子目录。进入该目录后执行：", "", "```bash", entry["command"], "```"]
        if item["kind"] == "script":
            lines += ["", "命令执行完成后不要关闭终端；下一节会检查输出文件。"]
    lines += ["", "## 5. 参数说明", ""]
    for entry in entries:
        item = entry["item"]
        command = entry.get("command")
        lines += ["", f"### `{item['name']}`", ""]
        if entry["status"] != "ready":
            lines += ["- 待确认，暂不展示命令参数；确认后按新包执行。"]
        else:
            flags = _command_flags(item, command)
            if item["kind"] == "manual":
                lines += ["- 人工操作：没有可直接复制的命令行参数；按第 4 节和包内说明操作。"]
            elif not flags:
                lines += ["- 本采集器没有需要客户修改的命令行参数。"]
            for flag in flags:
                lines += [f"- `{flag}`：{item['param_help'][flag]}"]
            if item["name"] == "env-snapshot" and "--target" not in (command or ""):
                lines += [
                    "- 本次命令没有指定业务进程，不会采集进程启动环境；如需要这部分，先向工程师提供业务进程 PID，重新生成包。"
                ]
            if item["name"] == "cpu-trace" and command:
                match = re.search(r"--cpu-list\s+'([^']+)'", command)
                if match:
                    lines += [
                        f"- 本次 `--cpu-list` 取值：`{match.group(1)}`，由请求采集的工程师提供。现场无法确认时先问工程师，不要照抄示例。"
                    ]
        terms = [key for key in (item.get("terms") or []) if key in TERM_HELP]
        if terms:
            lines += ["", "术语："]
            for term in terms:
                lines += [f"- {term}：{TERM_HELP[term]}"]
    lines += [
        "",
        "## 6. 耗时、资源开销、业务影响与安全注意事项",
    ]
    for entry in entries:
        item = entry["item"]
        lines += ["", f"### `{item['name']}`", ""]
        lines += [f"- 预计耗时：{item.get('customer_duration') or item['duration']}"]
        lines += [f"- 磁盘开销：{item.get('customer_disk') or item.get('disk') or '见现场输出'}"]
        lines += [f"- 业务影响：{item['impact']}"]
        lines += [f"- 安全注意：{item['sensitive']}"]
        if item["name"] == "cpu-power-audit":
            lines += ["- 采集时机：业务稳定、有代表性负载时；空闲时的频率不能代表业务核是否降频。"]
    lines += ["", "## 7. 结果检查", ""]
    if any(entry["status"] != "ready" for entry in entries):
        lines += ["有采集项仍待确认；下面的检查在确认并执行后再使用。", ""]
    for entry in entries:
        item = entry["item"]
        lines += ["", f"### `{item['name']}`", ""]
        paths = _result_paths(entry)
        if not paths:
            lines += ["- 按第 4 节确认输出文件已生成且不为空。"]
            continue
        required_paths = set(_result_paths(entry, "required_result_globs"))
        for pattern in paths:
            required = pattern in required_paths
            if _archive_glob(pattern):
                if pattern.lower().endswith(".zip"):
                    check = f'unzip -t "$f" > /dev/null && [ "$(unzip -Z1 "$f" | wc -l)" -gt 0 ]'
                elif pattern.lower().endswith(".tar"):
                    check = f'tar -tf "$f" > /dev/null && [ "$(tar -tf "$f" | wc -l)" -gt 0 ]'
                else:
                    check = f'tar -tzf "$f" > /dev/null && [ "$(tar -tzf "$f" | wc -l)" -gt 0 ]'
            elif pattern.lower().endswith(".json"):
                check = 'python3 -m json.tool "$f" > /dev/null'
            else:
                check = 'test -s "$f"'
            lines += ["", "```bash", "ok=0"]
            if required:
                lines += [
                    f'for f in {pattern}; do',
                    f'  if [ ! -e "$f" ]; then echo "未找到：{pattern}"; ok=1; break; fi',
                    '  if [ ! -s "$f" ]; then echo "文件为空：$f"; ok=1; fi',
                    f'  if ! {{ {check}; }}; then echo "格式检查失败：$f"; ok=1; fi',
                    'done',
                ]
            else:
                lines += [
                    f'for f in {pattern}; do',
                    '  [ -e "$f" ] || continue',
                    '  if [ ! -s "$f" ]; then echo "文件为空：$f"; ok=1; fi',
                    f'  if ! {{ {check}; }}; then echo "格式检查失败：$f"; ok=1; fi',
                    'done',
                ]
            lines += [
                'if [ "$ok" -ne 0 ]; then echo "本项结果检查失败；请保留上面的输出，按第 9 节处理。"; fi',
                '[ "$ok" -eq 0 ]',
                "```",
            ]
        if item["name"] == "ibmc-dump":
            zip_patterns = [value for value in paths if value.lower().endswith(".zip")]
            tar_gz_patterns = [value for value in paths if value.lower().endswith(".tar.gz")]
            tgz_patterns = [value for value in paths if value.lower().endswith(".tgz")]
            tar_plain_patterns = [value for value in paths if value.lower().endswith(".tar")]
            lines += ["", "再确认压缩包内有 `dump_info/`：", "", "```bash", "ok=0"]
            if zip_patterns:
                lines += [f'for f in {zip_patterns[0]}; do [ -e "$f" ] || continue; unzip -l "$f" | grep -q "dump_info/" || {{ echo "缺少 dump_info/：$f"; ok=1; }}; done']
            if tar_gz_patterns:
                lines += [f'for f in {tar_gz_patterns[0]}; do [ -e "$f" ] || continue; tar -tzf "$f" | grep -q "dump_info/" || {{ echo "缺少 dump_info/：$f"; ok=1; }}; done']
            if tgz_patterns:
                lines += [f'for f in {tgz_patterns[0]}; do [ -e "$f" ] || continue; tar -tzf "$f" | grep -q "dump_info/" || {{ echo "缺少 dump_info/：$f"; ok=1; }}; done']
            if tar_plain_patterns:
                lines += [f'for f in {tar_plain_patterns[0]}; do [ -e "$f" ] || continue; tar -tf "$f" | grep -q "dump_info/" || {{ echo "缺少 dump_info/：$f"; ok=1; }}; done']
            lines += [
                'if [ "$ok" -ne 0 ]; then echo "本项结果检查失败；请保留上面的输出，按第 9 节处理。"; fi',
                '[ "$ok" -eq 0 ]',
                "```",
            ]
        if entry.get("output_dir"):
            lines += [
                "",
                "确认至少生成了一个结果文件：",
                "",
                "```bash",
                f'if [ "$(find {entry["output_dir"]} -maxdepth 1 -type f | wc -l)" -eq 0 ]; then echo "未找到结果文件：{entry["output_dir"]}"; false; fi',
                "```",
            ]
            if item["name"] == "ibmc-dump":
                lines += [
                    "",
                    "确认至少有一个 iBMC 压缩包：",
                    "",
                    "```bash",
                    f'''if [ "$(find {entry["output_dir"]} -maxdepth 1 -type f \\( -name '*.zip' -o -name '*.tar.gz' -o -name '*.tgz' -o -name '*.tar' \\) | wc -l)" -eq 0 ]; then echo "未找到 iBMC 压缩包：{entry["output_dir"]}"; false; fi''',
                    "```",
                ]
            if item["name"] == "env-snapshot":
                lines += [
                    "",
                    "检查 JSON 顶层的 `npu`、`ascend`、`system` 段是否存在；缺段时不要当作已采到：",
                    "",
                    "```bash",
                    f'''for f in {entry["output_dir"]}/snapshot-*.json; do [ -e "$f" ] || continue; python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sys.argv[1], "缺少顶层段:", [k for k in ("npu","ascend","system") if k not in d])' "$f"; done''',
                    "```",
                ]
            if item["name"] == "ascend-logs":
                lines += [
                    "",
                    "如果缺少 dmesg 或 npu-smi 输出，请在这里注明原因（权限不足、命令不存在或未采集），不要当作已通过：",
                    "",
                    "```bash",
                    f'''if [ "$(find {entry["output_dir"]} -maxdepth 1 -name 'dmesg_*.log' | wc -l)" -eq 0 ]; then echo "提示：未找到 dmesg 日志，请在回传说明中注明原因。"; fi''',
                    f'''if [ "$(find {entry["output_dir"]} -maxdepth 1 -name 'npu_smi_info_*.txt' | wc -l)" -eq 0 ]; then echo "提示：未找到 npu-smi 输出，请在回传说明中注明原因。"; fi''',
                    "```",
                ]
    lines += ["", "逐个运行上面的代码块；代码块返回非 0 或打印「失败」时，检查未通过。全部返回 0 才算通过。"]
    if any(entry.get("output_dir") for entry in entries):
        lines += [
            "再执行一次空文件检查：",
            "",
            "```bash",
            "find collector-results -type f -size 0 -print",
            "```",
            "如果打印了文件名，说明该文件为空；请重新采集或联系工程师。",
        ]
    else:
        lines += ["如果上面检查发现空文件，请重新采集或联系工程师。"]
    lines += ["", "## 8. 打包与回传", ""]
    if any(entry["status"] != "ready" for entry in entries):
        lines += ["有采集项仍待确认；确认并执行后，再按本节处理已生成的文件。", ""]
    all_paths = [value for entry in entries for value in _result_paths(entry)]
    archives = [value for value in all_paths if _archive_glob(value)]
    loose = [value for value in all_paths if not _archive_glob(value)]
    has_results_dir = any(entry.get("output_dir") for entry in entries)
    if len(entries) == 1 and archives and not loose:
        entry = entries[0]
        if entry["item"]["kind"] == "manual":
            manual_dir = entry.get("output_dir") or "."
            list_command = f"find {manual_dir} -maxdepth 1 -type f -print"
        else:
            list_command = f"ls -lh {archives[0]}"
        lines += [
            "本次采集的输出已经是压缩包，不需要再压缩。请先按第 7 节检查，然后直接回传原包：",
            "",
            "```bash",
            list_command,
            "```",
            "把原包和采集时间、执行节点一起发给请求采集的工程师。",
        ]
    else:
        if has_results_dir:
            source = "collector-results"
            base_args = f"-C . {source}"
            find_command = "find collector-results -type f -print"
        else:
            source = " ".join(all_paths)
            base_args = source
            find_command = "ls -lh " + source
        if archives:
            lines += [
                "本次输出包含已经压缩的原始包。不要再压缩这些包；用一个不压缩的 tar 容器统一回传：",
                "",
                "```bash",
                f"tar -cf collector-results.tar {base_args}",
                "tar -tf collector-results.tar | grep -v '/$' | wc -l",
            ]
            if has_results_dir:
                lines += [
                    'test "$(tar -tf collector-results.tar | grep -v \'/$\' | wc -l)" -eq "$(find collector-results -type f | wc -l)"',
                ]
            lines += ["```"]
            bundle_name = "collector-results.tar"
        else:
            lines += [
                "把本次结果打成一个压缩包：",
                "",
                "```bash",
                f"tar -czf collector-results.tar.gz {base_args}",
                "tar -tzf collector-results.tar.gz | grep -v '/$' | wc -l",
            ]
            if has_results_dir:
                lines += [
                    'test "$(tar -tzf collector-results.tar.gz | grep -v \'/$\' | wc -l)" -eq "$(find collector-results -type f | wc -l)"',
                ]
            lines += ["```"]
            bundle_name = "collector-results.tar.gz"
        lines += [
            "",
            "确认包内包含本次的全部输出文件：",
            "",
            "```bash",
            find_command,
            "```",
            f"把 `{bundle_name}` 和采集时间、执行节点一起发给请求采集的工程师。",
        ]
    lines += [
        "",
        "## 9. 失败处理",
        "",
        "- 命令报错：保留完整终端输出、退出码和执行时间，一并回传。",
        "- 文件为空或格式无效：不要修改内容，重新采集或联系工程师。",
        "- 权限或依赖不满足：停止采集，按现场审批流程处理，不要绕过权限限制。",
        "- 采集影响业务：立即停止，保留已生成的压缩包，并通知请求采集的工程师。",
    ]
    if any(entry["item"]["name"] == "network-evidence" for entry in entries):
        lines += ["- `network-evidence` 不会覆盖已有输出；重新采集时换一个新的 `--output` 文件名，或先联系工程师。"]
    if any(entry["item"]["kind"] == "manual" for entry in entries):
        lines += ["- 人工界面找不到菜单或导出失败：以现场版本为准，记录界面名称和报错，联系工程师；不要用其他机器的包顶替。"]
    lines += [""]
    return "\n".join(lines)


def _package_readme(context: dict, included: list[dict], zip_name: str | None) -> str:
    entries = [
        {
            "item": entry["item"],
            "files": entry["files"],
            "command": entry.get("command"),
            "status": entry["status"],
            "missing": entry["missing"],
            "output_dir": entry.get("output_dir") or "",
        }
        for entry in included
    ]
    return _customer_readme(entries, context, zip_name)


def _customer_collector(entry: dict) -> dict:
    item = entry["item"]
    return {
        "name": item["name"],
        "title": item["title"],
        "kind": item["kind"],
        "version": UPSTREAM_COMMIT_FULL[:7],
        "purpose": _customer_summary(item),
        "entry": entry["entry_path"],
        "command": entry["command"] if entry["status"] == "ready" else None,
        "status": entry["status"],
        "missing": _customer_missing(entry["missing"]) if entry["status"] != "ready" else [],
        "approval_required": bool(item.get("approval_required", False)),
        "requires": item.get("requires") or [],
        "environments": item["environments"],
        "privilege": item["privilege"],
        "impact": item["impact"],
        "duration": item.get("customer_duration") or item["duration"],
        "disk": item.get("customer_disk") or item.get("disk", ""),
        "outputs": item["outputs"],
        "steps": item.get("steps") or [],
        "files": [
            {
                "path": file_entry["path"],
                "target": file_entry["target"],
                "sha256": file_entry["sha256"],
                "bytes": file_entry["bytes"],
            }
            for file_entry in entry["files"]
        ],
    }


def _audit_collector(entry: dict) -> dict:
    item = entry["item"]
    collector = _customer_collector(entry)
    collector.update(
        {
            "command": entry.get("command"),
            "command_planned": entry.get("command"),
            "missing": list(entry.get("missing") or []),
            "cost": item.get("cost", "low"),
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
        "execution": _customer_execution(context),
        "collectors": collectors,
        "files": [file_entry for collector in collectors for file_entry in collector["files"]],
    }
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
        output_dir = _output_dir(name)
        missing = _missing_conditions(item, context, name, decision)
        command, command_missing = _command_for(item, entry_path, context, name, output_dir)
        for label in command_missing:
            if label not in missing:
                missing.append(label)
        status = "needs_confirmation" if missing else "ready"
        included.append(
            {
                "item": item,
                "files": files,
                "entry_path": entry_path,
                "output_dir": output_dir,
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
    _write_text(readme_path, _package_readme(context, included, zip_name if zip_enabled else None))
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
                "command": entry["command"] if entry["status"] == "ready" else None,
                "command_planned": entry["command"],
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
    manual_without_context = [
        item["name"] for item in items if item["kind"] == "manual"
    ]
    if not needs_context and manual_without_context:
        print(
            "人工采集器需要 --context 才能确定结果目录和待确认条件："
            + "、".join(manual_without_context)
            + "；请用 bundle ... --context <上下文 JSON> --zip 生成交付包",
            file=sys.stderr,
        )
        return 2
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
            "purpose": _customer_summary(item),
            "command": _command(item, item["entry"]) if item.get("entry") else None,
            "environments": item["environments"],
            "privilege": item["privilege"],
            "impact": item["impact"],
            "duration": item.get("customer_duration") or item["duration"],
            "disk": item.get("customer_disk") or item.get("disk", ""),
            "approval_required": bool(item.get("approval_required", False)),
            "outputs": item["outputs"],
            "steps": item.get("steps") or [],
            "files": [
                {key: value for key, value in file_entry.items() if key != "source"}
                for file_entry in files
            ],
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
    for value in result.get("warnings") or []:
        print(f"警告：{value}")
    for value in result.get("excluded") or []:
        print(f"已排除：{value['collector']}：{value['reason']}")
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
