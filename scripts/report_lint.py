#!/usr/bin/env python3
"""report_lint.py —— 人读定位报告的结构自检（diagnose 产出面）

用法：
  python3 scripts/report_lint.py traces/<session_id>.report.md
  python3 scripts/report_lint.py <报告> --trace traces/<session_id>.yaml
  python3 scripts/report_lint.py <报告> --quiet

**刻意不进 CI**（判据强度：原则六——闸门硬度与错误代价匹配）。报告是判断性产出：好不好读、
机制讲没讲透，由人审；能把机器钉住的只有"结构"这一层。硬门会逼出填空式套话，反而伤掉报告
存在的理由（读者要据此自行判断对错）。所以本脚本的定位是 **agent 交付前自检 + 单测式回归**，
不是合入门禁。

检查必要内容是否可找到、代码围栏是否闭合、证据路径是否存在，以及已列出的
沉淀建议是否与 trace 关联。标题支持参考结构的常用别名，不检查最低字数、行数
或配色；不适用的源码分析、图和附录可以省略。内容充分性与事实完整性仍需人审。

退出码：0 通过；1 有失败项；2 用法/文件问题。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from _cli import main_entry

# 只保留影响交接和复核的内容入口，不要求固定编号或额外分析。
REQUIRED_SECTIONS = [
    ("元信息", ("元信息", "报告信息")),
    ("摘要", ("TL;DR", "摘要", "当前判断", "结论")),
    ("证据", ("依据链", "证据", "判断依据")),
    ("当前状态与下一步", ("当前状态", "下一步")),
    ("修订记录", ("修订记录", "变更记录")),
]
META_NEEDS = ["最后更新"]

HEADING_RE = re.compile(r"^##\s+(.*)$", re.M)
TRACES_PATH_RE = re.compile(r"traces/[A-Za-z0-9._/\-]+")


def split_sections(text: str) -> dict[str, str]:
    """按 `## ` 标题切分：{标题原文: 正文}。"""
    out: dict[str, str] = {}
    # 保留字符位置，跳过代码围栏内部的示例标题。
    visible = []
    opened = None
    for line in text.splitlines(keepends=True):
        fence = re.match(r"^\s*(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if fence:
            marker, suffix = fence.groups()
            if opened is None:
                opened = marker
            elif marker[0] == opened[0] and len(marker) >= len(opened) and not suffix.strip():
                opened = None
            visible.append("".join("\n" if c == "\n" else " " for c in line))
        elif opened is not None:
            visible.append("".join("\n" if c == "\n" else " " for c in line))
        else:
            visible.append(line)
    marks = list(HEADING_RE.finditer("".join(visible)))
    preamble = "".join(visible)[:marks[0].start()] if marks else "".join(visible)
    if "最后更新" in preamble:
        out["报告信息（页首）"] = preamble
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out[m.group(1).strip()] = text[m.end():end]
    return out


def find_section(sections: dict[str, str], keyword: str) -> tuple[str, str] | None:
    for title, body in sections.items():
        if keyword.lower() in title.lower():
            return title, body
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", help="报告路径（traces/<session_id>.report.md）")
    ap.add_argument("--trace", default="", help="配套 trace（默认取同目录同名的 .yaml）")
    ap.add_argument("--root", default=None, help="仓库根（默认脚本上两级）")
    ap.add_argument("--quiet", action="store_true", help="只打印失败项")
    args = ap.parse_args()

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent.parent
    report = Path(args.report)
    if not report.is_absolute():
        report = Path.cwd() / report
    if not report.is_file():
        print(f"report_lint: 报告不存在: {report}", file=sys.stderr)
        return 2
    text = report.read_text(encoding="utf-8")
    sections = split_sections(text)

    failures: list[str] = []
    checks: list[str] = []

    def ok(label: str) -> None:
        checks.append(label)

    # 必要内容非空；允许按问题组织标题，不用长度代替内容质量。
    for label, aliases in REQUIRED_SECTIONS:
        hit = next((item for alias in aliases
                    if (item := find_section(sections, alias)) is not None), None)
        if hit is None:
            failures.append(f"缺少{label}内容")
        elif not hit[1].strip():
            failures.append(f"「{hit[0]}」为空")
    if not failures:
        ok("必要内容可找到且非空")

    meta = find_section(sections, "元信息") or find_section(sections, "报告信息")
    if meta is not None:
        absent = [key for key in META_NEEDS if key not in meta[1]]
        if absent:
            failures.append("元信息缺「" + "」「".join(absent) + "」")
        else:
            ok("元信息含最后更新")

    # 所有代码围栏都应闭合，不强制使用图或 classDef。
    markers = re.findall(r"^\s*(`{3,}|~{3,})([^\n]*)$", text, re.M)
    opened = None
    for fence, suffix in markers:
        if opened is None:
            opened = fence
        elif fence[0] == opened[0] and len(fence) >= len(opened) and not suffix.strip():
            opened = None
    if opened is not None:
        failures.append("代码块围栏不配对")
    else:
        ok("代码块围栏闭合")

    # ④ 报告点名的 traces/ 证据路径必须真实存在
    #
    # `traces/` 是**锚主检出**的运行时件（同一克隆的所有 worktree 共读共写，见
    # `scripts/exec_log_path.py` 的 `main_checkout`）：在 worktree 里跑本脚本时，
    # `root` 是 worktree、那里根本没有 traces/，于是每条都报「不存在」——假红。
    # 所以按 main_checkout 解析 traces 那一侧，其余路径仍按 root。
    traces_root = root
    try:
        import sys as _sys
        from pathlib import Path as _P
        _sys.path.insert(0, str(_P(__file__).resolve().parent))
        from exec_log_path import main_checkout
        main_root = main_checkout(root)
        if main_root is not None:
            traces_root = main_root
    except Exception:
        pass
    named = sorted(set(TRACES_PATH_RE.findall(text)))
    missing = [p for p in named if not ((traces_root / p).exists() or (root / p).exists())]
    if missing:
        failures.append("报告点名的路径不存在: " + "、".join(missing[:5]))
    else:
        ok(f"点名的 traces/ 路径都存在（{len(named)} 条）")

    # ⑤ 沉淀建议与 trace 的 sediment_candidates 同源
    if find_section(sections, "沉淀建议") is not None:
        if args.trace:
            trace_path = Path(args.trace)
        else:
            # 约定 `<session_id>.report.md` ↔ `<session_id>.yaml`（同名不同后缀，with_suffix 会把
            # `.report.md` 只换掉 `.md` → 得到 `.report.yaml`，所以按后缀前缀手工截）
            name = report.name
            base = name[: -len(".report.md")] if name.endswith(".report.md") else report.stem
            trace_path = report.with_name(base + ".yaml")
        if not trace_path.is_absolute():
            trace_path = Path.cwd() / trace_path
        if not trace_path.is_file():
            failures.append(f"报告有沉淀建议节，但配套 trace 找不到: {trace_path.name}")
        else:
            try:
                import yaml  # 报告自检依赖 PyYAML（与面板 host 的度量脚本同源依赖）
            except ModuleNotFoundError:
                print("report_lint: 需要 PyYAML（pip install pyyaml）", file=sys.stderr)
                return 2
            doc = yaml.safe_load(trace_path.read_text(encoding="utf-8")) or {}
            cands = doc.get("sediment_candidates") or []
            if not cands:
                body = find_section(sections, "沉淀建议")[1].strip()
                if re.match(r"(?:无|无候选|暂无(?:沉淀)?候选|(?:本轮|本次)无(?:可沉淀内容|沉淀候选))(?:[。；;\n]|$)", body):
                    ok("报告与 trace 均无沉淀候选")
                else:
                    failures.append("报告列了沉淀建议，但 trace 没有候选；无候选时请明确说明")
            else:
                body = find_section(sections, "沉淀建议")[1].lower()
                absent = [str(c.get("kind")) for c in cands if c and str(c.get("kind", "")).lower() not in body]
                if absent:
                    failures.append("trace 里有报告未提到的候选类型: " + "、".join(absent))
                else:
                    ok(f"沉淀建议与 trace 同源（{len(cands)} 条候选）")

    for label in checks:
        if not args.quiet:
            print(f"  ✓ {label}")
    if failures:
        print(f"\n失败 {len(failures)} 项：")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    if not args.quiet:
        print("\n报告结构通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_entry(main))
