"""按域包审核签名条目。证据判断由审核人提供，写入动作由检查结果决定。"""
import io
import re
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml

import _domains
from groom_common import (
    ENTRY_WRITES, SCHEMA_ASSESSMENT, draft_source_sha, groom_domains,
    load_yaml, normalize_commit, now_iso, run_git,
    sha256_full, short_sha, stable_sha,
)
from groom_causality import (
    CAUSAL_LEVELS, REVIEW_SCHEMA, causal_level, claim_issues, evidence_feedback, feedback_lines,
    link_reasons, numbered_sources,
    resolve_evidence, review_sources, source_hashes, source_questions, source_texts,
)
from promote_entry_draft import STOP, promote, replay_pairs, risky

LABELS = {"add": "新增条目", "update": "修订指定条目", "unchanged": "无需改动，结束待审",
          "defer": "暂缓补证", "reject": "拒绝草案", "software": "转软件案例审核",
          "missing_entry": "记录缺条目信号", "confirm_scope": "确认本次适用范围，再试检"}


def content_sha(doc):
    # 日期可能是 YAML date。保留类型，列表按原顺序，忽略映射顺序和排版。
    return sha256_full(yaml.safe_dump(doc, sort_keys=True, allow_unicode=True))


def read_entry(draft):
    try:
        doc = load_yaml(draft.case_path)
    except yaml.YAMLError as exc:
        raise ValueError("条目草案 YAML 无法解析，请修正后重审") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("cases"), list) or len(doc["cases"]) != 1:
        raise ValueError("条目草案必须包含且只包含一个 cases 元素")
    local = doc.pop("draft", {})
    case = doc["cases"][0]
    if not isinstance(local, dict) or not isinstance(case, dict):
        raise ValueError("draft 和条目必须是映射")
    return doc, case, local


def entry_texts(draft, case):
    # 只允许当前域声明的复盘。软件和硬件可以同名，但不共享默认的 .md。
    reports = [draft.postmortem_path] if draft.postmortem_path else []
    return source_texts(draft.case_path, case, entry_reports=reports)


def entry_claims(case):
    """按原顺序展开各平台的处置。样本用于签名回放，不能给自己的根因作证。"""
    claims = {}
    variants = case.get("variants") or []
    for i, branch in enumerate([case, *(variants if isinstance(variants, list) else [])]):
        if not isinstance(branch, dict):
            continue
        prefix = f"variants.{i}." if i else ""
        for field in ("symptoms", "cause", "actions"):
            if i and field not in branch:
                continue
            value = branch.get(field)
            if not isinstance(value, list):
                value = [value]
            if field == "actions":
                value = [a.get("do") for a in value if isinstance(a, dict)]
            claims[prefix + field] = [v for v in value if isinstance(v, str) and v.strip()]
    return claims


def make_order(draft, meta):
    root = Path(meta["worktree"])
    dom = _domains.lookup(_domains.load_registry(root), draft.domain)
    # 已部署的旧域包可能尚无 groom 段。文件名和写入器按当前工具配置，
    # 域根、规则、知识条目仍必须来自评估提交。
    cfg = _domains.lookup(groom_domains(), draft.domain)["groom"]
    pack = _domains.pack_dir(root, dom)
    rules, errors = {}, []
    if not pack or not pack.resolve().is_relative_to(root.resolve()) or dom.get("groom", cfg) != cfg:
        errors.append("快照缺域包或 Groom 配置与当前工具版本不符")
    else:
        for name in cfg["rules"]:
            path = pack / name
            if not path.is_file():
                errors.append(f"快照缺审核规则 {path}")
            else:
                rules[path.relative_to(root).as_posix()] = sha256_full(path.read_text(encoding="utf-8"))
    if cfg["writer"] != "promote_entry_draft" or cfg["report"] != "local":
        errors.append("未识别的条目写入方式或复盘策略")
    _, case, _ = read_entry(draft)
    texts = entry_texts(draft, case)
    sources = review_sources(texts, errors)
    source = draft_source_sha(draft)
    payload = {"draft_key": draft.key, "path": str(draft.case_path),
               "postmortem": str(draft.postmortem_path) if draft.postmortem_path else None,
               "case_sha256": source}
    order = {"schema": "groom-entry-order/v1", "domain": draft.domain, "draft": payload,
             "snapshot": {"commit": meta.get("commit"), "ref": meta.get("ref"),
                          "worktree": str(root)}, "rules": rules, "errors": errors,
             "claims": entry_claims(case), "source_hashes": source_hashes(texts),
             "sources": {name: {str(n): row for n, row in lines.items()}
                         for name, lines in numbered_sources(sources).items()},
             "instructions": "按快照域规则核对本条，逐项引用 claims 和 sources 编号，检查处置分支与遗漏。"}
    order["work_order_id"] = stable_sha(order)
    return order


