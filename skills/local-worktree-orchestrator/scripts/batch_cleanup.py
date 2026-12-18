#!/usr/bin/env python3
"""Remove task worktrees/branches; keep batch worktrees and umbrella metadata."""

from __future__ import annotations

import argparse
from pathlib import Path

from common import (
    add_anchor_args,
    assert_path_within,
    die,
    find_manifest_from_args,
    is_ancestor,
    is_v2,
    load_manifest,
    manifest_lock,
    parallel_root,
    ref_exists,
    require_batch_phase,
    resolve_batch_branch_for_task,
    resolve_batch_worktree_for_task,
    resolve_task_repo,
    run_git,
    save_manifest,
    task_repo_id,
    worktree_registered,
)


def main() -> None:
    p = argparse.ArgumentParser(
        description="清理任务 worktree/分支；保留 batch worktree 与全部元数据"
    )
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("done",))

        retained = []
        pending = []
        if is_v2(m):
            retained.append(Path(m["batch"]["meta_dir"]))
            root_for_repo = {}
            for r in m.get("repos") or []:
                value = (r.get("batch_worktree") or "").strip()
                if value:
                    retained.append(Path(value))
                root_for_repo[r.get("id")] = Path(value).parent if value else None
        else:
            retained.append(Path(m["batch"]["worktree"]))

        for t in m.get("tasks", []):
            if t.get("status") not in ("merged", "cancelled"):
                die(f"任务 {t['id']} 状态为 {t.get('status')}，cleanup 要求 merged/cancelled")

            repo = resolve_task_repo(m, t)
            batch_wt = resolve_batch_worktree_for_task(m, t).resolve()
            batch_branch = resolve_batch_branch_for_task(m, t)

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
                    if wt.resolve() == batch_wt:
                        die("拒绝删除 batch worktree")
                    if not worktree_registered(repo, wt):
                        print(f"警告：目录存在但未注册为 git worktree，跳过: {wt}")
                        pending.append(
                            f"{t['id']}: 未注册 worktree {wt}（确认后可手动 rm -rf）"
                        )
                        continue
                    r = run_git(["worktree", "remove", str(wt)], cwd=repo, check=False)
                    if r.returncode != 0:
                        # 常见于 cancelled 任务还有未提交改动；跳过而不是中断整批清理。
                        print(
                            f"警告：worktree remove 失败，跳过任务 {t['id']}: {wt}\n"
                            f"{(r.stderr or r.stdout).strip()}"
                        )
                        pending.append(
                            f"{t['id']}: worktree 未移除 {wt}"
                            f'（确认改动后 git -C "{repo}" worktree remove --force "{wt}"）'
                        )
                        continue
                    print(f"→ removed worktree {wt}")
                t["worktree"] = ""
                save_manifest(mpath, m)

            if branch and branch != batch_branch:
                if not ref_exists(repo, branch):
                    print(f"→ branch already gone: {branch}")
                    continue
                if t.get("status") == "merged":
                    merged_head = (t.get("merged_head") or "").strip()
                    linear_ok = bool(merged_head) and is_ancestor(repo, merged_head, batch_branch)
                    legacy_ok = is_ancestor(repo, branch, batch_branch)
                    if not linear_ok and not legacy_ok:
                        print(
                            f"警告：分支 {branch} 既不是 {batch_branch} 的祖先，"
                            f"merged_head={merged_head or '-'} 也不在 {batch_branch} 上，保留不删"
                        )
                        pending.append(f"{t['id']}: 分支 {branch} 未合入 {batch_branch}，请核查状态")
                        continue
                    r = run_git(["branch", "-D", branch], cwd=repo)
                else:
                    r = run_git(["branch", "-d", branch], cwd=repo, check=False)
                if r.returncode != 0:
                    print(f"警告：分支未删除 {branch}: {(r.stderr or r.stdout).strip()}")
                    pending.append(f"{t['id']}: 分支 {branch} 保留（-d/-D 失败）")
                    continue
                print(f"→ deleted branch {branch}")

        save_manifest(mpath, m)

    for path in retained:
        print(f"→ retained: {path}")
    if pending:
        print("以下任务未完全清理（处理后重跑 batch_cleanup 即可，幂等）：")
        for item in pending:
            print(f"  - {item}")
    print("manifest + history 等元数据已保留（本脚本不提供 purge）。")


if __name__ == "__main__":
    main()
