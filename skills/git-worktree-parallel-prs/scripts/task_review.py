#!/usr/bin/env python3
"""Merge review parts, verify the exact reviewed HEAD, archive and transition."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from common import (
    CATEGORIES,
    REVIEW_PART_NAME_RE,
    REVIEW_ROUND_ALERT,
    SEVERITIES,
    acceptance_not_met,
    add_anchor_args,
    archive_notes,
    default_base_for_repo,
    die,
    existing_task_worktree,
    extract_finding_ids,
    field_value,
    find_manifest_from_args,
    finding_block,
    get_task,
    history_dir,
    line_not_met,
    load_manifest,
    manifest_lock,
    meta_dir_for_manifest,
    normalize_base_name,
    parse_part_number,
    require_task_status,
    review_window_state,
    run_gh,
    save_manifest,
    section_block,
    task_repo_id,
    validate_acceptance_coverage,
    validate_head_field,
)


def validate_review_window(manifest: dict, current: dict) -> None:
    """同一 batch 必须先完成本轮开发与发布窗口，才允许开始统一审核。

    `depends_on` 尚未全部 merged/cancelled 的任务属于后续窗口，不阻塞本轮。
    """
    blocking, deferred = review_window_state(manifest, current.get("id"))
    if deferred:
        detail = ", ".join(
            f"{task.get('id')}({task.get('status')})" for task in deferred
        )
        print(f"→ 下一窗口（依赖未满足，不阻塞本轮）: {detail}")
    if not blocking:
        return
    details = "\n".join(
        f"  - {task.get('id')}: {task.get('status')}" for task in blocking
    )
    die(
        "统一审核窗口未就绪：同 batch 本轮仍有任务未完成开发/发布，禁止提前审核当前任务。\n"
        f"{details}\n"
        "先把本轮窗口内所有任务 task_finish 到 done_dev，再逐个 task_publish 到 published，"
        "全部完成后再统一审核；有 depends_on 的任务等上游 merged/cancelled 后进入下一窗口，"
        "不需要拆 batch。",
        next_cmds=[
            "python3 .../batch_status.py --workspace|--repo <anchor> --batch <id>",
            "待本轮全部 published 后逐个 task_review（统一审同一轮）",
        ],
    )


def _acceptance_block(text: str) -> str:
    return section_block(text, "Acceptance check")


def validate_review_skeleton(text: str, round_n: int) -> str:
    m = re.search(r"(?im)^-\s*Verdict:\s*(PASS|FAIL)\s*$", text)
    if not m:
        die("review 缺少 Verdict: PASS|FAIL")
    verdict = m.group(1).upper()
    for field in ("Base", "Head", "Scope", "Acceptance"):
        if not field_value(text, field):
            die(f"review 缺少顶层字段 {field}")
    for section in ("Summary", "Findings", "Acceptance check", "Verification"):
        if not re.search(rf"(?im)^##\s+{re.escape(section)}\s*$", text):
            die(f"review 缺少 ## {section} 段落")
    acceptance = _acceptance_block(text)
    if not re.search(r"(?m)^\s*-\s*\[[ xX]\]\s*\S", acceptance):
        die("Acceptance check 至少需要一条 `- [ ]` / `- [x]` 验收项")

    ids = extract_finding_ids(text, round_n)
    all_ids = re.findall(r"(?m)^###\s+(R\d+-(?:p\d+-)?\d+)", text)
    wrong_round = sorted({x for x in all_ids if not x.startswith(f"R{round_n}-")})
    if wrong_round:
        die(f"finding 编号与本轮 R{round_n} 不一致（发现 {', '.join(wrong_round)}）")
    if len(ids) != len(set(ids)):
        die("finding 编号重复")
    blocks = {fid: finding_block(text, fid) for fid in ids}
    for fid, block in blocks.items():
        for field in (
            "Severity", "Location", "Snippet", "Category",
            "Summary", "Detail", "Suggestion",
        ):
            if not field_value(block, field):
                die(f"{fid} 缺少字段 {field}")
        loc = field_value(block, "Location")
        if loc.startswith("/") or loc.startswith("\\\\") or re.match(r"^[A-Za-z]:[\\/]", loc):
            die(f"{fid} Location 必须是仓库相对路径，不能是绝对路径")
        if not re.match(r"^.+:\d+(?:-\d+)?$", loc):
            die(f"{fid} Location 必须是 path:line 或 path:start-end")
        sev = field_value(block, "Severity").lower()
        if sev not in SEVERITIES:
            die(f"{fid} Severity 必须是 {'/'.join(SEVERITIES)}")
        cat = field_value(block, "Category")
        if cat not in CATEGORIES:
            die(f"{fid} Category 必须是 {'/'.join(CATEGORIES)}")

    has_blocking = any(
        field_value(blocks[fid], "Severity").lower() in ("blocker", "major")
        for fid in ids
    )
    not_met = acceptance_not_met(text)
    if verdict == "FAIL":
        if not ids:
            die(f"FAIL 时必须包含至少一条 ### R{round_n}-<k> finding")
        if not has_blocking and not not_met:
            die("FAIL 需要至少一条 blocker/major finding，或 acceptance 为 not met")
    else:
        if has_blocking:
            die("存在 blocker/major finding，不允许 PASS")
        if not_met:
            die("Acceptance check 存在 not met/未满足，不允许 PASS")
        if not ids and not re.search(r"(?i)\bnone\b", section_block(text, "Findings")):
            die("PASS 且无 finding 时，Findings 段需写 none")
    return verdict


def _merge_unique(values: List[str]) -> str:
    out: List[str] = []
    for value in values:
        value = value.strip()
        if value and value not in out:
            out.append(value)
    return "；".join(out)


def _part_total(text: str) -> Optional[int]:
    m = re.search(r"(?im)^-\s*Part:\s*\d+\s*/\s*(\d+)\s*$", text)
    return int(m.group(1)) if m else None


def validate_part_skeleton(
    text: str, round_n: int, part_no: int, filename: str, total: int
) -> str:
    parsed = parse_part_number(text)
    if parsed is None:
        die(f"{filename} 缺少 - Part: <k>/<N>")
    if parsed != part_no:
        die(f"{filename} 的 - Part: {parsed} 与文件编号 {part_no} 不一致")
    name_match = REVIEW_PART_NAME_RE.match(filename)
    if not name_match:
        die(f"{filename} 命名不合规，应为 R<n>-review-part<k>.md")
    file_round = int(name_match.group(1))
    file_part = int(name_match.group(2))
    if file_round != round_n or file_part != part_no:
        die(f"{filename} 与轮次/part 编号不一致")
    declared_total = _part_total(text)
    if declared_total != total:
        die(f"{filename} 的 Part 总数不符：写 {declared_total}，实际 {total}")
    if not field_value(text, "Focus"):
        die(f"{filename} 缺少 Focus")
    ids = extract_finding_ids(text, round_n)
    prefix = f"R{round_n}-p{part_no}-"
    for fid in ids:
        if not fid.startswith(prefix):
            die(f"{filename} 的 finding {fid} 必须使用 {prefix}<m> 前缀")
    return validate_review_skeleton(text, round_n)


def validate_part_dir(manifest: dict, part_dir: str) -> Path:
    expected = (meta_dir_for_manifest(manifest) / "review").resolve()
    actual = Path(part_dir).resolve()
    if actual != expected:
        die(f"--part-dir 必须是 <meta_dir>/review: {expected}（实际 {actual}）")
    return actual


def validate_base_field(text: str, expected_base: str) -> None:
    value = field_value(text, "Base")
    if not value:
        die("review 缺少顶层字段 Base")
    ref = value.rsplit("@", 1)[0] if "@" in value else value
    ref = normalize_base_name(ref)
    if re.fullmatch(r"[0-9a-fA-F]{7,64}", ref):
        return
    if ref != expected_base:
        die(f"review Base={ref} 与任务合入分支 {expected_base} 不一致")


def discover_part_files(review_dir: Path, round_n: int) -> List[Tuple[int, Path]]:
    if not review_dir.is_dir():
        die(f"part 目录不存在: {review_dir}")
    found: List[Tuple[int, Path]] = []
    for path in review_dir.glob(f"R{round_n}-review-part*.md"):
        match = REVIEW_PART_NAME_RE.match(path.name)
        if match and int(match.group(1)) == round_n:
            found.append((int(match.group(2)), path))
    found.sort(key=lambda item: item[0])
    if not found:
        die(f"part 目录为空（未找到 R{round_n}-review-part*.md）: {review_dir}")
    nums = [part_no for part_no, _ in found]
    expected = list(range(1, len(found) + 1))
    if nums != expected:
        die(f"part 编号必须连续 {expected}，实际 {nums}")
    return found


def _severity_counts(text: str, round_n: int) -> dict:
    counts = {severity: 0 for severity in SEVERITIES}
    for fid in extract_finding_ids(text, round_n):
        severity = field_value(finding_block(text, fid), "Severity").lower()
        if severity in counts:
            counts[severity] += 1
    return counts


def merge_review_parts(
    parts: List[Tuple[str, str]], round_n: int, task_id: str
) -> str:
    total = len(parts)
    if total < 1:
        die("没有可合并的 part 文档")
    entries = []
    for filename, text in parts:
        part_no = parse_part_number(text)
        if part_no is None:
            die(f"{filename} 缺少 - Part: <k>/<N>")
        verdict = validate_part_skeleton(text, round_n, part_no, filename, total)
        findings = []
        for fid in extract_finding_ids(text, round_n):
            block = finding_block(text, fid).strip()
            severity = field_value(block, "Severity").lower()
            rank = {sev: idx for idx, sev in enumerate(SEVERITIES)}.get(
                severity, len(SEVERITIES)
            )
            seq_match = re.match(rf"R{round_n}-p{part_no}-(\d+)$", fid)
            seq = int(seq_match.group(1)) if seq_match else 0
            heading = re.search(rf"(?m)^###\s+{re.escape(fid)}.*$", text)
            findings.append(
                {
                    "rank": rank,
                    "part": part_no,
                    "seq": seq,
                    "fid": fid,
                    "text": (
                        f"{heading.group(0)}\n\n{block}".strip()
                        if heading else block
                    ),
                }
            )
        entries.append(
            {
                "text": text,
                "part": part_no,
                "verdict": verdict,
                "focus": field_value(text, "Focus"),
                "base": field_value(text, "Base"),
                "head": field_value(text, "Head"),
                "scope": field_value(text, "Scope"),
                "acceptance": field_value(text, "Acceptance"),
                "acc": section_block(text, "Acceptance check"),
                "ver": section_block(text, "Verification"),
                "findings": findings,
            }
        )

    nums = [entry["part"] for entry in entries]
    expected = list(range(1, total + 1))
    if len(nums) != len(set(nums)) or sorted(nums) != expected:
        die(f"part 编号必须连续且不重复 {expected}，实际 {sorted(nums)}")
    entries.sort(key=lambda entry: entry["part"])
    bases = {entry["base"] for entry in entries}
    heads = {entry["head"] for entry in entries}
    if len(bases) != 1:
        die(f"各 part Base 不一致: {', '.join(sorted(bases))}")
    if len(heads) != 1:
        die(f"各 part Head 不一致: {', '.join(sorted(heads))}")

    merged_verdict = "FAIL" if any(e["verdict"] == "FAIL" for e in entries) else "PASS"
    all_findings = [finding for entry in entries for finding in entry["findings"]]
    fids = [finding["fid"] for finding in all_findings]
    if len(fids) != len(set(fids)):
        die("finding ID 重复")
    all_findings.sort(key=lambda finding: (finding["rank"], finding["part"], finding["seq"]))
    findings_text = "\n\n".join(finding["text"] for finding in all_findings) or "none"

    acc_lines: List[str] = []
    ver_lines: List[str] = []
    for entry in entries:
        for line in entry["acc"].splitlines():
            line = line.strip()
            if line and line not in ("- 无", "无") and line not in acc_lines:
                acc_lines.append(line)
        for line in entry["ver"].splitlines():
            line = line.strip()
            if line and line not in ("- 无", "无") and line not in ver_lines:
                ver_lines.append(line)
    summary_lines = []
    for entry in entries:
        counts = _severity_counts(entry["text"], round_n)
        summary_lines.append(
            f"Part {entry['part']}（{entry['focus']}）: {entry['verdict']}, "
            f"findings={len(entry['findings'])}, "
            f"blocker/major={counts['blocker'] + counts['major']}"
        )
    rows = "\n".join(
        f"| {entry['part']} | {entry['focus']} | {entry['verdict']} | "
        f"{len(entry['findings'])} | R{round_n}-review-part{entry['part']}.md |"
        for entry in entries
    )
    main_text = f"""# Review R{round_n} — {task_id}

