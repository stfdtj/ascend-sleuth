#!/usr/bin/env python3
"""预览、执行人工确认过的条目决定。"""
import argparse
from pathlib import Path

import yaml

import _domains
from _cli import main_entry
from groom_common import (
    ENTRY_WRITES, assessment_path, draft_source_sha, find_drafts, groom_domains,
    load_assessment, load_yaml, now_iso, repo_root, run_git, shared_inbox,
)
from groom_signature import LABELS, changed_inputs, content_sha, inspect_entry, local_record, read_entry, require_review
from groom_status import require_current
from promote_entry_draft import promote


def finish_local(inbox, draft, doc, apply, root):
    """只有本地终态才移出队列，原稿、复盘和批准均可找回。"""
    from groom_close_draft import append_log
    from groom_close_after_merge import _archive_verified
    human = doc["human_decision"]
    choice = human["decision"]
    key = draft.key
    if choice == "software":
        case_key = human["note"].strip()
        if not any(not d.is_entry and d.key == case_key for d in find_drafts(inbox)):
            raise ValueError("请先准备软件草稿，--note 填写软件草稿键")
    if choice not in ("unchanged", "reject", "software", "missing_entry"):
        raise ValueError("暂缓或未批准的草案保留在队列")
    if not apply:
        print(f"确认后将移到本地 .done/{key}，不提交知识改动")
        return
    marker = {"draft": key, "human_decision": choice, "assessment_id": doc["assessment_id"],
              "assessed_content_sha256": doc["content_binding"]["sha256"],
              "human_decision_assessment_id": human["assessment_id"],
              "human_decision_content_sha256": human["content_sha256"]}
    with _archive_verified(inbox, marker) as moved:
        if choice == "missing_entry":
            from evolve_intake import record
            check = doc["assessment"]["check"]
            signal = record(root, signal="missing-entry", signal_text="设备面缺条目",
                            target=f"knowledge/{draft.domain}", source="knowledge-groom",
                            evidence=f"设备面缺少可回放的签名，关键词 {check['keyword']}",
                            trajectory=[check["url"]])
            if not signal["path"]:
                raise ValueError("当前配置关闭了信号记录，保留草案")
            print(f"信号已记录在 {signal['path']}")
        path = assessment_path(inbox, key)
        saved = inbox / ".done" / key / "assessment.yaml"
        path.rename(saved)
        try:
            append_log(inbox, {**marker, "at": now_iso(), "status": "closed",
                               "mode": "local-entry", "moved": moved + [str(saved)]})
        except Exception:
            saved.rename(path)
            raise
    print(f"{key} 已结束待审，原稿与复盘保留在本地")


def execute(root, key, apply):
    inbox = shared_inbox(root)
    draft = next((d for d in find_drafts(inbox) if d.key == key and d.is_entry), None)
    doc = load_assessment(inbox, key)
    human = doc.get("human_decision") or {}
    decision = human.get("decision")
    if (not draft or not doc.get("human_decision_valid") or not doc.get("assessment_id")
            or human.get("assessment_id") != doc["assessment_id"]
            or human.get("content_sha256") != doc["content_binding"]["sha256"]
            or decision not in doc["assessment"]["choices"]
            or draft_source_sha(draft) != doc.get("source_sha256")):
        raise ValueError("未批准，或草案、复盘、审核结果已有变化")
    base = require_current(root, inbox, key)
    if decision == "unchanged":
        require_review(doc, draft)
        target = root / doc["assessment"]["check"]["target"]
        if not target.is_file() or content_sha(load_yaml(target)) != human["content_sha256"]:
            raise ValueError("原条目已变化或不存在，请重新审核")
    if decision not in ENTRY_WRITES:
        return finish_local(inbox, draft, doc, apply, root)
    marker = local_record(doc, draft)
    data, case, local = read_entry(draft)
    check = doc["assessment"]["check"]
    if changed_inputs(root, base, "HEAD", draft.domain):
        raise ValueError("工作目录的知识版本或规则与审核基准不符")
    paths = ["domains.yaml", _domains.lookup(groom_domains(), draft.domain)["pack"], marker["target_path"]]
    if run_git(["diff", "--name-only", "HEAD", "--", *paths], cwd=root).stdout.strip():
        raise ValueError("工作目录内的域规则或目标已有修改")
    update = decision == "update"
    target = root / marker["target_path"]
    before = target.read_bytes() if update else None
    actual = inspect_entry(root, draft, data, case, local)
    if (actual["operation"] != decision or actual["target_sha256"] != marker["target_sha256"]
            or set(actual["hits"]) - set(check["hits"])
            or set(actual["warnings"]) - set(check["warnings"])
            or local_record(load_assessment(inbox, key), draft) != marker):
        raise ValueError("目标、冲突或批准发生变化，请重审")
    if not apply:
        print(f"预览通过，将{LABELS[decision]} {target}。确认写入时加 --apply。")
        return
    if promote(draft.case_path, root, draft.domain, update=update,
               expected=data, expected_target=before, reviewed_hits=check["hits"]):
        raise ValueError("写入检查未通过，保留草案")


def main():
    parser = argparse.ArgumentParser(description="预览或执行已经批准的条目决定。默认只读。")
    parser.add_argument("--draft-key", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        execute(repo_root(Path.cwd()), args.draft_key, args.apply)
    except (ValueError, OSError, RuntimeError, KeyError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main_entry(main))