def target_path(domain, case):
    cid, layer = case.get("id"), case.get("category")
    if not all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", s)
               for s in (domain, layer, cid)):
        raise ValueError("条目编号、域名或层级无效")
    return f"knowledge/{domain}/{layer}/{cid}.yaml"


def inspect_entry(root, draft, doc, case, local):
    """预检与执行共用。修订必须点名已有目标，并提交完整版本。"""
    rel = target_path(draft.domain, case)
    path = root / rel
    update = "update" in local
    if update and local["update"] != case["id"]:
        raise ValueError(f"draft.update 必须与条目编号一致，请核对 {rel}")
    output, report = io.StringIO(), {}
    with redirect_stdout(output), redirect_stderr(output):
        code = promote(draft.case_path, root, draft.domain, check_only=True,
                       update=update, expected=doc, report=report)
    lines = output.getvalue().strip().splitlines()
    if code:
        if report.get("duplicates"):
            details = "。".join(report["duplicates"])
            raise ValueError(f"主签名冲突。{details}。请指定修订目标或修正签名后重新审核。")
        raise ValueError("。".join(s.strip().removeprefix("✗ ").rstrip("：") for s in lines[:6]))
    old = load_yaml(path) if update else {}
    before = old["cases"][0] if update else {}
    if update and (len(old["cases"]) != 1 or before.get("id") != case["id"]
                   or before.get("category") != case["category"]):
        raise ValueError(f"修订目标的编号或层级不符：{rel}")
    if update and (set(old) - set(doc) or set(before) - set(case)):
        raise ValueError("修订稿缺原有字段，请从目标原文准备完整修订稿")
    if update and before.get("variants") and before["variants"] != case.get("variants"):
        for variant in before["variants"]:
            if not any(v["platforms"] == variant["platforms"] and set(v) >= set(variant)
                       for v in case.get("variants") or []):
                raise ValueError("完整修订稿缺少原有平台或平台字段")
    stop = risky(case)
    operation = "update" if update else "add"
    if update and content_sha(old) == content_sha(doc):
        operation = "unchanged"
    return {"operation": operation, "target": rel, "target_sha256": content_sha(old) if update else "",
            **report, "stop_only": stop, "verified": case["verified"],
            "changed_fields": sorted([k for k in set(case) | set(before) if case.get(k) != before.get(k)]
                                     + [k for k in doc if k != "cases" and doc[k] != old.get(k)])
            if update else []}


def batch_conflicts(drafts):
    """同批草案还没落库，单份预检看不到彼此。"""
    from itertools import combinations
    from collections import defaultdict
    errors, warnings = defaultdict(list), defaultdict(list)
    entries = []
    for d in drafts:
        if d.is_entry:
            try:
                _, case, _ = read_entry(d)
                entries.append((d, case))
            except (ValueError, OSError, yaml.YAMLError):
                continue
    for (d, a), (e, b) in combinations(entries, 2):
        if d.domain != e.domain:
            continue
        try:
            sigs = [re.sub(r"\s+", "", c["signature"]["primary"]) for c in (a, b)]
            if a["id"] == b["id"] or sigs[0] == sigs[1]:
                for here, other in ((d, e), (e, d)):
                    errors[here.key].append(f"同批编号或主签名冲突：{other.case_path.name}")
            else:
                hits = list(replay_pairs(a, b))
                for item in (d, e):
                    warnings[item.key].extend(hits)
        except (KeyError, TypeError, AttributeError, re.error):
            continue  # 格式错误由每份草案的预检报告
    return errors, warnings


