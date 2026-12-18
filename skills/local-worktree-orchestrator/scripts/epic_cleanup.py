#!/usr/bin/env python3
"""Remove task worktrees/branches; keep epic worktrees and umbrella metadata."""

from __future__ import annotations

import argparse
from pathlib import Path

from common import (
    add_anchor_args,
    assert_path_within,
    die,
    find_manifest_from_args,
    is_v2,
    load_manifest,
    manifest_lock,
    parallel_root,
    ref_exists,
    require_epic_phase,
    resolve_epic_branch_for_task,
    resolve_epic_worktree_for_task,
    resolve_task_repo,
    run_git,
    save_manifest,
    task_repo_id,
    worktree_registered,
)


def main() -> None:
    p = argparse.ArgumentParser(
        description="清理任务 worktree/分支；保留 epic worktree 与全部元数据"
    )
    add_anchor_args(p)
    p.add_argument("--epic", required=True)
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.epic)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_epic_phase(m, ("done",))

        retained = []
        if is_v2(m):
            retained.append(Path(m["epic"]["meta_dir"]))
            root_for_repo = {}
            for r in m.get("repos") or []:
                value = (r.get("epic_worktree") or "").strip()
                if value:
                    retained.append(Path(value))
                root_for_repo[r.get("id")] = Path(value).parent if value else None
        else:
            retained.append(Path(m["epic"]["worktree"]))

        for t in m.get("tasks", []):
            if t.get("status") not in ("merged", "cancelled"):
                die(f"任务 {t['id']} 状态为 {t.get('status')}，cleanup 要求 merged/cancelled")

            repo = resolve_task_repo(m, t)
            epic_wt = resolve_epic_worktree_for_task(m, t).resolve()
            epic_branch = resolve_epic_branch_for_task(m, t)

            worktree_str = (t.get("worktree") or "").strip()
            branch = (t.get("branch") or "").strip()
            if worktree_str:
                wt = Path(worktree_str)
                wt_root = (
                    root_for_repo.get(task_repo_id(m, t))
                    if is_v2(m)
                    else parallel_root(repo)
                )
                if wt_root:
                    assert_path_within(wt, wt_root, "任务 worktree")
                if wt.is_dir():
                    if wt.resolve() == epic_wt:
                        die("拒绝删除 epic worktree")
                    if not worktree_registered(repo, wt):
                        die(
                            f"目录存在但未注册为 git worktree，拒绝自动删除: {wt}",
                            next_cmds=[
                                f'确认后手动清理: rm -rf "{wt}"',
                                f'python3 .../epic_cleanup.py --workspace|--repo ... --epic "{m["epic"]["id"]}"',
                            ],
                        )
                    r = run_git(["worktree", "remove", str(wt)], cwd=repo, check=False)
                    if r.returncode != 0:
                        die(
                            f"worktree remove 失败: {wt}\n{(r.stderr or r.stdout)}",
                            next_cmds=[
                                f'手动检查后: git -C "{repo}" worktree remove "{wt}"'
                            ],
                        )
                    print(f"→ removed worktree {wt}")
                t["worktree"] = ""
                save_manifest(mpath, m)

            if branch and branch != epic_branch:
                if not ref_exists(repo, branch):
                    print(f"→ branch already gone: {branch}")
                    continue
                if t.get("status") == "merged":
                    r = run_git(
                        ["merge-base", "--is-ancestor", branch, epic_branch],
                        cwd=repo,
                        check=False,
                    )
                    if r.returncode != 0:
                        die(f"拒绝删除分支 {branch}：不是 {epic_branch} 的祖先")
                    r = run_git(["branch", "-D", branch], cwd=repo, check=False)
                else:
                    r = run_git(["branch", "-d", branch], cwd=repo, check=False)
                if r.returncode != 0:
                    if t.get("status") == "cancelled":
                        print(f"警告：cancelled 分支未安全删除（-d 失败）: {branch}")
                        continue
                    die(f"删除分支失败 {branch}: {(r.stderr or r.stdout).strip()}")
                print(f"→ deleted branch {branch}")

        save_manifest(mpath, m)

    for path in retained:
        print(f"→ retained: {path}")
    print("manifest + history 等元数据已保留（本脚本不提供 purge）。")


if __name__ == "__main__":
    main()
