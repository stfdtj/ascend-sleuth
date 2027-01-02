#!/usr/bin/env python3
"""把 inbox 里的硬件条目草案升格进 `knowledge/hardware/`（确定性写入口）。

草案形态：`postmortems/inbox/<id>.entry.yaml`，内容就是条目本体，外加一个可选的 `draft:` 块
（出处、备忘）；升格时剥掉 `draft:`，其余原样写入 `knowledge/hardware/<层级>/<id>.yaml`。

做三件事：
  1. 用一个临时仓库跑 `check_signature_entry.check`：域声明、必填字段、样本回放都要过；
  2. 同一份特征与既有条目重复时拒绝（除非显式 `--allow-duplicate`）——两条同签名的条目会让
     匹配到底命中哪条不可预期；
  3. 目标文件已存在时拒绝（除非 `--update`，用于修订，修订要在 PR 里说明改了什么）。

索引不在这里重建：生成物归主干重建 job；本地预览用 `python3 scripts/rebuild_generated.py --check`。

用法：
  python3 scripts/promote_entry_draft.py postmortems/inbox/hw-xxx.entry.yaml
  python3 scripts/promote_entry_draft.py … --check        # 只校验，不写
  python3 scripts/promote_entry_draft.py … --update       # 覆盖已有条目（修订）
"""

import argparse
import re
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

from _cli import main_entry
import _domains
from check_signature_entry import check
from _fs import atomic_write_text

DRAFT_SUFFIX = ".entry.yaml"


def _fail(msg):
    print(f"  ✗ {msg}", file=sys.stderr)
    return 1