def audit_entry(raw, claims, sources):
    """引用错误只修审核结果。涉及误换件等实质性遗漏，必须补证或改稿。"""
    if (not isinstance(raw, dict) or raw.get("schema") != REVIEW_SCHEMA
            or not isinstance(raw.get("links"), list) or not isinstance(raw.get("coverage"), dict)):
        raise ValueError("缺少有效的逐项因果审核，请修正返回后重新记录")
    review = resolve_evidence(raw, sources)
    labels = {"symptoms": "现象", "cause": "根因", "actions": "处置"}
    fields = {k: labels.get(k, k) for k in claims}
    quotes = []
    issues = claim_issues(review, claims, sources, fields, quotes,
                          observations="symptoms", cause="cause")
    locations = set()
    covered = set()
    for link in raw["links"]:
        if (not isinstance(link, dict) or not isinstance(link.get("reason"), str)
                or not link["reason"].strip()):
            raise ValueError("审核意见必须按字段给出结论和依据")
        field = link.get("field")
        if not isinstance(field, str) or field not in claims or link.get("verdict") not in (
                "supported", "needs_review", "source_uncertain", "advisory", "contradicted", "insufficient"):
            raise ValueError("审核字段或结论无效，请核对工作单")
        refs = link.get("claim_ref")
        if not isinstance(refs, list) or not refs or not all(type(n) is int for n in refs):
            quotes.append(f"请按顺序列出 {field} 中的编号")
        else:
            covered.update((field, n) for n in refs)
        n = link.get("source_ref")
        if type(n) is int and n > 0:
            locations.add(n)
        elif link["verdict"] not in ("contradicted", "insufficient"):
            quotes.append(f"{field} 缺少原文编号")
    for field, values in claims.items():
        if field.endswith("actions") and any((field, n) not in covered for n in range(1, len(values) + 1)):
            issues.append(f"{field} 中有处置分支未核对")
    # 复用原文判据和处置分支检查。文字差异只提请复核，不凭词形定错。
    checks, tips = evidence_feedback({
        "symptoms": [v for k, v in claims.items() if k.endswith("symptoms")],
        "root_cause": [v for k, v in claims.items() if k.endswith("cause")],
        "fix": [v for k, v in claims.items() if k.endswith("actions")],
    }, sources)
    questions = source_questions({"causal_review": review, "evidence_questions": checks})
    hints = list(dict.fromkeys(link_reasons(review, "advisory") + tips))
    return {"causal_review": raw, "causal_level": causal_level(issues, questions, hints),
            "causal_issues": issues, "quote_issues": quotes, "causal_questions": questions,
            "causal_suggestions": hints, "source_refs": sorted(locations)}


def require_review(doc, draft):
    """决定、写入和归档均重读原件，不接受历史单一 verdict 或已失效的范围确认。"""
    a = doc["assessment"]
    data, case, _ = read_entry(draft)
    texts = entry_texts(draft, case)
    errors = []
    audit = audit_entry(a.get("causal_review"), entry_claims(case), review_sources(texts, errors))
    ident = doc["provenance"]["work_order_id"]
    if (errors or a.get("verdict") != "supported" or audit["causal_issues"] or audit["quote_issues"]
            or any(a.get(k) != v for k, v in audit.items())
            or a.get("source_hashes") != source_hashes(texts)
            or draft_source_sha(draft) != doc.get("source_sha256")
            or doc.get("assessment_id") != stable_sha([ident, content_sha(data), a])
            or (audit["causal_questions"] and not (a.get("scope_confirmation") or {}).get("note"))):
        raise ValueError("原文、审核意见或确认范围不符，请重审")


