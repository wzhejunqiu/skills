#!/usr/bin/env python3
"""Cherry-pick the next approved task onto that task's repo batch branch (serial, linear)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from common import (
    add_anchor_args,
    cherry_pick_in_progress,
    commit_range_list,
    commits_ahead,
    deps_merged,
    die,
    dirty_paths,
    ensure_worktree_branch,
    find_manifest_from_args,
    git_out,
    is_ancestor,
    load_manifest,
    manifest_lock,
    merge_in_progress,
    ref_exists,
    require_batch_phase,
    resolve_batch_branch_for_task,
    resolve_batch_worktree_for_task,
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


def _integration_anchor(task: dict) -> tuple[str, int]:
    from_head = (task.get("integrating_from_head") or "").strip()
    try:
        expected = int(task.get("integrating_commits") or 0)
    except (TypeError, ValueError):
        expected = 0
    return from_head, expected


def _integration_complete(task: dict, batch_wt: Path) -> bool:
    from_head, expected = _integration_anchor(task)
    if not from_head or expected <= 0:
        return False
    if not status_clean(batch_wt):
        return False
    return commits_ahead(batch_wt, from_head) == expected


def _mark_merged(m: dict, mpath: Path, task: dict, batch_wt: Path, suffix: str = "") -> None:
    task["status"] = "merged"
    task["merged_head"] = rev_parse(batch_wt, "HEAD")
    _refresh_ready(m)
    save_manifest(mpath, m)
    print(f"→ task {task['id']} → merged{suffix}")


def _rollback_unfinished(
    m: dict, mpath: Path, task: dict, batch_wt: Path, allow_dirty: bool = False
) -> None:
    """Reset an interrupted linear integration back to its anchor before resuming."""
    from_head, _expected = _integration_anchor(task)
    if from_head:
        now = rev_parse(batch_wt, "HEAD")
        if now != from_head:
            if not status_clean(batch_wt) and not allow_dirty:
                die(
                    f"batch worktree 不干净，无法回滚任务 {task['id']} 的未完成集成: {batch_wt}",
                    next_cmds=["先提交或丢弃改动，再重跑 batch_integrate 或 --abort"],
                )
            run_git(["reset", "--hard", from_head], cwd=batch_wt, check=False)
    task["status"] = "approved"
    save_manifest(mpath, m)


def _recover_integrating(m: dict, mpath: Path) -> None:
    """Recover manifest states left by a crash between save and cherry-pick."""
    changed = False
    pending = False
    for t in m.get("tasks", []):
        if t.get("status") != "integrating":
            continue
        batch_wt = resolve_batch_worktree_for_task(m, t)
        batch_branch = resolve_batch_branch_for_task(m, t)
        if not batch_wt.is_dir():
            die(f"任务 {t['id']} 的 batch worktree 不存在: {batch_wt}")
        ensure_worktree_branch(batch_wt, batch_branch, f"batch worktree [{t.get('repo_id')}]")
        if cherry_pick_in_progress(batch_wt) or merge_in_progress(batch_wt):
            # 崩溃发生在 cherry-pick/merge 冲突之后、写 blocked 之前：必须补记 blocked，
            # 否则 --continue（find_blocked）永远找不到该任务。
            t["status"] = "blocked"
            changed = True
            pending = True
            print(
                f"→ recovered: task {t['id']} 存在未完成 cherry-pick/merge，标记 blocked",
                file=sys.stderr,
            )
            continue
        from_head, _expected = _integration_anchor(t)
        if not from_head:
            # 旧 manifest：没有线性锚点，退回旧的祖先判定。
            if is_ancestor(batch_wt, t["branch"], "HEAD"):
                t["status"] = "merged"
                t["merged_head"] = rev_parse(batch_wt, "HEAD")
                print(f"→ recovered: task {t['id']} 已合入，标记 merged")
            else:
                t["status"] = "approved"
                print(f"→ recovered: task {t['id']} 合入未完成，恢复 approved")
            changed = True
            continue
        if _integration_complete(t, batch_wt):
            t["status"] = "merged"
            t["merged_head"] = rev_parse(batch_wt, "HEAD")
            print(f"→ recovered: task {t['id']} 已线性合入，标记 merged")
        else:
            _rollback_unfinished(m, mpath, t, batch_wt)
            print(f"→ recovered: task {t['id']} 合入未完成，回滚并恢复 approved")
        changed = True
    if changed:
        save_manifest(mpath, m)
    if pending:
        print(
            "注意：仍有任务处于未完成 cherry-pick；请解决冲突并 git cherry-pick --continue 后"
            "再 --continue，或使用 --abort 回退。",
            file=sys.stderr,
        )


def _abort(args, m: dict, mpath: Path) -> None:
    task = find_recoverable(m, args.task.strip())
    if not task:
        die("没有可回退的 blocked/integrating 任务")
    batch_wt = resolve_batch_worktree_for_task(m, task)
    batch_branch = resolve_batch_branch_for_task(m, task)
    if not batch_wt.is_dir():
        die(f"batch worktree 不存在: {batch_wt}")
    ensure_worktree_branch(batch_wt, batch_branch, "batch worktree")
    if merge_in_progress(batch_wt):
        run_git(["merge", "--abort"], cwd=batch_wt, check=False)
        if merge_in_progress(batch_wt):
            die(
                f"merge --abort 失败（旧布局遗留 merge）: {batch_wt}",
                next_cmds=[f'git -C "{batch_wt}" merge --abort'],
            )
    if cherry_pick_in_progress(batch_wt):
        run_git(["cherry-pick", "--abort"], cwd=batch_wt, check=False)
        if cherry_pick_in_progress(batch_wt):
            die(
                f"cherry-pick --abort 失败: {batch_wt}",
                next_cmds=[f'git -C "{batch_wt}" cherry-pick --abort'],
            )
    from_head, _expected = _integration_anchor(task)
    if from_head:
        now = rev_parse(batch_wt, "HEAD")
        if now != from_head:
            if not status_clean(batch_wt):
                die(f"batch worktree 不干净，无法回退: {batch_wt}")
            run_git(["reset", "--hard", from_head], cwd=batch_wt, check=False)
    dirty = dirty_paths(batch_wt)
    if dirty:
        die(f"batch worktree 仍不干净，无法回退: {batch_wt}\n" + "\n".join(dirty))
    task["status"] = "approved"
    task["merged_head"] = ""
    save_manifest(mpath, m)
    print(f"→ task {task['id']} → approved (linear integration aborted)")
    print("下一步：处理冲突原因后重新 batch_integrate")


def _pending_commits(batch_wt: Path, batch_branch: str, branch: str) -> list[str]:
    return commit_range_list(batch_wt, f"{batch_branch}..{branch}")


def _start_integration(
    m: dict, mpath: Path, task: dict, batch_wt: Path, batch_branch: str, anchor: Path
) -> None:
    branch = task["branch"]
    approved_head = (task.get("approved_head") or "").strip()
    if not approved_head:
        die(f"任务 {task['id']} 缺少 approved_head；请重新执行 task_review --pass")
    if not ref_exists(batch_wt, branch):
        die(
            f"任务分支不存在: {branch}",
            next_cmds=["检查分支是否被删除；必要时重新 task_start 或修正 manifest"],
        )
    branch_tip = rev_parse(batch_wt, branch)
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
        task_head = ensure_worktree_branch(task_wt_path, branch, "任务 worktree")
        if task_head != approved_head:
            die(f"任务 worktree HEAD={task_head} 与 approved_head={approved_head} 不一致")

    merge_commits = git_out(
        ["rev-list", "--merges", f"{batch_branch}..{branch}"], cwd=batch_wt
    ).split()
    if merge_commits:
        die(
            f"任务分支 {branch} 含 merge commit，无法线性集成: {', '.join(merge_commits)}",
            next_cmds=[
                "任务 worktree 内先 rebase/整理为线性提交（每个子任务一个普通 commit）",
                "禁止在任务分支上 merge 其他分支；需要同步时用 rebase",
            ],
        )

    from_head = rev_parse(batch_wt, "HEAD")
    pending = _pending_commits(batch_wt, batch_branch, branch)
    task["status"] = "integrating"
    task["integrating_from_head"] = from_head
    task["integrating_commits"] = len(pending)
    save_manifest(mpath, m)

    if not pending:
        # 任务提交已全部在 batch 分支上（重跑或快进场景），无需再 cherry-pick。
        _mark_merged(m, mpath, task, batch_wt, " (already linear)")
        return

    r = run_git(["cherry-pick", *pending], cwd=batch_wt, check=False)
    if r.returncode != 0:
        print(r.stdout or "")
        print(r.stderr or "", file=sys.stderr)
        if cherry_pick_in_progress(batch_wt):
            task["status"] = "blocked"
            save_manifest(mpath, m)
            die(
                f"cherry-pick 冲突，任务 {task['id']} → blocked。"
                "合入处理子代理仅在该仓 batch worktree 解冲突并执行 "
                "git cherry-pick --continue，然后：",
                next_cmds=[
                    f'python3 .../batch_integrate.py --workspace|--repo "{anchor}" '
                    f'--batch "{m["batch"]["id"]}" --task "{task["id"]}" --continue',
                    f'python3 .../batch_integrate.py --workspace|--repo "{anchor}" '
                    f'--batch "{m["batch"]["id"]}" --task "{task["id"]}" --abort',
                ],
            )
        _rollback_unfinished(m, mpath, task, batch_wt, allow_dirty=True)
        die(
            f"cherry-pick 失败（非冲突原因），任务 {task['id']} 已回滚到 approved",
            next_cmds=["检查分支是否存在、是否有未合并路径或 git 权限问题"],
        )

    if not _integration_complete(task, batch_wt):
        _rollback_unfinished(m, mpath, task, batch_wt, allow_dirty=True)
        die(
            f"cherry-pick 返回成功但提交数/工作区校验未通过，任务 {task['id']} 已回滚到 approved",
        )

    _mark_merged(m, mpath, task, batch_wt)


def main() -> None:
    p = argparse.ArgumentParser(
        description="将下一个 approved 任务线性 cherry-pick 进对应仓 batch"
    )
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", default="", help="可选：指定任务 id（合入/continue/abort）")
    p.add_argument(
        "--continue",
        dest="cont",
        action="store_true",
        help="冲突解决并 git cherry-pick --continue 后继续完成 blocked 任务",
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

    mpath, _kind, anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("integrating",))
        batch_id = m["batch"]["id"]

        _recover_integrating(m, mpath)

        if args.abort:
            _abort(args, m, mpath)
            return

        if args.cont:
            task = find_blocked(m, args.task.strip())
            if not task:
                die("没有 status=blocked 的任务可 --continue")
            batch_wt = resolve_batch_worktree_for_task(m, task)
            batch_branch = resolve_batch_branch_for_task(m, task)
            if not batch_wt.is_dir():
                die(f"batch worktree 不存在: {batch_wt}")
            ensure_worktree_branch(batch_wt, batch_branch, "batch worktree")
            if merge_in_progress(batch_wt):
                die(
                    "仍有未完成的 merge（旧布局）；请在该仓 batch worktree 解决冲突并 "
                    "git commit 后再 --continue，或使用 --abort 回退"
                )
            if cherry_pick_in_progress(batch_wt):
                die(
                    "仍有未完成的 cherry-pick；请在该仓 batch worktree 解决冲突并 "
                    "git cherry-pick --continue 后再 --continue，或使用 --abort 回退"
                )
            dirty = dirty_paths(batch_wt)
            if dirty:
                die("batch worktree 工作区不干净，无法 --continue\n" + "\n".join(dirty))
            approved_head = (task.get("approved_head") or "").strip()
            if not approved_head:
                die(f"任务 {task['id']} 缺少 approved_head；请重新审核")
            if not ref_exists(batch_wt, task["branch"]):
                die(f"任务分支不存在: {task['branch']}")
            branch_tip = rev_parse(batch_wt, task["branch"])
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
            from_head, expected = _integration_anchor(task)
            if from_head:
                complete = _integration_complete(task, batch_wt)
            else:
                # 旧布局 continue：没有线性锚点，退回任务分支祖先判定。
                complete = is_ancestor(batch_wt, task["branch"], "HEAD")
            if not complete:
                die(
                    "线性合入尚未完成：batch 分支提交数或工作区不达预期"
                    f"（锚点 {from_head or '-'}，期望 {expected} 个提交）。"
                    "请确认已解决冲突并 git cherry-pick --continue，必要时 --abort 重来",
                    next_cmds=[
                        f'python3 .../batch_integrate.py --abort --batch "{batch_id}" '
                        f'--task "{task["id"]}"',
                    ],
                )
            _mark_merged(m, mpath, task, batch_wt, " (--continue)")
            nxt = next_integrable(m)
            if nxt:
                print(f"下一步可合: {nxt['id']}")
            else:
                print("无更多可合任务；若全部 merged/cancelled → batch_advance --to done")
            return

        task = next_integrable(m)
        if not task:
            die(
                "没有可合入的 approved 任务（检查依赖是否已 merged）",
                next_cmds=["python3 .../batch_status.py --workspace|--repo ... --batch ..."],
            )
        if args.task and args.task != task["id"]:
            die(
                f"下一个可合任务是 {task['id']}，不是 {args.task}"
                "（按任务声明顺序串行合入；依赖仍须已 merged/cancelled）",
            )

        batch_wt = resolve_batch_worktree_for_task(m, task)
        batch_branch = resolve_batch_branch_for_task(m, task)
        if not batch_wt.is_dir():
            die(f"batch worktree 不存在: {batch_wt}")
        ensure_worktree_branch(batch_wt, batch_branch, "batch worktree")

        dirty = dirty_paths(batch_wt)
        if dirty:
            die(f"batch worktree 不干净: {batch_wt}\n" + "\n".join(dirty))

        _start_integration(m, mpath, task, batch_wt, batch_branch, anchor)
        print(f"→ merged {task['id']} ({task['branch']}) into {batch_branch} (linear)")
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
                print("全部 merged/cancelled。下一步：python3 .../batch_advance.py --to done")


def _refresh_ready(m: dict) -> None:
    for t in m.get("tasks", []):
        if t.get("status") == "planned" and deps_merged(m, t):
            t["status"] = "ready"


if __name__ == "__main__":
    main()
