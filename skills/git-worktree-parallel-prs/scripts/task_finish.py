#!/usr/bin/env python3
"""Gate after dev/fix: verified worktree, session commits and atomic Fix archive."""

from __future__ import annotations

import argparse
from pathlib import Path

from common import (
    add_anchor_args,
    archive_notes,
    batch_config_lines,
    commits_ahead,
    default_base_for_repo,
    die,
    dirty_paths,
    ensure_batch_config,
    existing_task_worktree,
    extract_finding_ids,
    field_value,
    find_manifest_from_args,
    finding_block,
    get_task,
    git_out,
    history_dir,
    is_ancestor,
    load_manifest,
    manifest_lock,
    manifest_workspace,
    normalize_base_name,
    require_task_status,
    resolve_base_ref,
    save_manifest,
    status_clean,
    task_repo_id,
    validate_fix_skeleton,
)


def main() -> None:
    p = argparse.ArgumentParser(description="开发/修复完成闸门 → done_dev")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--fix-notes-file", default="", help="修复轮必填")
    p.add_argument("--force", action="store_true", help="覆盖已存在的 fix 落盘文件")
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        task = get_task(m, args.task)
        require_task_status(task, ("developing",))
        snapshot = ensure_batch_config(m, mpath, manifest_workspace(m))
        repo, wt, head = existing_task_worktree(m, task)
        dirty = dirty_paths(wt)
        if dirty:
            die(
                f"工作区不干净: {wt}\n" + "\n".join(dirty),
                next_cmds=["在该 worktree 内提交或丢弃改动后再 finish（未跟踪文件也算脏区）"],
            )

        logical_base = normalize_base_name(
            task.get("base") or default_base_for_repo(m, task_repo_id(m, task))
        )
        if not logical_base:
            die(f"任务 {task['id']} 无法确定合入分支；请用 task_update 设置 --base")
        base_ref = resolve_base_ref(repo, logical_base, fetch=False)
        ahead = commits_ahead(wt, base_ref)
        from_cr = bool(task.get("from_changes_requested"))
        fix_file = args.fix_notes_file.strip()
        fixed = wontfix = deferred = 0

        if from_cr:
            if not fix_file:
                die(
                    "修复轮必须提供 --fix-notes-file",
                    next_cmds=["将修复子代理结论写入文件后重试"],
                )
            round_n = int(task.get("review_round") or 0)
            if round_n < 1:
                die("repair 轮 review_round 无效")
            review_path = Path(task.get("last_review_path") or "")
            if not review_path.is_file():
                die(f"缺少上轮 review 文件: {review_path}")
            reviewed_head = (task.get("reviewed_head") or "").strip()
            if not reviewed_head:
                die("缺少上轮 review 的 reviewed_head，请重新执行 task_review")
            if not is_ancestor(wt, reviewed_head, head):
                die(
                    f"修复轮 HEAD 不是上轮 review head 的后代: {reviewed_head} → {head}",
                    next_cmds=[
                        "不要重写历史；在 review head 之上追加提交",
                        "若刚做过 rebase/换基：先 task_start.py --task <id> --fresh 清空锚点，再 finish/publish/review",
                    ],
                )

            review_text = review_path.read_text(encoding="utf-8")
            expected = extract_finding_ids(review_text, round_n)
            src = Path(fix_file)
            if not src.is_file():
                die(f"notes 文件不存在: {src}")
            candidate = src.read_text(encoding="utf-8")
            if not candidate.strip():
                die(f"notes 文件为空: {src}")
            errors = validate_fix_skeleton(candidate, round_n, expected)
            if errors:
                die("fix 格式不合规:\n- " + "\n- ".join(errors))

            statuses = [
                field_value(finding_block(candidate, fid), "Status").lower()
                for fid in extract_finding_ids(candidate, round_n)
            ]
            fixed = statuses.count("fixed")
            wontfix = statuses.count("wontfix")
            deferred = statuses.count("deferred")
            if fixed and head == reviewed_head:
                die(
                    "fix notes 含 fixed 项，但相对上轮 reviewed_head 没有新提交",
                    next_cmds=["fixed 项必须有对应修复提交，否则改为 wontfix/deferred"],
                )

            dest = history_dir(m, task["id"]) / f"R{round_n}-fix.md"
            if dest.exists() and not args.force:
                die(f"目标已存在（加 --force 覆盖）: {dest}")
            archive_notes(candidate, dest, force=args.force)
            task["last_fix_path"] = str(dest.resolve())
            task["last_fix_notes"] = (
                f"fixed={fixed} wontfix={wontfix} deferred={deferred}"
            )
            if not fixed and head == reviewed_head:
                print("→ 本轮回应全部 wontfix/deferred，无新提交，允许 finish")
        else:
            if fix_file:
                die("首轮开发不要传 --fix-notes-file（仅修复轮需要）")
            start_head = (task.get("start_head") or "").strip()
            if not start_head:
                start_head = git_out(["merge-base", "HEAD", base_ref], cwd=wt)
            if head == start_head or not is_ancestor(wt, start_head, head):
                die(
                    f"相对本轮起点 {start_head} 没有追加新提交，或历史被重写",
                    next_cmds=[
                        "开发子代理需在本轮 start_head 之上至少提交一次",
                        "若刚做过 rebase/换基：先 task_start.py --task <id> --fresh 清空锚点，再 finish/publish/review",
                    ],
                )

        task["dev_head"] = head
        task["status"] = "done_dev"
        task["from_changes_requested"] = False
        save_manifest(mpath, m)

    print(f"→ task {task['id']} → done_dev (commits_ahead≈{ahead})")
    if from_cr:
        print(f"→ fix archived: {task['last_fix_path']}")
    print("→ 配置（manifest 快照）：")
    for line in batch_config_lines(snapshot):
        print(f"  {line}")
    print("下一步：python3 .../task_publish.py --workspace|--repo ... --batch ... --task ...")


if __name__ == "__main__":
    main()