def confirm_scope(doc, draft, by, note):
    """沿用原审核和工作单。确认范围后才试检，仍需另行批准新增或修订。"""
    a, prov = doc["assessment"], doc["provenance"]
    if "confirm_scope" not in a["choices"] or not note.strip():
        raise ValueError("仅待确认条目可确认范围，--note 须说明本次适用条件")
    meta = {"worktree": prov["worktree"], "commit": prov["compared_against_commit"],
            "ref": prov["target_ref"], "fresh": prov["snapshot_fresh"],
            "authoritative": prov["snapshot_authoritative"]}
    order = make_order(draft, meta)
    ident = order["work_order_id"]
    if (ident != prov["work_order_id"] or doc["assessment_id"] != stable_sha([ident, None, a])):
        raise ValueError("草案、原文或待确认意见已变化，请重审")
    result = {"draft_key": draft.key, "work_order_id": ident, "snapshot_commit": meta["commit"],
              "draft_sha256": doc["draft_sha256"], "verdict": "supported",
              "reason": a["rationale"], "causal_review": a["causal_review"]}
    errors = []
    updated = build_assessment(order, result, meta, draft, doc, errors, [], a["batch_hits"],
                               confirmation={"by": by, "note": note.strip(), "at": now_iso()})
    if errors:
        raise ValueError("；".join(errors))
    return updated


