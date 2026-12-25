"""Search case and reference indexes without loading case bodies."""
import argparse
import json
from pathlib import Path

import yaml

from _cli import main_entry
from rank_candidates import rank_rows


ROOT = Path(__file__).resolve().parents[1]


def load(path):
    return yaml.load(path.read_text(encoding="utf-8"),
                     Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))


def entries(root, kind, terms):
    if kind in ("all", "case"):
        namespaces = load(root / "knowledge/_index.yaml")["namespaces"]
        rows = [row for groups in namespaces.values() for group in groups.values() for row in group]
        # Retain the existing signature/token ranking among otherwise equal matches.
        for row, _, _ in rank_rows(rows, " ".join(terms)):
            yield "case", row, " ".join(str(row.get(k, "")) for k in
                                        ("symptoms", "sig", "tok", "compat", "tags", "platforms"))
    if kind == "case":
        return
    refs = root / "references"
    files = {p.stem: p for p in refs.glob("*/*.yaml") if not p.parent.name.startswith("_")}
    for path in [refs / "_summary-index.yaml", *sorted((refs / "_procedure-index").glob("*.yaml"))]:
        for row in load(path)["entries"]:
            if "file" not in row:
                row["file"] = files[row["id"]].relative_to(root).as_posix()
            yield "reference", row, str(row.get("summary", ""))
    # Table lookup keys (e.g. EI0002) are absent from the background index.
    for folder in ("errors", "fault-patterns", "env-vars", "compat-matrices", "command-side-effects"):
        for path in sorted((refs / folder).glob("*.yaml")):
            if path.name.startswith("_"):
                continue
            raw = path.read_text(encoding="utf-8")
            folded = raw.casefold()
            if not any(term in folded for term in terms):
                continue
            row = load(path)
            if row.get("status") == "active":
                row["file"] = path.relative_to(root).as_posix()
                yield "reference", row, str(row.get("content", "")) + " " + str(row.get("summary", ""))


def search(words, kind="all", platform="", root=ROOT):
    terms = list(dict.fromkeys(w.strip().casefold() for w in words if w.strip()))
    if not terms:
        raise ValueError("请提供非空关键词")
    results = {}
    for source, row, body in entries(root, kind, terms):
        key = row["id"]
        title = str(row.get("title") or key)
        header = (key + " " + title).casefold()
        haystack = header + " " + body.casefold()
        matched = [t for t in terms if t in haystack]
        if not matched:
            continue
        platforms = row.get("platforms") or (row.get("applies_to") or {}).get("platforms") or []
        rank = (key.casefold() in terms, len(matched),
                bool(platform and platform.casefold() in (haystack + " " + str(platforms).casefold())),
                sum(t in header for t in matched))
        item = dict(kind=source, id=key, title=title, file=row["file"], matched=matched,
                    platforms=platforms, compat=row.get("compat"))
        if row["file"] not in results or rank > results[row["file"]][0]:
            results[row["file"]] = (rank, item)
    return [item for _, item in sorted(results.values(), key=lambda pair: pair[0], reverse=True)[:5]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("words", nargs="+")
    parser.add_argument("--kind", choices=("all", "case", "reference"), default="all")
    parser.add_argument("--platform", default="")
    args = parser.parse_args()
    try:
        print(json.dumps(search(args.words, args.kind, args.platform), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, OSError, yaml.YAMLError) as exc:
        parser.error(f"检索失败，不能据此判断无匹配。{exc}")


if __name__ == "__main__":
    raise SystemExit(main_entry(main))