def _prepare_temp(root: Path, domain_name: str, draft_doc: dict, target_rel: str) -> Path:
    """复制一份最小仓库，把草案放到目标位置，供校验脚本读取。"""
    tmp = Path(tempfile.mkdtemp(prefix="entry-draft-"))
    shutil.copy2(root / "domains.yaml", tmp / "domains.yaml")
    dom = _domains.lookup(_domains.load_registry(root), domain_name)
    pack = dom.get("pack")
    if pack:
        for fn in ("flow.md", "sedimentation.md", "entry-schema.yaml"):
            src = root / str(pack) / fn
            if src.is_file():
                dest = tmp / str(pack) / fn
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
    for rel in (dom.get("entry_schema"), "docs/spec/case-schema.md"):
        if rel and (root / rel).is_file():
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / rel, tmp / rel)
    for name in ("training", "inference", "common"):
        (tmp / "knowledge" / name).mkdir(parents=True, exist_ok=True)
    src = root / "knowledge" / domain_name
    if src.is_dir():
        shutil.copytree(src, tmp / "knowledge" / domain_name, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    dest = tmp / "knowledge" / target_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(yaml.safe_dump(draft_doc, allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    return tmp


STOP = "停训练、保留现场、通知负责人"


def risky(data):
    if isinstance(data, dict):
        return data.get("severity") == "data-loss-risk" or any(risky(v) for v in data.values())
    return isinstance(data, list) and any(risky(v) for v in data)


def _policy_error(case, target, update):
    """独立试检、Groom 试检和最终写入共用。"""
    before = {}
    if update:
        previous = yaml.safe_load(target.read_text(encoding="utf-8"))
        records = previous.get("cases") if isinstance(previous, dict) else None
        if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
            return "修订目标必须包含且只包含一条记录"
        before = records[0]
        if (before.get("id"), before.get("category")) != (case["id"], case["category"]):
            return "修订目标的编号或层级不符"
        if before.get("verified") is False and case["verified"] is True:
            return "原条目待核实，不能通过草案升格改为 verified: true"
    if risky(case) or risky(before):
        for branch in [case, *(case.get("variants") or [])]:
            for action in branch.get("actions", []):
                if action.get("severity") != "data-loss-risk" or action.get("do") != STOP:
                    return f"高风险条目只允许以下处置：{STOP}"
    return None


def replay_pairs(left, right):
    """每个方向、每个分支只报告首个命中的样本编号，不输出现场日志。"""
    for matcher, sampled in ((left, right), (right, left)):
        for branch in ("primary", "fallback"):
            pattern = matcher["signature"].get(branch)
            if not pattern:
                continue
            rx = re.compile(pattern)
            for i, sample in enumerate(sampled["sample_log"], 1):
                if rx.search(sample):
                    yield f"{matcher['id']}.{branch} 命中 {sampled['id']} 的样本 {i}"
                    break


def promote(draft_path: Path, root: Path, domain_name: str, *, check_only=False,
            update=False, allow_duplicate=False, expected=None, expected_target=None,
            report=None, reviewed_hits=None):
    if not draft_path.is_file():
        return _fail(f"草案不存在：{draft_path}")
    name = draft_path.name
    if not name.endswith(DRAFT_SUFFIX):
        return _fail(f"草案文件名应为 <id>{DRAFT_SUFFIX}：{name}")
    expected_id = name[: -len(DRAFT_SUFFIX)]
    try:
        doc = yaml.safe_load(draft_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return _fail(f"草案 YAML 解析失败：{exc}")
    if not isinstance(doc, dict):
        return _fail("草案顶层不是映射")
    doc.pop("draft", None)
    cases = doc.get("cases")
    if not isinstance(cases, list) or len(cases) != 1 or not isinstance(cases[0], dict):
        return _fail("草案的 cases 必须恰有一条记录")
    case = cases[0]
    cid = str(case.get("id") or "")
    layer = str(case.get("category") or "")
    if not cid or cid != expected_id or Path(cid).name != cid or cid in (".", ".."):
        return _fail(f"条目 id {cid!r} 与草案文件名 {expected_id!r} 不一致")
    domains = _domains.load_registry(root)
    dom = _domains.lookup(domains, domain_name)
    if not dom:
        return _fail(f"domains.yaml 里没有域 {domain_name!r}")
    schema = _domains.load_entry_schema(root, dom)
    layers = (schema.get("category") or {}).get("values") or []
    if not layers or layer not in layers:
        return _fail(f"层级 {layer!r} 不在域声明的取值里：{layers}")
    target_rel = f"{domain_name}/{layer}/{cid}.yaml"
    target = root / "knowledge" / target_rel
    if not target.resolve().is_relative_to((root / "knowledge" / domain_name).resolve()):
        return _fail("目标不在本域知识目录")
    if target.exists() and not update:
        return _fail(f"目标已存在：knowledge/{target_rel}（修订请加 --update）")
    if update and not target.is_file():
        return _fail(f"修订目标不存在：knowledge/{target_rel}")
    if expected is not None and doc != expected:
        return _fail("草案与已批准的版本不同，请重评")

    tmp = _prepare_temp(root, domain_name, doc, target_rel)
    try:
        entries = []
        problems, warnings = check(tmp, entries=entries)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if problems:
        print("草案没过校验：", file=sys.stderr)
        for p in problems:
            print(f"  ✗ {p}", file=sys.stderr)
        return 1
    if error := _policy_error(case, target, update):
        return _fail(error)
    dup = [w for w in warnings if "signature.primary 相同" in w]
    if dup and not allow_duplicate:
        if report is not None:
            report["duplicates"] = dup
        print("草案与既有条目签名相同：", file=sys.stderr)
        for w in dup:
            print(f"  ✗ {w}", file=sys.stderr)
        print("  合并到既有条目，或确认要保留两条时加 --allow-duplicate。", file=sys.stderr)
        return 1
    for w in warnings:
        if w not in dup:
            print(f"  ⚠ {w}")
    hits = []
    for where, other in entries:
        if where == f"knowledge/{target_rel}":
            continue
        if other["id"] == cid:
            return _fail(f"编号 {cid} 已用于其他层级：{where}")
        for hit in replay_pairs(case, other):
            hits.append(hit)
            print(f"  ⚠ 核对冲突：{hit}（{where}）。请核对告警码和处置条件。")
    if report is not None:
        report.update(hits=hits, warnings=[w for w in warnings if f"knowledge/{target_rel}#" in w])
    if reviewed_hits is not None and set(hits) - set(reviewed_hits):
        return _fail("出现尚未人工核对的交叉命中，请重新审核")
    if expected_target is not None and (not target.exists() or target.read_bytes() != expected_target):
        return _fail("修订目标在审核后有变化，请重评")
    if check_only:
        print(f"草案通过校验；目标将是 knowledge/{target_rel}")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    if update:
        atomic_write_text(target, text)
    else:
        with target.open("x", encoding="utf-8") as stream:
            stream.write(text)
    action = "已更新" if update else "已写入"
    print(f"{action} knowledge/{target_rel}")
    print("下一步：git add 该文件并开 PR；索引由主干重建 job 生成，本地预览跑 "
          "`python3 scripts/rebuild_generated.py --check`（会写生成物，看完还原）。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="升格硬件条目草案")
    ap.add_argument("draft", help=f"草案路径，形如 postmortems/inbox/<id>{DRAFT_SUFFIX}")
    ap.add_argument("--root", default=None, help="仓库根（默认本脚本上一级）")
    ap.add_argument("--domain", default="hardware", help="域名（默认 hardware）")
    ap.add_argument("--check", action="store_true", help="只校验，不写文件")
    ap.add_argument("--update", action="store_true", help="覆盖已有条目（修订）")
    ap.add_argument("--allow-duplicate", action="store_true", help="允许与既有条目同签名")
    args = ap.parse_args()
    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent.parent
    draft = Path(args.draft)
    if not draft.is_absolute():
        draft = (Path.cwd() / draft).resolve()
    return promote(draft, root, args.domain, check_only=args.check, update=args.update,
                   allow_duplicate=args.allow_duplicate)


if __name__ == "__main__":
    raise SystemExit(main_entry(main))