def build_assessment(order, result, meta, draft, existing, errors, conflicts, warnings, *, confirmation=None):
    key = draft.key
    root = Path(meta["worktree"])
    try:
        live = make_order(draft, meta)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        errors.append(f"草案或来源不可读，请重新审核：{exc}")
        live = order
    source = live["draft"]["case_sha256"]
    errors.extend(live["errors"])
    if (order != live or normalize_commit(root, "HEAD") != meta["commit"]
            or any(result.get(k) != expected for k, expected in (
                ("work_order_id", live["work_order_id"]), ("snapshot_commit", meta["commit"]),
                ("draft_sha256", source), ("draft_key", key)))):
        errors.append("草案、复盘、规则或审核结果与本轮工作单不符")
    if not errors:
        status = run_git(["status", "--porcelain", "--", "domains.yaml", *live["rules"],
                          f"knowledge/{draft.domain}"], cwd=root, check=False)
        if status.returncode or status.stdout:
            errors.append("快照中的域规则或知识已变动，请重新同步")
    verdict = result.get("verdict")
    reason = result.get("reason")
    if (verdict not in ("supported", "insufficient", "contradicted", "software", "missing_entry")
            or not isinstance(reason, str) or not reason.strip()
            or result.get("error") or result.get("ok") is False):
        errors.append("请提供有效的审核结论和理由")
    audit = {}
    if not errors and verdict == "supported":
        try:
            _, item, _ = read_entry(draft)
            texts = entry_texts(draft, item)
            if source_hashes(texts) != live["source_hashes"]:
                errors.append("审核时原文发生变化，请重新生成工作单")
            audit = audit_entry(result.get("causal_review"), live["claims"], review_sources(texts, errors))
        except (ValueError, OSError, yaml.YAMLError) as exc:
            errors.append(str(exc))
    elif verdict in ("insufficient", "contradicted"):
        audit = {"causal_issues": [reason], "causal_level": "block"}
    previous = existing.get("assessment") or {}
    if (audit.get("causal_questions") and not confirmation
            and existing.get("provenance", {}).get("work_order_id") == live["work_order_id"]
            and previous.get("causal_review") == audit["causal_review"]
            and previous.get("causal_questions") == audit["causal_questions"]):
        confirmation = previous.get("scope_confirmation")
    waiting = bool(audit.get("causal_questions") and not confirmation)
    blocked = bool(audit.get("causal_issues") or audit.get("quote_issues"))
    evidence = [f"原文编号 {n}" for n in audit.get("source_refs", [])]
    try:
        stop = risky(load_yaml(draft.case_path))
    except (yaml.YAMLError, OSError, RecursionError):
        stop = True
    check = {"stop_only": True} if stop else {}
    case, sha = {}, None
    issues = list(conflicts)
    authoritative = bool(meta.get("fresh") and meta.get("authoritative"))
    if not authoritative:
        issues.append("快照非权威，请同步后重审")
    if not errors and verdict == "supported" and not issues and not blocked and not waiting:
        try:
            doc, case, local = read_entry(draft)
            sha = content_sha(doc)
            check = inspect_entry(root, draft, doc, case, local)
            check["hits"] = sorted(set(check["hits"] + warnings))
        except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError, yaml.YAMLError) as exc:
            issues.append(str(exc))
    decision = "defer"
    choices = ["defer", "reject"]
    if not errors and not issues and not blocked:
        if waiting:
            decision = "confirm_scope"
        elif check.get("operation"):
            decision = check["operation"]
        elif verdict == "software":
            decision = "software"
        elif verdict == "missing_entry":
            link, keyword = result.get("url"), result.get("keyword")
            if (isinstance(link, str) and re.match(r"^https?://[^/\s]+/", link)
                    and isinstance(keyword, str) and keyword.strip()):
                decision = "missing_entry"
                check.update(url=link, keyword=keyword)
            else:
                issues.append("缺条目信号需要可核对的工单或复盘 URL 和签名关键词")
        if decision not in choices:
            choices.insert(0, decision)
    if stop:
        check["stop_only"] = True
        reason = STOP
        evidence = ["条目 actions 和平台分支中的风险等级"]
        if issues:
            issues = ["高风险条目未通过检查，请复核原稿、处置和证据"]
    summary = LABELS[decision]
    if check.get("hits") and decision in ENTRY_WRITES:
        summary = "先核对交叉命中，确认后可" + summary
    elif errors:
        summary = "修正审核返回后重新记录"
    elif audit.get("quote_issues") and not audit.get("causal_issues"):
        summary = "修正审核引文后重新记录"
    elif issues:
        summary = "暂缓，先核对检查结果"
    assessment = {**audit, "verdict": verdict, "evidence": evidence, "rationale": reason, "summary": summary,
                  "scope_confirmation": confirmation, "source_hashes": live.get("source_hashes", {}),
                  "batch_hits": list(warnings), "check_issues": issues,
                  "recommendation": decision, "choices": choices, "check": check,
                  "review_reasons": errors + issues + check.get("warnings", [])
                  + check.get("hits", [])}
    aid = stable_sha([live["work_order_id"], sha, assessment]) if not errors else None
    human = existing.get("human_decision") or {}
    valid = bool(aid and human.get("assessment_id") == aid and human.get("decision") in choices)
    gate = ("invalid-result" if errors else "causal-review-required" if audit.get("causal_issues")
            else "quote-mismatch" if audit.get("quote_issues") else "check-failed" if issues
            else "pending-human-review" if waiting else "pending")
    return {"schema": SCHEMA_ASSESSMENT, "draft": key, "domain": draft.domain, "review": draft.review,
            "draft_case_id": case.get("id"), "draft_category": case.get("category"),
            "draft_sha256": source, "source_sha256": source, "assessment_id": aid,
            "content_binding": {"sha256": sha or source}, "assessment": assessment,
            "human_decision": human, "human_decision_valid": valid,
            "human_decision_history": existing.get("human_decision_history", []),
            "history": existing.get("history", []), "assessed_at": now_iso(),
            "review_state": "decided" if valid else "pending",
            "promotion_gate": existing["promotion_gate"] if valid else
                {"allowed": False, "blocked_reason": gate},
            "provenance": {"worktree": str(root), "compared_against_commit": meta["commit"], "target_ref": meta.get("ref"),
                           "compared_against_short": short_sha(meta["commit"]),
                           "snapshot_authoritative": authoritative, "snapshot_fresh": meta.get("fresh"),
                           "work_order_id": live["work_order_id"], "rules": live["rules"],
                           "postmortem": live["draft"]["postmortem"]}}


def public_result(row):
    """命令行和宿主只展示高危条目的决定与计数，原始意见仅供本地复查。"""
    field = "entry_review" if "entry_review" in row else "assessment"
    a = row.get(field) or {}
    if not (a.get("check") or {}).get("stop_only"):
        return row
    safe = {k: a[k] for k in ("summary", "recommendation", "choices", "causal_level", "source_refs")
            if k in a}
    safe.update(rationale=STOP, check={"stop_only": True})
    result = {**row, field: safe}
    for key in ("causal_issues", "causal_questions", "causal_suggestions", "quote_issues",
                "review_reasons", "source_limits", "check_issues"):
        safe[key] = [STOP] * len(a.get(key) or [])
        if key in result:
            result[key] = safe[key]
    if isinstance(row.get("human_decision"), dict):
        result["human_decision"] = {"decision": row["human_decision"].get("decision")}
    if "next_action" in result:
        result["next_action"] = STOP
        result["rationale"] = STOP
    return result


