#!/usr/bin/env python3
"""DSH 每周自动沉淀。只从已评估的草稿构造提交，不读取用户的暂存区。"""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode

import yaml

import _pr_status as prs
import _settings
import groom_recheck
import route_check
from _cli import main_entry
from _kb_sync import deployment_sync_mode
from groom_decision import automatic_hold, sensitive
from exec_log_path import log_lock
from groom_common import (
    CANONICAL_CONTENT_FIELDS, assessment_action, assessment_matches_draft, atomic_write_text, canonical_case_content,
    draft_cases, dump_json, dump_yaml, find_drafts, load_assessment, load_json, repo_root,
    shared_inbox, stable_sha, weekly_source,
)
from verify_pr_body import detect_template, REQUIRED_SECTIONS


class Blocked(RuntimeError):
    """可直接显示在设置页上的原因，不回显命令、凭据或材料。"""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def run(root, *args, data=None, env=None):
    try:
        result = subprocess.run(args, cwd=root, capture_output=True, encoding="utf-8",
                                errors="replace", timeout=120, input=data, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise Blocked(f"{Path(args[0]).name} 不可用或超时") from None
    if result.returncode:
        raise Blocked(f"{Path(args[0]).name} {Path(args[1]).name} 失败，请检查配置、权限和网络")
    return result.stdout.strip()


def script(root, name, *args):
    return json.loads(run(root, sys.executable, str(root / "scripts" / name), *args, "--json"))


def git(root, *args, **kw):
    return run(root, "git", *args, **kw)


def remote_label(url, name):
    parsed = prs.parse_remote_url(re.split(r"[?#]", url, maxsplit=1)[0])
    return f"{parsed['host']}/{parsed['repo']}" if parsed["host"] else name


def list_sources(root):
    """只读本机远端和跟踪分支。无跟踪记录时仍可手填分支。"""
    remotes = {name: dict(name=name, repo=remote_label(url, name), base="main", branches=[])
               for name, url in prs._git_remotes(root)}
    refs = git(root, "for-each-ref", "--format=%(refname:strip=2) %(symref:strip=2)", "refs/remotes")
    for row in refs.splitlines():
        ref, _, head = row.partition(" ")
        name, _, branch = ref.partition("/")
        if name in remotes and branch:
            if branch != "HEAD":
                remotes[name]["branches"].append(branch)
            elif head.startswith(name + "/"):
                remotes[name]["base"] = head[len(name) + 1:]
    return list(remotes.values())


def local_target(root):
    require(deployment_sync_mode(root) != "offline", "离线部署无法获取整理所需的最新知识库快照")
    settings, _, problem = _settings.load_settings(root)
    require(not problem, "无法读取知识库设置，请检查配置文件")
    source = weekly_source(shared_inbox(root))
    t = None if source else settings.get("target") or _settings.normalize_target(prs.load_ledger(root).get("target"))
    source = source or t or settings["sync"]
    remote, base = source["remote"], source.get("base") or source.get("branch")
    require(re.fullmatch(r"\w[\w.+-]*", remote) and re.fullmatch(r"\w[\w.+/-]*", base),
            "请检查远端和目标分支名称")
    git(root, "check-ref-format", "refs/heads/" + base)
    try:
        url = git(root, "remote", "get-url", "--all", remote)
    except Blocked:
        raise Blocked("找不到知识库远端，请在「知识库」页核对远端设置") from None
    require(url and "\n" not in url and (not t or url == t["url"]),
            "知识库远端地址已变化或有多个地址，请核对设置")
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                         r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?", url)
    publishable = match and match[1].split("/")[1] not in (".", "..") and (
        not t or (t["source"] == "user" and t["platform"] == "github"))
    return dict(remote=remote, base=base, repo=match[1] if publishable else None, url=url, root=str(root))


def weekly_target(root, local_only=False):
    target = local_target(root)
    if target["repo"] and not local_only:
        try:
            return GitHub(root, target).target
        except (Blocked, ValueError, KeyError, TypeError, AttributeError):
            pass  # 没有推送权限、未登录或无法确认账号时仍可整理。
    # 不把内网远端 URL 中的凭据写进授权。地址改变仍需重新确认。
    url = target.pop("url")
    return dict(target, repo=remote_label(url, target["remote"]), localOnly=True, remoteId=stable_sha(url))


class GitHub:
    """Git 和 PR 使用同一次认证。只允许向 GitHub 的已确认仓库创建新分支。"""

    def __init__(self, root, target=None):
        self.root = root
        target = target or local_target(root)
        require(target["repo"] and git(root, "remote", "get-url", "--push", "--all", target["remote"]) == target["url"],
                "该远端不支持自动提交或推送地址不一致")
        token = run(root, "gh", "auth", "token", "--hostname", "github.com")
        require(token, "请先登录 GitHub CLI")
        self.env = dict(os.environ, GH_TOKEN=token, GH_HOST="github.com", GH_PROMPT_DISABLED="1",
                        GIT_TERMINAL_PROMPT="0")
        self.path = "repos/" + target["repo"]
        account = self.api("user")
        info = self.api(self.path)
        require(info["full_name"].lower() == target["repo"].lower()
                and info.get("permissions", {}).get("push") is True
                and re.fullmatch(r"[A-Za-z0-9-]+", account["login"]),
                "请核对 GitHub 仓库和账号的推送权限")
        self.target = dict(target, login=account["login"], userId=account["id"], repoId=info["id"])

    def api(self, path):
        return json.loads(run(self.root, "gh", "api", "--hostname", "github.com", path, env=self.env))

    def check(self, grant):
        require(GitHub(self.root).target == self.target == grant["target"],
                "提交目标或 GitHub 账号已改变，请重新开启自动沉淀")
        current = load_json(shared_inbox(self.root) / ".groom" / "autoclose-config.json")
        require(current.get("enabled") is True and current.get("weekly") == grant,
                "自动沉淀授权已撤销或变更")

    def fetch(self):
        t = self.target
        ref = f"refs/remotes/{t['remote']}/{t['base']}"
        git(self.root, "fetch", "--no-tags", "--no-recurse-submodules", t["remote"],
            f"refs/heads/{t['base']}:{ref}", env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        commit = git(self.root, "rev-parse", "--verify", ref + "^{commit}")
        require(self.api(self.path + "/git/ref/heads/" + t["base"])["object"]["sha"] == commit,
                "目标分支有更新，请重试")
        return commit

    def find(self, branch, head, original=None):
        target = original or self.target
        repo = target["repo"]
        require(re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo), "原仓库名称无效")
        if original:
            require(self.api("repos/" + repo)["id"] == target["repoId"], "原仓库身份已变化，保留提交记录")
        query = urlencode(dict(state="all", head=repo.split("/")[0] + ":" + branch))
        rows = self.api("repos/" + repo + "/pulls?" + query)
        require(isinstance(rows, list) and len(rows) <= 1, "无法唯一确认原 PR")
        if not rows:
            return None
        pr = rows[0]
        url = f"https://github.com/{repo}/pull/{int(pr['number'])}"
        require(pr["head"]["ref"] == branch and (original or pr["head"]["sha"] == head)
                and pr["head"]["repo"]["id"] == pr["base"]["repo"]["id"] == target["repoId"]
                and pr["base"]["ref"] == target["base"]
                and pr["user"]["id"] == target["userId"] and pr["html_url"].lower() == url.lower(),
                "已有 PR 与本次提交不一致，请手动核对原 PR")
        return url

    def push(self, branch, head, grant):
        ref = "refs/heads/" + branch
        url = "https://github.com/" + self.target["repo"] + ".git"
        # 空的 lease 仅允许新建。独立裸仓隔离用户的 pushurl、hooks、镜像配置与凭据助手。
        objects = git(self.root, "rev-parse", "--path-format=absolute", "--git-path", "objects")
        env = {k: v for k, v in self.env.items() if not k.startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "--bare", "--template=", env=env)
            existing = git(tmp, "-c", "credential.helper=!gh auth git-credential",
                           "ls-remote", url, ref, env=env)
            if existing:
                require(existing == f"{head}\t{ref}", "专用分支已有其他提交，请手动核对")
                return
            self.check(grant)
            git(tmp, "-c", "credential.helper=!gh auth git-credential", "push",
                f"--force-with-lease={ref}:", url, f"{head}:{ref}", env=env)

    def create(self, branch, head, body, risks, grant):
        require(self.api(self.path + "/git/ref/heads/" + branch)["object"]["sha"] == head,
                "专用分支已改变，停止创建 PR")
        self.check(grant)
        # 显式给出 --head，gh 不会推送当前检出。仅创建，不编辑已有 PR 或自动合入。
        run(self.root, "gh", "pr", "create", "--repo", self.target["repo"],
            "--base", self.target["base"], "--head", branch, "--title", "本周诊断经验",
            "--body-file", "-", *(["--label", "kb/high-risk"] if risks else []),
            data=body, env=self.env)


def sanitized(text):
    require(not sensitive(text), "提交内容可能含敏感信息，请手动脱敏")


# 只接收案例字段。评分覆盖、原始材料、自定义扩展都须人工检查。
CASE_FIELDS = (set(CANONICAL_CONTENT_FIELDS) - {"postmortem_text"}) | {
    "id", "title", "investigation_quality", "source_session", "source_ref", "validation_record",
    "rollback", "next_on_fail", "references", "upstream", "ref_knowledge", "related_entries",
}


def check_route(root, base, path, case):
    tree = yaml.safe_load(git(root, "show", f"{base}:triage-tree.yaml"))
    workload, expected = route_check.case_workload_type_and_nature(root / path, root)
    branches = route_check.effective_branches(tree["natures"], workload, workload_types=tree["workload_types"])
    hits, broken = route_check.hits_for(route_check.case_text(case), branches)
    require(branches and not broken and (not expected or (hits and hits[0][0] == expected)),
            "请手动核对案例路由并补齐必要的词表")


def prepare(root, base, target, draft, item):
    key = item["draft_key"]
    doc = load_assessment(shared_inbox(root), key)
    action = assessment_action(doc)
    prov = doc.get("provenance") or {}
    require(action in ("new_pattern", "variant") and doc.get("draft") == key
            and doc.get("review_state") == "ready" and not doc.get("submission")
            and doc["assessment"].get("disposition") == "ready"
            and doc.get("source_sha256") and prov.get("snapshot_authoritative") is True
            and prov.get("binding_ok") is True
            and prov.get("target_ref") == f"refs/remotes/{target['remote']}/{target['base']}",
            "草稿未就绪或评估目标已变")
    cases = draft_cases(draft)
    require(len(cases) == 1 and assessment_matches_draft(draft, cases[0], doc)
            and cases[0].get("source_session") == item["session_id"], "草稿已变或来源不符")
    reason = automatic_hold(cases[0])
    require(not reason, reason)
    case = {k: v for k, v in cases[0].items()
            if k not in ("created_at", "novelty", "covered_by", "variant_of")}
    require(set(case) <= CASE_FIELDS, "含有需手动核对的案例字段")
    cid = case.get("id") if action == "new_pattern" else doc["assessment"]["candidate_case"]
    require(isinstance(cid, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", cid), "案例编号不可用")
    path = groom_recheck.find_case_file(root, base, cid)
    if action == "new_pattern":
        require(not path, "目标已有同名案例")
        ns = re.search(r"(?m)^#\s*建议命名空间[：:]\s*(?:knowledge/)?([\w./-]+)",
                       draft.case_path.read_text(encoding="utf-8"))
        require(ns, "新增案例缺建议命名空间")
        namespace = ns[1].rstrip("/")
        if namespace == "common":
            namespace += "/" + case["category"]
        path = f"knowledge/{namespace}/{cid}.yaml"
    require(path and re.fullmatch(r"knowledge/(?:common|(?:training|inference)/[A-Za-z0-9_-]+)"
                                  r"/[A-Za-z0-9_-]+/" + re.escape(cid) + r"\.yaml", path),
            "案例路径超出授权范围")
    if action == "variant":
        case["id"] = cid
        old = yaml.safe_load(git(root, "show", f"{base}:{path}"))["cases"]
        require(len(old) == 1 and old[0]["id"] == cid and set(old[0]) <= set(case),
                "原案例无法唯一匹配或更新丢失字段")
        if canonical_case_content(old[0]) == canonical_case_content(case):
            return None
    else:
        git(root, "cat-file", "-e", f"{base}:{path.rsplit('/', 1)[0]}")
    check_route(root, base, path, case)
    content = dump_yaml({"cases": [case]})
    sanitized(content)
    return action, path, content


def make_commit(root, base, files, target, timestamp):
    # 从目标树开临时索引，避开 HEAD、工作区、暂存区和 clean 过滤器。
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git(root, "read-tree", base, env=env)
        for path, content in files.items():
            # 只写 UTF-8/LF，避开 Windows 文本管道的换行转换。
            source = Path(tmp) / "case.yaml"
            source.write_bytes(content.encode("utf-8"))
            blob = git(root, "hash-object", "-w", "--no-filters", str(source))
            git(root, "update-index", "--add", "--cacheinfo", "100644", blob, path, env=env)
        tree = git(root, "write-tree", env=env)
        for role in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{role}_NAME"] = target["login"]
            env[f"GIT_{role}_EMAIL"] = f"{target['userId']}+{target['login']}@users.noreply.github.com"
            env[f"GIT_{role}_DATE"] = f"{timestamp} +0000"
        head = git(root, "commit-tree", tree, "-p", base, "-m", "knowledge: 本周诊断经验", env=env)
        changed = git(root, "diff", "--no-renames", "--name-only", base, head).splitlines()
        require(set(changed) == set(files), "实际提交范围不符")
        return head


def review(root, base, head, keys):
    findings, result = groom_recheck.check_local(keys, root, base, head)
    errors = [f["code"] for f in findings if f["severity"] == "error"]
    records = result["submissions"]
    require(not errors and len(records) == len(keys)
            and all(r["validation"]["gate"] == "pass" for r in records),
            "提交复核未通过，请手动检查 " + ("、".join(sorted(set(errors))) or "闭环证据"))
    risks = sorted({risk for r in records for risk in r.get("risk_flags", [])})
    lines = []
    for row in result["pr_preview"]:
        title, summary, reason = (str(row[k]).strip() for k in ("title", "summary", "reason"))
        require(title and summary and reason, "缺少改动说明或证据")
        basis = load_assessment(shared_inbox(root), row["draft"])["assessment"]["basis"]
        label = "新增" if row["action"] == "new_pattern" else "更新"
        facts = [summary, reason, basis.get("same_cause"), basis.get("distinguish")]
        detail = "。".join(dict.fromkeys(s.strip().rstrip("。") for s in facts if s))
        lines.append(f"- {label} {row['case_id']} {title.rstrip('。')}。{detail}。")
    require(len(lines) == len(keys), "提交清单不完整")
    body = "## 背景与动机\n\n本周从已闭环的诊断中整理出以下案例，供后续排查同类问题时核验。\n\n"
    body += ("## 变更依据" if risks else "## 初筛结论") + "\n\n" + "\n".join(lines)
    body += ("\n\n## 脱敏自查\n\n已检查常见凭据和内网地址。请复核客户名、日志与集群信息。"
             "\n\n## 完整性\n\n已核对来源、内容增量、案例结构和路由。")
    if risks:
        body += ("\n\n## 触发条件\n\n" + "、".join(risks)
                 + "\n\n## 双签\n\n请领域负责人和体系维护人分别审核。"
                   "\n\n## 影响与回退\n\n变更会影响上述案例的诊断建议。如有误，请回退本次提交。")
    sanitized(body)
    template = detect_template(body)
    require(template and all(f"## {name}" in body for name in REQUIRED_SECTIONS[template]),
            "请人工核对 PR 正文模板")
    return body, risks, {r["draft"]: r["assessment_id"] for r in records}


def ready(root):
    payload = script(root, "sediment_auto.py", "--ready", "--repo", str(root))
    require(payload.get("ok") is not False and isinstance(payload.get("items"), list),
            "无法确认自动草稿清单")
    entries = {}
    for row in payload["items"]:
        item = {k: row[k] for k in ("draft_key", "session_id", "fingerprint")}
        key = item["draft_key"]
        require(all(isinstance(v, str) and v.strip() for v in item.values()) and key not in entries
                and all(re.fullmatch(r"[\w][\w.-]*", v) for v in (item["session_id"], key)),
                "自动草稿清单缺失或重复")
        entries[key] = item
    return entries


def pending_case_ids(inbox, ledger):
    """同一个案例可能从不同诊断起草。已有提交仍在审核时，保留后来的草稿。"""
    pending = set()
    for key, entry in ledger.items():
        if entry.get("state") not in ("open", "unknown"):
            continue
        submission = load_assessment(inbox, key).get("submission") or {}
        cid = submission.get("submitted_case_id") or submission.get("case_id")
        if cid:
            pending.add(cid)
    return pending


def register(root, target, attempt, url):
    keys = list(attempt["items"])
    findings, result = groom_recheck.check_local(keys, root, attempt["base"], attempt["head"])
    records = result["submissions"]
    ledger = prs.load_ledger(root)["prs"]
    require({r["draft"]: r["assessment_id"] for r in records} == attempt["assessments"]
            and all(k not in ledger or ledger[k].get("url") == url for k in keys),
            "评估或提交记录已改变，请手动补录")
    require(not any(f["severity"] == "error" for f in findings) and len(records) == len(keys),
            "绑定提交失败，等待补录")
    for record in records:
        groom_recheck.record_submission(shared_inbox(root), record, replace=False)
        save_link(root, record["draft"], url, target, record)


def save_link(root, key, url, target=None, record=None):
    """新登记和中断补录都只写空位。只有通过提交复核的记录才绑定评估。"""
    before = prs.ledger_sha256(root)
    previous = prs.load_ledger(root)["prs"].get(key)
    if previous is not None:
        require(previous.get("url") == url and (not record or previous.get("submission_id") == record["submission_id"]),
                "已有其他登记，请核对原 PR")
        return
    args = []
    if record:
        args = ["--remote", target["remote"], "--head", record["head_commit"],
                "--submission-id", record["submission_id"], "--base", f"{target['remote']}/{target['base']}"]
    saved = script(root, "pr_status.py", "--root", str(root), "--set", "--draft", key,
                   "--url", url, "--expect-sha256", before or "", *args)
    require(saved["ok"], "PR 登记失败，等待补录")


def resolve_attempt(root, receipt, attempt, head, week):
    """用户明确结束指定尝试。只补录 PR 地址，不把新评估绑定到旧提交。"""
    require(not attempt.get("done") and re.fullmatch("[0-9a-f]{40}", head)
            and attempt.get("head") == head, "待处理的提交已变化，请刷新")
    target = attempt["target"]
    url = GitHub(root).find(f"kb/{target['login']}/sediment-{head[:16]}", head, target)
    if not url:
        atomic_write_text(receipt, dump_json({"abandoned": head}))
        return {"summary": "未查到 PR，已结束本次尝试。远端分支和本地草稿均保留，可按最新目标重试"}
    for key in attempt["items"]:
        save_link(root, key, url)
    atomic_write_text(receipt, dump_json({"done": week, "url": url}))
    return {"summary": "已补录原 PR 链接，草稿保留待人工核对", "url": url}


def publish(root, grant_id, resolve_head=None):
    inbox = shared_inbox(root)
    receipt = inbox / ".groom" / "weekly-attempt.json"
    with log_lock(receipt) as locked:
        require(locked, "没有取得发布锁")
        config = load_json(inbox / ".groom" / "autoclose-config.json")
        grant = config.get("weekly") or {}
        require(config.get("enabled") is True and grant_id and grant.get("id") == grant_id
                and grant.get("provider") and grant.get("model"), "未开启自动沉淀")
        require(not grant["target"].get("localOnly"), "仅授权本地整理，未授权自动提交")
        # 只保留上次提交凭据，不另存草稿队列。上次登记不完整时先查原 PR。
        attempt = load_json(receipt) if receipt.exists() else {}
        week = list(date.today().isocalendar()[:2])
        if resolve_head is not None:
            return resolve_attempt(root, receipt, attempt, resolve_head, week)
        if attempt.get("abandoned"):
            attempt = {}
        if attempt.get("done"):
            if attempt["done"] == week:
                return {"summary": "本周已提交", "url": attempt["url"]}
            attempt = {}
        items = ready(root)
        if not items and not attempt:
            return {"summary": "没有可提交的增量"}
        gh = GitHub(root)
        target = gh.target
        require(target == grant["target"] == attempt.get("target", target), "请核对上次提交目标与账号")
        url = None
        if attempt:
            head = attempt["head"]
            require(all(re.fullmatch("[0-9a-f]{40}", attempt[key]) for key in ("head", "base", "parent")),
                    "提交凭据损坏")
            branch = f"kb/{target['login']}/sediment-{head[:16]}"
            url = gh.find(branch, head)
            if not url:
                require(all(items.get(k) == v for k, v in attempt["items"].items()),
                        "上次待提交的草稿已变，请手动核对")
                items = attempt["items"]
        if not url:
            base = gh.fetch()
            parent = attempt.get("parent", base)
            git(root, "merge-base", "--is-ancestor", parent, base)
            drafts = {d.key: d for d in find_drafts(inbox)}
            batch, files, skipped = {}, {}, []
            waiting = 0
            action = None
            ledger = prs.load_ledger(root)["prs"]
            pending = pending_case_ids(inbox, ledger)
            for key, item in items.items():
                if key in ledger or key not in drafts:
                    continue
                try:
                    change = prepare(root, parent, target, drafts[key], item)
                except Blocked as exc:
                    skipped.append(str(exc))
                    continue
                if not change:
                    continue
                kind, path, content = change
                if action and kind != action:
                    continue
                if path in files or Path(path).stem in pending:
                    waiting += 1
                    continue
                action = kind
                files[path], batch[key] = content, item
                if len(batch) == 15:
                    break
            require(not attempt or batch == items, "待提交内容已变，请手动核对")
            if not batch:
                if skipped:
                    raise Blocked(skipped[0])
                if waiting:
                    return {"summary": f"{waiting} 份草稿涉及在审案例，保留待复核"}
                return {"summary": "没有可提交的增量"}
            stamp = attempt.get("timestamp", int(time.time()))
            head = make_commit(root, parent, files, target, stamp)
            require(head == attempt.get("head", head), "上次待推送的内容已变")
            branch = f"kb/{target['login']}/sediment-{head[:16]}"
            keys = list(batch)

            def checked():
                if base != parent:
                    for path, content in files.items():
                        check_route(root, base, path, yaml.safe_load(content)["cases"][0])
                body, risks, assessments = review(root, base, head, keys)
                require(assessments == attempt.get("assessments", assessments), "评估已改变，停止发布")
                current = ready(root)
                latest = prs.load_ledger(root)["prs"]
                require(all(current.get(k) == v for k, v in batch.items())
                        and not set(keys).intersection(latest)
                        and not pending_case_ids(inbox, latest).intersection(Path(p).stem for p in files),
                        "草稿已改变或已登记 PR")
                return body, risks, assessments

            _, _, assessments = checked()
            if not attempt:
                require(not gh.find(branch, head), "专用分支已有关联 PR，停止发布")
            attempt = dict(items=batch, head=head, parent=parent, base=base, target=target, timestamp=stamp,
                           remaining=len(items) - len(batch), assessments=assessments)
            atomic_write_text(receipt, dump_json(attempt))
            gh.push(branch, head, grant)
            base = gh.fetch()
            body, risks, _ = checked()
            attempt["base"] = base
            atomic_write_text(receipt, dump_json(attempt))
            url = gh.find(branch, head)
            if not url:
                gh.create(branch, head, body, risks, grant)
                url = gh.find(branch, head)
                require(url, "尚未查到创建的 PR，等待补录")
        register(root, target, attempt, url)
        atomic_write_text(receipt, dump_json({"done": week, "url": url}))
        summary = f"已登记 {len(attempt['items'])} 份案例"
        if attempt.get("remaining"):
            summary += f"，另有 {attempt['remaining']} 份留在本地"
        return {"summary": summary, "url": url}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--json", action="store_true")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--target", action="store_true")
    group.add_argument("--list-sources", action="store_true", help="列出本机远端和已知分支，不连接远端")
    parser.add_argument("--local-only", action="store_true", help="核对本地整理的远端，不查询发布账号")
    group.add_argument("--grant")
    parser.add_argument("--resolve-attempt", metavar="HEAD", help="只核对原 PR，补录链接或结束未建 PR 的尝试")
    args = parser.parse_args()
    if args.local_only and not args.target:
        parser.error("--local-only 只能用于核对目标")
    try:
        root = repo_root(Path(args.repo).resolve())
        if args.list_sources:
            result = {"remotes": list_sources(root)}
        elif args.target:
            result = {"target": weekly_target(root, args.local_only)}
        else:
            result = publish(root, args.grant, args.resolve_attempt)
        print(dump_json(dict(ok=True, **result)))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, (Blocked, groom_recheck.SubmissionConflict)) else f"自动发布未完成（{type(exc).__name__}）"
        print(dump_json(dict(ok=False, message=reason)))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main_entry(main))
