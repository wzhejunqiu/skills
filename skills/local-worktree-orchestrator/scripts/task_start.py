#!/usr/bin/env python3
"""Start or reopen a task with a verified worktree and session HEAD anchor."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional

from common import (
    add_anchor_args,
    assert_path_within,
    assert_worktree_path_allowed,
    deps_merged,
    die,
    dirty_paths,
    ensure_batch_config,
    ensure_worktree_branch,
    existing_task_worktree,
    find_manifest_from_args,
    get_task,
    git_out,
    load_manifest,
    manifest_lock,
    manifest_workspace,
    ref_exists,
    require_batch_phase,
    require_task_status,
    resolve_batch_branch_for_task,
    resolve_task_repo,
    run_git,
    save_manifest,
    snapshot_commit_skills,
    snapshot_meta,
    task_parallel_root,
    task_worktree_path,
    validate_branch_name,
)


def _branch_worktree(repo: Path, branch: str) -> Optional[Path]:
    out = git_out(["worktree", "list", "--porcelain"], cwd=repo)
    current: Optional[Path] = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            current = Path(line[len("worktree ") :])
        elif line.startswith("branch ") and current is not None:
            if line[len("branch ") :] == f"refs/heads/{branch}":
                return current
    return None


def _reopen(m: dict, task: dict, fresh: bool = False) -> None:
    previous = task["status"]
    _repo, wt, head = existing_task_worktree(m, task)
    dirty = dirty_paths(wt)
    if dirty:
        die(
            f"worktree 不干净，无法重开: {wt}\n" + "\n".join(dirty),
            next_cmds=["先提交或丢弃改动（含未跟踪文件），再 task_start 重开"],
        )

    if fresh:
        # 换基 / 历史重写（rebase、reset）之后，旧 HEAD 锚点已不可能再是祖先，
        # 必须显式清空，让 task_finish 回退到 merge-base 起点；旧审核结论一并作废。
        for key in (
            "start_head",
            "dev_head",
            "reviewed_head",
            "review_branch",
            "approved_head",
        ):
            task[key] = ""
        task["from_changes_requested"] = False
        task["status"] = "developing"
        print(f"→ reuse worktree: {wt}")
        print(f"→ task {task['id']} → developing (fresh reopen from {previous})")
        print("注意：HEAD 锚点与原审核批准已清空；finish 将以 merge-base 为起点，之后必须重新 review")
        return

    if previous == "changes_requested" and not task.get("reviewed_head"):
        die("缺少上轮 review 的 reviewed_head；请先完成 task_review")

    task["start_head"] = (
        task.get("dev_head")
        if previous == "done_dev"
        else task.get("approved_head")
        if previous == "approved"
        else task.get("reviewed_head")
        if previous == "changes_requested"
        else ""
    ) or head
    # 只有 changes_requested 重开才是修复轮；done_dev/approved 重开属于新一轮开发，
    # 否则修复完成后再次重开会被要求重写已归档的 R<n>-fix.md。
    task["from_changes_requested"] = previous == "changes_requested"
    task["status"] = "developing"
    task["dev_head"] = ""
    if previous == "approved":
        task["approved_head"] = ""
    print(f"→ reuse worktree: {wt}")
    print(f"→ task {task['id']} → developing (reopen from {previous})")


def main() -> None:
    p = argparse.ArgumentParser(description="启动或重开任务开发")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True, help="任务 id")
    p.add_argument(
        "--fresh",
        action="store_true",
        help="重开并清空 HEAD 锚点与原审核批准；仅在换基/历史重写（rebase、reset）之后使用",
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        snapshot = ensure_batch_config(m, mpath, manifest_workspace(m))
        skills = snapshot_commit_skills(snapshot)
        if skills:
            meta = snapshot_meta(snapshot)
            print(
                "→ 任务 worktree 提交信息须遵循快照 global.commit.skill: "
                + ", ".join(skills)
                + f"（来源: {meta.get('source') or 'default'}）"
            )
        require_batch_phase(m, ("developing", "integrating"))
        task = get_task(m, args.task)
        allowed = ["ready", "changes_requested", "approved", "done_dev"]
        if args.fresh:
            allowed.append("developing")
        require_task_status(task, tuple(allowed))
        branch = validate_branch_name(task["branch"])

        if task["status"] == "ready" and args.fresh:
            die("ready 任务尚未开始，无需 --fresh，直接 task_start 即可")

        if task["status"] != "ready":
            _reopen(m, task, fresh=args.fresh)
            save_manifest(mpath, m)
            return

        if not deps_merged(m, task):
            die(
                f"任务 {task['id']} 的依赖尚未全部 merged/cancelled",
                next_cmds=["python3 .../batch_status.py --workspace|--repo ... --batch ..."],
            )

        repo = resolve_task_repo(m, task)
        batch_branch = resolve_batch_branch_for_task(m, task)
        wt = task_worktree_path(m, task)
        root = task_parallel_root(m, task)
        assert_path_within(wt, root, "任务 worktree")
        assert_worktree_path_allowed(repo, wt, root)
        if wt.exists():
            die(
                f"worktree 目录已存在: {wt}",
                next_cmds=[f'git -C "{repo}" worktree remove "{wt}"'],
            )
        if not ref_exists(repo, batch_branch):
            die(f"batch 分支不存在: {batch_branch}")

        if ref_exists(repo, branch):
            occupied = _branch_worktree(repo, branch)
            if occupied is not None:
                die(f"分支 {branch} 已被 worktree 签出: {occupied}")
            run_git(["worktree", "add", str(wt), branch], cwd=repo)
            start_ref = branch
        else:
            run_git(["worktree", "add", "-b", branch, str(wt), batch_branch], cwd=repo)
            start_ref = batch_branch

        head = ensure_worktree_branch(wt, branch, "任务 worktree")
        task["worktree"] = str(wt.resolve())
        task["status"] = "developing"
        task["from_changes_requested"] = False
        task["start_head"] = head
        task["reviewed_head"] = ""
        task["review_branch"] = ""
        task["approved_head"] = ""
        task["dev_head"] = ""
        task["merged_head"] = ""
        save_manifest(mpath, m)

    print(f"→ worktree: {wt}")
    print(f"→ branch: {branch} (from {start_ref})")
    print(f"→ task {task['id']} → developing")
    print("下一步：起开发子代理；完成后 python3 .../task_finish.py ...")


if __name__ == "__main__":
    main()