def prompt(key, a):
    check = a.get("check", {})
    print(f"\n### {key} · {a['summary']}")
    if check.get("target"):
        print(f"目标文件 {check['target']}")
    if check.get("changed_fields"):
        print("修改字段 " + "、".join(check["changed_fields"]))
    if check.get("verified") is False:
        print("仍待核实，不参加诊断匹配。")
    print(f"理由：{a['rationale']}")
    if a.get("evidence") and not check.get("stop_only") and isinstance(a["evidence"], list):
        print("依据：" + "、".join(map(str, a["evidence"])))
    if check.get("stop_only") and a.get("causal_level"):
        print(f"[{CAUSAL_LEVELS[a['causal_level']]}] 请核对高风险条目的原文与处置条件")
    elif not check.get("stop_only"):
        for line in feedback_lines(a):
            print(line)
    if a.get("recommendation") == "confirm_scope":
        print("请单独确认适用范围，--note 写明条件。确认后先试检，再决定是否写入。")
    if check.get("hits") and a["recommendation"] in ENTRY_WRITES:
        print("请单独核对双方的告警码和处置条件，确认保留时在 --note 中说明理由。")
    print("可选：" + "、".join(f"{LABELS[s]}（{s}）" for s in a["choices"]))
    print("可回顾现场或补证后重审，这两项都不授权写入。")


def local_record(doc, draft, final_id=""):
    require_review(doc, draft)
    a, human = doc["assessment"], doc.get("human_decision") or {}
    check = a["check"]
    decision = human.get("decision")
    data, case, _ = read_entry(draft)
    sha = content_sha(data)
    prov = doc["provenance"]
    if (decision not in ENTRY_WRITES or decision != check.get("operation")
            or a.get("verdict") != "supported" or (check.get("hits") and not human.get("note"))
            or decision not in a["choices"] or doc.get("draft") != draft.key
            or doc["domain"] != draft.domain or not doc.get("human_decision_valid")
            or not doc["promotion_gate"].get("allowed") or not prov["snapshot_authoritative"]
            or not doc.get("assessment_id") or doc["assessment_id"] != human.get("assessment_id")
            or doc["assessment_id"] != stable_sha([prov.get("work_order_id"), sha, a])
            or prov["compared_against_commit"] != human["applies_to_commit"]
            or sha != human.get("content_sha256") or sha != doc["content_binding"]["sha256"]
            or draft_source_sha(draft) != doc["source_sha256"]
            or check["target"] != target_path(draft.domain, case)
            or case["id"] != (final_id or doc["draft_case_id"])):
        raise ValueError(f"{draft.key} 草案、复盘、目标或批准不符，请重新审核")
    return {"schema": "groom-entry-pr/v1", "draft": draft.key, "domain": draft.domain,
            "case_id": case["id"], "submitted_case_id": case["id"], "category": case["category"],
            "target_path": check["target"], "target_sha256": check["target_sha256"],
            "files_sha256": doc["source_sha256"], "assessed_commit": prov["compared_against_commit"],
            "assessment_id": doc["assessment_id"], "assessed_content_sha256": sha,
            "human_decision": decision, "human_decision_assessment_id": human["assessment_id"],
            "human_decision_content_sha256": human["content_sha256"],
            "causal_schema": REVIEW_SCHEMA, "causal_review": "supported",
            "reviewed_hits": check["hits"],
            "report_hash": (sha256_full(draft.postmortem_path.read_text(encoding="utf-8-sig"))
                            if draft.postmortem_path else ""),
            "approval_stale": "false", "review_required": "true"}


def changed_inputs(repo, base, head, domain):
    if base == head:
        return []
    pack = _domains.lookup(groom_domains(), domain)["pack"]
    proc = run_git(["diff", "--name-only", base, head, "--", "domains.yaml", pack,
                    f"knowledge/{domain}"], cwd=repo)
    return proc.stdout.splitlines()
