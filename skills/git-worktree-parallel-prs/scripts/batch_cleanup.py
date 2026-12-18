#!/usr/bin/env python3
"""Safely remove terminal task worktrees/branches; retain all batch metadata."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from common import (
    add_anchor_args,
    assert_worktree_path_allowed,
    die,
    find_manifest_from_args,
    load_manifest,
    manifest_lock,
    meta_dir_for_manifest,
    ref_exists,
    require_batch_phase,
    resolve_task_repo,
    run_gh,
    run_git,
    save_manifest,
    status_clean,
    task_parallel_root,
    worktree_registered,
)


def main() -> None:
    p = argparse.ArgumentParser(description="清理终态任务 worktree/本地分支；保留元数据")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("done",))
        meta = meta_dir_for_manifest(m)
        pruned_repos: set[str] = set()
        pending = []
        for task in m.get("tasks", []):
            status = task.get("status")
            if status not in ("merged", "cancelled"):
                die(f"任务 {task['id']} 状态为 {status}，cleanup 要求 merged/cancelled")
            repo = resolve_task_repo(m, task)
            if str(repo) not in pruned_repos:
                run_git(["worktree", "prune"], cwd=repo, check=False)
                pruned_repos.add(str(repo))

            raw_wt = (task.get("worktree") or "").strip()
            branch = (task.get("branch") or "").strip()
            if raw_wt:
                wt = Path(raw_wt)
                root = task_parallel_root(m, task)
                assert_worktree_path_allowed(repo, wt, root)
                if wt.is_dir():
                    if not worktree_registered(repo, wt):
                        print(f"警告：目录存在但未注册为 git worktree，跳过: {wt}")
                        pending.append(f"{task['id']}: 未注册 worktree {wt}（确认后可手动 rm -rf）")
                        continue
                    if not status_clean(wt):
                        print(f"警告：worktree 不干净，跳过任务 {task['id']}: {wt}")
                        pending.append(
                            f"{task['id']}: worktree 不干净 {wt}（提交或丢弃改动后重跑）"
                        )
                        continue
                    result = run_git(["worktree", "remove", str(wt)], cwd=repo, check=False)
                    if result.returncode != 0:
                        # 脏 worktree（如 cancelled 任务的未提交改动）不阻断其他任务清理。
                        print(
                            f"警告：worktree remove 失败，跳过任务 {task['id']}: {wt}\n"
                            f"{(result.stderr or result.stdout).strip()}"
                        )
                        pending.append(
                            f"{task['id']}: worktree 未移除 {wt}"
                            f'（确认改动后 git -C "{repo}" worktree remove --force "{wt}"）'
                        )
                        continue
                    print(f"→ removed worktree {wt}")
                else:
                    print(f"→ worktree 已不存在: {wt}")
                task["worktree"] = ""
                save_manifest(mpath, m)

            if not branch or not ref_exists(repo, branch):
                if branch:
                    print(f"→ branch already gone: {branch}")
                continue
            if status == "merged":
                number = task.get("pr_number")
                confirmed = False
                if number:
                    view = run_gh(
                        ["pr", "view", str(number), "--json", "state"],
                        cwd=repo,
                        check=False,
                    )
                    info = json.loads(view.stdout or "{}") if view.returncode == 0 else {}
                    confirmed = info.get("state") == "MERGED"
                if not confirmed:
                    # 未确认 MERGED 时绝不强删；跳过分支保留，允许继续清理其它任务。
                    print(f"警告：任务 {task['id']} 的 PR 未确认 MERGED，保留分支 {branch}")
                    pending.append(f"{task['id']}: 分支 {branch} 保留（PR 未确认 MERGED 或缺少 pr_number）")
                    continue

            result = run_git(["branch", "-d", branch], cwd=repo, check=False)
            if result.returncode == 0:
                print(f"→ deleted branch {branch}")
            elif status == "cancelled":
                print(f"警告：cancelled 分支未安全删除（-d 失败）: {branch}")
                pending.append(f"{task['id']}: cancelled 分支 {branch} 保留")
            else:
                forced = run_git(["branch", "-D", branch], cwd=repo, check=False)
                if forced.returncode == 0:
                    print(f"→ deleted branch {branch} (-D; PR 已确认 MERGED)")
                else:
                    print(f"警告：删除本地分支失败 {branch}: {(forced.stderr or forced.stdout or '').strip()}")
                    pending.append(f"{task['id']}: 分支 {branch} 删除失败")

        save_manifest(mpath, m)
    print(f"→ retained metadata: {meta}")
    if pending:
        print("以下任务未完全清理（处理后重跑 batch_cleanup 即可，幂等）：")
        for item in pending:
            print(f"  - {item}")
    print("manifest + history 等元数据已保留（本脚本不提供 purge）。")


if __name__ == "__main__":
    main()