- Verdict: {merged_verdict}
- Round: R{round_n}
- Task: {task_id}
- Base: {next(iter(bases))}
- Head: {next(iter(heads))}
- Scope: {_merge_unique([entry['scope'] for entry in entries])}
- Acceptance: {_merge_unique([entry['acceptance'] for entry in entries])}
- Reviewer: parallel-review
- Date: {datetime.now().astimezone().isoformat(timespec='seconds')}

## Summary

{'；'.join(summary_lines)}。合并结论：{merged_verdict}。

## Part results

| Part | Focus | Verdict | Findings | Document |
|---|---|---|---|---|
{rows}

## Findings

{findings_text}

## Acceptance check

{chr(10).join(acc_lines) or '- 无'}

## Verification

{chr(10).join(ver_lines) or '- 无'}

## Follow-ups

- 见各 part 文档
"""
    if validate_review_skeleton(main_text, round_n) != merged_verdict:
        die("合并结果 Verdict 与规则计算不一致")
    main_ids = extract_finding_ids(main_text, round_n)
    if set(main_ids) != set(fids) or len(main_ids) != len(fids):
        die("合并结果 finding 集合不一致")
    for part_no in expected:
        if f"R{round_n}-review-part{part_no}.md" not in main_text:
            die(f"合并结果缺少 Part results 行: part {part_no}")
    for entry in entries:
        for line in entry["acc"].splitlines():
            line = line.strip()
            if line_not_met(line) and line not in main_text:
                die(f"合并结果丢失 not met 行: {line}")
    return main_text


def main() -> None:
    p = argparse.ArgumentParser(
        description="统一审核窗口闸门与结果合并 → approved / changes_requested"
    )
    g = p.add_mutually_exclusive_group(required=False)
    g.add_argument("--pass", dest="passed", action="store_true", help="可选 PASS 断言")
    g.add_argument("--fail", dest="failed", action="store_true", help="可选 FAIL 断言")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--notes-file", default="", help="单文档审核；并行模式禁止")
    p.add_argument("--part-dir", default="", help="并行 part 固定目录")
    p.add_argument("--part-file", action="append", default=[], help="旧兼容入口")
    p.add_argument("--force", action="store_true")
    args = p.parse_args()
    if args.part_dir and args.part_file:
        die("--part-dir 与 --part-file 二选一")
    if args.notes_file and (args.part_dir or args.part_file):
        die("并行模式禁止 --notes-file；单文档模式不要传 --part-dir/--part-file")
    if not args.notes_file and not args.part_dir and not args.part_file:
        die("需要 --notes-file 或 --part-dir")

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        task = get_task(m, args.task)
        require_task_status(task, ("published",))
        validate_review_window(m, task)
        pr_number = task.get("pr_number")
        if not pr_number:
            die("published 任务缺少 pr_number", next_cmds=["先成功跑通 task_publish.py"])
        repo, wt, head = existing_task_worktree(m, task)
        dev_head = (task.get("dev_head") or "").strip()
        if dev_head and head != dev_head:
            die(
                f"任务 worktree 在 task_finish 后又有新提交: {dev_head} → {head}",
                next_cmds=["先 task_start 重开 done_dev/published 任务，再 finish/publish"],
            )
        view = run_gh(
            ["pr", "view", str(pr_number), "--json", "state,headRefOid"],
            cwd=repo,
            check=False,
        )
        if view.returncode != 0:
            die(f"gh pr view #{pr_number} 失败")
        info = json.loads(view.stdout or "{}")
        if str(info.get("state") or "").upper() != "OPEN":
            die(f"PR #{pr_number} 不是 OPEN，不能审核")
        if info.get("headRefOid") != head:
            die(
                f"PR #{pr_number} 远端 head={info.get('headRefOid')} 与本地 HEAD={head} 不一致",
                next_cmds=["先 task_start 重开，再 finish/publish 最新提交"],
            )

        round_n = int(task.get("review_round") or 0) + 1
        part_files: List[Tuple[int, Path]] = []
        part_texts: List[Tuple[str, str]] = []
        if args.part_dir:
            part_dir = validate_part_dir(m, args.part_dir)
            part_files = discover_part_files(part_dir, round_n)
            for _part_no, path in part_files:
                text = path.read_text(encoding="utf-8")
                if not text.strip():
                    die(f"part 文件为空: {path}")
                part_texts.append((path.name, text))
        elif args.part_file:
            for raw_path in args.part_file:
                path = Path(raw_path)
                if not path.is_file():
                    die(f"part 文件不存在: {path}")
                text = path.read_text(encoding="utf-8")
                part_no = parse_part_number(text)
                if not text.strip() or part_no is None:
                    die(f"part 文件为空或缺少 Part: {path}")
                part_files.append((part_no, path))
                part_texts.append((path.name, text))
            part_files.sort(key=lambda item: item[0])

        if part_texts:
            raw = merge_review_parts(part_texts, round_n, task["id"])
            verdict = validate_review_skeleton(raw, round_n)
            part_verdicts = [validate_review_skeleton(text, round_n) for _, text in part_texts]
        else:
            notes_src = Path(args.notes_file)
            if not notes_src.is_file():
                die(f"--notes-file 不存在: {notes_src}")
            raw = notes_src.read_text(encoding="utf-8")
            if not raw.strip():
                die(f"--notes-file 为空: {notes_src}")
            verdict = validate_review_skeleton(raw, round_n)
            part_verdicts = []
        expected_base = normalize_base_name(
            task.get("base") or default_base_for_repo(m, task_repo_id(m, task))
        )
        if not expected_base:
            die(f"任务 {task['id']} 缺少合入分支 base；请 task_update --base")
        validate_base_field(raw, expected_base)
        validate_acceptance_coverage(raw, task.get("acceptance") or [])
        validate_head_field(raw, head, task["branch"])
        if args.passed and verdict != "PASS":
            die(f"调用了 --pass 但审核结论为 {verdict}")
        if args.failed and verdict != "FAIL":
            die(f"调用了 --fail 但审核结论为 {verdict}")

        hdir = history_dir(m, task["id"])
        pending: List[Tuple[str, Path]] = []
        for part_no, path in part_files:
            dest_part = hdir / f"R{round_n}-review-part{part_no}.md"
            if path.resolve() != dest_part.resolve():
                pending.append((path.read_text(encoding="utf-8"), dest_part))
        dest = hdir / f"R{round_n}-review.md"
        pending.append((raw, dest))
        conflicts = [target for _, target in pending if target.exists()]
        if conflicts and not args.force:
            die("以下归档目标已存在（确认后加 --force 覆盖）: " + ", ".join(map(str, conflicts)))
        for content, target in pending:
            archive_notes(content, target, force=args.force)

        task["dev_head"] = head
        task["last_review_path"] = str(dest.resolve())
        task["review_round"] = round_n
        task["reviewed_head"] = head
        task["review_branch"] = task["branch"]
        task["approved_head"] = head if verdict == "PASS" else ""
        total_findings = len(extract_finding_ids(raw, round_n))
        task["last_review_notes"] = (
            f"{verdict} parts={len(part_texts) or 1} findings={total_findings}"
        )
        task["status"] = "approved" if verdict == "PASS" else "changes_requested"
        save_manifest(mpath, m)
        counts = _severity_counts(raw, round_n)
        part_pass = part_verdicts.count("PASS")
        part_fail = part_verdicts.count("FAIL")

    print(f"→ review: {dest}")
    print(f"→ parts: {len(part_texts) or 1}" + (" (single)" if not part_texts else f" (PASS {part_pass}, FAIL {part_fail})"))
    print(
        f"→ findings: {total_findings} (blocker {counts['blocker']}, "
        f"major {counts['major']}, minor {counts['minor']}, nit {counts['nit']})"
    )
    print(f"→ verdict: {verdict}")
    print(f"→ task {task['id']} → {task['status']} (round {round_n})")
    if verdict == "PASS":
        print("下一步：向用户确认合入后 batch_advance --to integrating → pr_merge.py")
    else:
        if round_n >= REVIEW_ROUND_ALERT:
            print(f"提醒：任务 {task['id']} 已连续 {round_n} 轮未通过审核；请暂停并请示用户。")
        print("下一步：task_start → 修复子代理 → task_finish --fix-notes-file → task_publish → 再审")


if __name__ == "__main__":
    main()
