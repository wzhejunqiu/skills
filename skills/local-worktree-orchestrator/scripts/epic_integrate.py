#!/usr/bin/env python3
"""Merge next approved task into that task's repo epic worktree (serial)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from common import (
    add_anchor_args,
    deps_merged,
    die,
    ensure_worktree_branch,
    find_manifest_from_args,
    is_ancestor,
    load_manifest,
    manifest_lock,
    merge_in_progress,
    ref_exists,
    require_epic_phase,
    resolve_epic_branch_for_task,
    resolve_epic_worktree_for_task,
    rev_parse,
    run_git,
    save_manifest,
    status_clean,
)


def next_integrable(m: dict):
    for t in m.get("tasks", []):
        if t.get("status") == "approved" and deps_merged(m, t):
            return t
    return None


def find_blocked(m: dict, task_id: str = ""):
    for t in m.get("tasks", []):
        if t.get("status") != "blocked":
            continue
        if task_id and t.get("id") != task_id:
            continue
        return t
    if task_id:
        die(f"没有 status=blocked 的任务: {task_id}")
    return None


def find_recoverable(m: dict, task_id: str = ""):
    for t in m.get("tasks", []):
        if t.get("status") not in ("blocked", "integrating"):
            continue
        if task_id and t.get("id") != task_id:
            continue
        return t
    if task_id:
        die(f"没有可恢复的 blocked/integrating 任务: {task_id}")
    return None


def _recover_integrating(m: dict, mpath: Path) -> None:
    """Recover manifest states left by a crash between save and merge."""
    changed = False
    pending_merge = False
    for t in m.get("tasks", []):
        if t.get("status") != "integrating":
            continue
        epic_wt = resolve_epic_worktree_for_task(m, t)
        epic_branch = resolve_epic_branch_for_task(m, t)
        if not epic_wt.is_dir():
            die(f"任务 {t['id']} 的 epic worktree 不存在: {epic_wt}")
        ensure_worktree_branch(epic_wt, epic_branch, f"epic worktree [{t.get('repo_id')}]")
        if merge_in_progress(epic_wt):
            pending_merge = True
            continue
        if is_ancestor(epic_wt, t["branch"], "HEAD"):
            t["status"] = "merged"
            t["merged_head"] = rev_parse(epic_wt, "HEAD")
            print(f"→ recovered: task {t['id']} 已合入，标记 merged")
        else:
            t["status"] = "approved"
            print(f"→ recovered: task {t['id']} 合入未完成，恢复 approved")
        changed = True
    if changed:
        save_manifest(mpath, m)
    if pending_merge:
        print(
            "注意：仍有任务处于未完成 merge；请解决冲突后 --continue，"
            "或使用 --abort 回退。",
            file=sys.stderr,
        )


def _abort(args, m: dict, mpath: Path) -> None:
    task = find_recoverable(m, args.task.strip())
    if not task:
        die("没有可回退的 blocked/integrating 任务")
    epic_wt = resolve_epic_worktree_for_task(m, task)
    epic_branch = resolve_epic_branch_for_task(m, task)
    if not epic_wt.is_dir():
        die(f"epic worktree 不存在: {epic_wt}")
    ensure_worktree_branch(epic_wt, epic_branch, "epic worktree")
    if merge_in_progress(epic_wt):
        run_git(["merge", "--abort"], cwd=epic_wt, check=False)
        if merge_in_progress(epic_wt):
            die(
                f"merge --abort 失败: {epic_wt}",
                next_cmds=[f'git -C "{epic_wt}" merge --abort'],
            )
    if not status_clean(epic_wt):
        die(f"epic worktree 仍不干净，无法回退: {epic_wt}")
    task["status"] = "approved"
    save_manifest(mpath, m)
    print(f"→ task {task['id']} → approved (merge aborted)")
    print("下一步：处理冲突原因后重新 epic_integrate")


def main() -> None:
    p = argparse.ArgumentParser(description="将下一个 approved 任务 merge 进对应仓 epic")
    add_anchor_args(p)
    p.add_argument("--epic", required=True)
    p.add_argument("--task", default="", help="可选：指定任务 id（合入/continue/abort）")
    p.add_argument(
        "--continue",
        dest="cont",
        action="store_true",
        help="冲突解决并提交后继续完成 blocked 任务",
    )
    p.add_argument(
        "--abort",
        dest="abort",
        action="store_true",
        help="放弃当前冲突，任务恢复 approved",
    )
    args = p.parse_args()

    if args.cont and args.abort:
        die("--continue 与 --abort 不能同时使用")

    mpath, _kind, anchor = find_manifest_from_args(args, args.epic)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_epic_phase(m, ("integrating",))
        epic_id = m["epic"]["id"]

        _recover_integrating(m, mpath)

        if args.abort:
            _abort(args, m, mpath)
            return

        if args.cont:
            task = find_blocked(m, args.task.strip())
            if not task:
                die("没有 status=blocked 的任务可 --continue")
            epic_wt = resolve_epic_worktree_for_task(m, task)
            epic_branch = resolve_epic_branch_for_task(m, task)
            if not epic_wt.is_dir():
                die(f"epic worktree 不存在: {epic_wt}")
            ensure_worktree_branch(epic_wt, epic_branch, "epic worktree")
            if merge_in_progress(epic_wt):
                die(
                    "仍有未完成的 merge；请在该仓 epic worktree 解决冲突并 git commit 后再 --continue，"
                    "或使用 --abort 回退"
                )
            if not status_clean(epic_wt):
                die("epic worktree 工作区不干净，无法 --continue")
            approved_head = (task.get("approved_head") or "").strip()
            if not approved_head:
                die(f"任务 {task['id']} 缺少 approved_head；请重新审核")
            if not ref_exists(epic_wt, task["branch"]):
                die(f"任务分支不存在: {task['branch']}")
            branch_tip = rev_parse(epic_wt, task["branch"])
            if branch_tip != approved_head:
                die(
                    f"任务分支 tip={branch_tip} 与 approved_head={approved_head} 不一致；需重新审核"
                )
            task_wt = (task.get("worktree") or "").strip()
            if task_wt:
                task_head = ensure_worktree_branch(
                    Path(task_wt), task["branch"], "任务 worktree"
                )
                if task_head != approved_head:
                    die("任务 worktree HEAD 与 approved_head 不一致")
            if not is_ancestor(epic_wt, task["branch"], "HEAD"):
                die(
                    f"任务分支 {task['branch']} 尚未合入 epic HEAD；"
                    "--continue 只接受已真正包含该分支的提交",
                    next_cmds=[
                        "确认已解决冲突并 git commit，且提交包含任务分支全部改动",
                        f'python3 .../epic_integrate.py --abort --epic "{epic_id}" '
                        f'--task "{task["id"]}"',
                    ],
                )
            task["status"] = "merged"
            task["merged_head"] = rev_parse(epic_wt, "HEAD")
            _refresh_ready(m)
            save_manifest(mpath, m)
            print(f"→ task {task['id']} → merged (--continue)")
            nxt = next_integrable(m)
            if nxt:
                print(f"下一步可合: {nxt['id']}")
            else:
                print("无更多可合任务；若全部 merged/cancelled → epic_advance --to done")
            return

        task = next_integrable(m)
        if not task:
            die(
                "没有可合入的 approved 任务（检查依赖是否已 merged）",
                next_cmds=["python3 .../epic_status.py --workspace|--repo ... --epic ..."],
            )
        if args.task and args.task != task["id"]:
            die(
                f"下一个可合任务是 {task['id']}，不是 {args.task}（须按拓扑序）",
            )

        epic_wt = resolve_epic_worktree_for_task(m, task)
        epic_branch = resolve_epic_branch_for_task(m, task)
        if not epic_wt.is_dir():
            die(f"epic worktree 不存在: {epic_wt}")
        ensure_worktree_branch(epic_wt, epic_branch, "epic worktree")

        if not status_clean(epic_wt):
            die(f"epic worktree 不干净: {epic_wt}")

        branch = task["branch"]
        if not ref_exists(epic_wt, branch):
            die(
                f"任务分支不存在: {branch}",
                next_cmds=["检查分支是否被删除；必要时重新 task_start 或修正 manifest"],
            )
        approved_head = (task.get("approved_head") or "").strip()
        if not approved_head:
            die(
                f"任务 {task['id']} 缺少 approved_head；请重新执行 task_review --pass",
            )
        branch_tip = rev_parse(epic_wt, branch)
        if branch_tip != approved_head:
            die(
                f"任务分支 {branch} tip={branch_tip} 与审核时的 approved_head={approved_head} 不一致",
                next_cmds=["任务分支在审核后有新提交；请重新审核（task_review）"],
            )
        task_wt = (task.get("worktree") or "").strip()
        if task_wt:
            task_wt_path = Path(task_wt)
            if not task_wt_path.is_dir():
                die(f"任务 worktree 不存在: {task_wt_path}")
            task_head = ensure_worktree_branch(
                task_wt_path, branch, "任务 worktree"
            )
            if task_head != approved_head:
                die(
                    f"任务 worktree HEAD={task_head} 与 approved_head={approved_head} 不一致"
                )

        task["status"] = "integrating"
        save_manifest(mpath, m)

        r = run_git(
            ["merge", "--no-ff", "-m", f"Merge task {task['id']} ({branch})", branch],
            cwd=epic_wt,
            check=False,
        )
        if r.returncode != 0:
            print(r.stdout or "")
            print(r.stderr or "", file=sys.stderr)
            if merge_in_progress(epic_wt):
                task["status"] = "blocked"
                save_manifest(mpath, m)
                die(
                    f"merge 冲突，任务 {task['id']} → blocked。"
                    "合入处理子代理仅在该仓 epic worktree 解冲突并提交，然后：",
                    next_cmds=[
                        f'python3 .../epic_integrate.py --workspace|--repo "{anchor}" '
                        f'--epic "{epic_id}" --task "{task["id"]}" --continue',
                        f'python3 .../epic_integrate.py --workspace|--repo "{anchor}" '
                        f'--epic "{epic_id}" --task "{task["id"]}" --abort',
                    ],
                )
            task["status"] = "approved"
            save_manifest(mpath, m)
            die(
                f"merge 失败（非冲突原因），任务 {task['id']} 已恢复 approved",
                next_cmds=["检查分支是否存在、是否有未合并路径或 git 权限问题"],
            )

        if not is_ancestor(epic_wt, branch, "HEAD"):
            task["status"] = "approved"
            save_manifest(mpath, m)
            die(
                f"merge 返回成功但 {branch} 不是 HEAD 的祖先，状态未推进",
            )

        task["status"] = "merged"
        task["merged_head"] = rev_parse(epic_wt, "HEAD")
        _refresh_ready(m)
        save_manifest(mpath, m)
        print(f"→ merged {task['id']} ({branch}) into {epic_branch}")
        nxt = next_integrable(m)
        if nxt:
            print(f"下一步可合: {nxt['id']}")
        else:
            left = [
                t["id"]
                for t in m["tasks"]
                if t["status"] not in ("merged", "cancelled")
            ]
            if left:
                print(f"仍有未合任务（可能未 approved 或等依赖）: {', '.join(left)}")
            else:
                print("全部 merged/cancelled。下一步：python3 .../epic_advance.py --to done")


def _refresh_ready(m: dict) -> None:
    for t in m.get("tasks", []):
        if t.get("status") == "planned" and deps_merged(m, t):
            t["status"] = "ready"


if __name__ == "__main__":
    main()
