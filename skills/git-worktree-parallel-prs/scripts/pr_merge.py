#!/usr/bin/env python3
"""Merge the exact approved PR HEAD via gh, with recovery and abort paths."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from common import (
    add_anchor_args,
    default_base_for_repo,
    deps_merged,
    die,
    dirty_paths,
    ensure_batch_config,
    existing_task_worktree,
    find_manifest_from_args,
    load_manifest,
    manifest_lock,
    manifest_workspace,
    normalize_base_name,
    require_batch_phase,
    resolve_task_repo,
    run_gh,
    save_manifest,
    snapshot_merge_method,
    snapshot_merge_mode,
    status_clean,
    task_repo_id,
)


def next_integrable(m: dict):
    for t in m.get("tasks", []):
        if t.get("status") == "approved" and deps_merged(m, t):
            return t
    return None


def find_blocked(m: dict, task_id: str = ""):
    for t in m.get("tasks", []):
        if t.get("status") == "blocked" and (not task_id or t.get("id") == task_id):
            return t
    if task_id:
        die(f"没有 status=blocked 的任务: {task_id}")
    return None


def _view(repo: Path, number: int, fields: str) -> dict:
    result = run_gh(
        ["pr", "view", str(number), "--json", fields], cwd=repo, check=False
    )
    if result.returncode != 0:
        die(f"gh pr view #{number} 失败: {(result.stderr or result.stdout or '').strip()}")
    return json.loads(result.stdout or "{}")


def _expected_base(m: dict, task: dict) -> str:
    expected = normalize_base_name(
        task.get("base") or default_base_for_repo(m, task_repo_id(m, task))
    )
    if not expected:
        die(
            f"任务 {task['id']} 缺少合入分支 base；请 task_update --base",
            next_cmds=["不自动猜 main/develop/master"],
        )
    return expected


def _verify_approved(m: dict, task: dict) -> tuple[Path, int]:
    approved = (task.get("approved_head") or "").strip()
    if not approved:
        die(f"任务 {task['id']} 缺少 approved_head；请重新审核")
    repo, wt, head = existing_task_worktree(m, task)
    dirty = dirty_paths(wt)
    if dirty:
        die(f"任务 worktree 不干净，无法合入: {wt}\n" + "\n".join(dirty))
    if head != approved:
        die(
            f"任务本地 HEAD={head} 与 approved_head={approved} 不一致",
            next_cmds=["若已回到 approved，task_start 重开 → finish → publish → 重新 review；blocked 则先 pr_merge --abort"],
        )
    info = _view(repo, int(task["pr_number"]), "state,headRefOid,baseRefName")
    if info.get("headRefOid") != approved:
        die(
            f"PR 远端 head={info.get('headRefOid')} 与 approved_head={approved} 不一致",
            next_cmds=["task_start/pr_merge --abort 后重开 → finish → publish → 重新 review"],
        )
    actual_base = normalize_base_name(info.get("baseRefName") or "")
    expected = _expected_base(m, task)
    if actual_base != expected:
        die(f"PR base={actual_base} 与任务 base={expected} 不一致")
    return repo, head


def _recover_integrating(m: dict, mpath: Path) -> None:
    changed = False
    for task in m.get("tasks", []):
        if task.get("status") != "integrating":
            continue
        number = task.get("pr_number")
        if not number:
            die(f"integrating 任务 {task['id']} 缺少 pr_number")
        repo = resolve_task_repo(m, task)
        info = _view(repo, int(number), "state")
        if info.get("state") == "MERGED":
            task["status"] = "merged"
            print(f"→ recovered: task {task['id']} 远端已 MERGED")
        else:
            task["status"] = "approved"
            print(f"→ recovered: task {task['id']} 尚未合入，恢复 approved")
        changed = True
    if changed:
        save_manifest(mpath, m)


def _do_merge(repo: Path, task: dict, method: str, delete_branch: bool, expected_base: str, approved_head: str) -> bool:
    number = int(task["pr_number"])
    info = _view(
        repo,
        number,
        "state,isDraft,mergeable,mergeStateStatus,baseRefName,headRefOid,url",
    )
    if info.get("state") == "MERGED":
        return True
    if info.get("state") != "OPEN":
        return False
    if info.get("headRefOid") != approved_head:
        print(f"PR #{number} 远端 head 已变化，不能沿用旧批准", file=sys.stderr)
        return False
    actual_base = normalize_base_name(info.get("baseRefName") or "")
    if actual_base != expected_base:
        print(f"PR #{number} base={actual_base}，期望 {expected_base}", file=sys.stderr)
        return False
    mergeable = str(info.get("mergeable") or "")
    merge_state = str(info.get("mergeStateStatus") or "")
    if mergeable == "CONFLICTING" or merge_state == "DIRTY":
        print(f"PR #{number} 存在冲突，请处理后 --continue", file=sys.stderr)
        return False
    if merge_state in ("BLOCKED", "UNSTABLE", "BEHIND"):
        print(f"PR #{number} mergeStateStatus={merge_state}，将尝试合入", file=sys.stderr)
    if info.get("isDraft"):
        ready = run_gh(["pr", "ready", str(number)], cwd=repo, check=False)
        if ready.returncode != 0:
            return False
    merge_args = ["pr", "merge", str(number), f"--{method}"]
    if delete_branch:
        merge_args.append("--delete-branch")
    result = run_gh(merge_args, cwd=repo, check=False)
    if result.returncode != 0:
        print(result.stdout or "", file=sys.stdout)
        print(result.stderr or "", file=sys.stderr)
        return False
    confirmed = _view(repo, number, "state")
    if confirmed.get("state") != "MERGED":
        print(f"PR #{number} merge 后状态仍未确认为 MERGED", file=sys.stderr)
        return False
    return True


def main() -> None:
    p = argparse.ArgumentParser(description="合入下一个 approved PR")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", default="", help="指定任务 id（须为下一个可合/可恢复）")
    p.add_argument(
        "--method",
        choices=["squash", "merge", "rebase"],
        default=None,
        help="合入方式；缺省沿用该任务上次尝试的方式，首次默认为 squash",
    )
    p.add_argument(
        "--delete-branch",
        action="store_true",
        default=None,
        help="合入后删除分支；--continue 时缺省沿用上次选择",
    )
    p.add_argument("--continue", dest="cont", action="store_true")
    p.add_argument("--abort", dest="abort", action="store_true", help="blocked → approved")
    args = p.parse_args()
    if args.cont and args.abort:
        die("--continue 与 --abort 不能同时使用")

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("integrating",))
        snapshot = ensure_batch_config(m, mpath, manifest_workspace(m))
        _recover_integrating(m, mpath)

        if args.abort:
            task = find_blocked(m, args.task.strip())
            if not task:
                die("没有 status=blocked 的任务可 --abort")
            repo = resolve_task_repo(m, task)
            info = _view(repo, int(task["pr_number"]), "state")
            if info.get("state") == "MERGED":
                task["status"] = "merged"
            else:
                task["status"] = "approved"
            save_manifest(mpath, m)
            print(f"→ task {task['id']} → {task['status']} (abort)")
            return

        continuing = bool(args.cont)
        if continuing:
            task = find_blocked(m, args.task.strip())
            if not task:
                die("没有 status=blocked 的任务可 --continue")
            if not deps_merged(m, task):
                die(f"任务 {task['id']} 的依赖尚未全部 merged/cancelled")
            repo = resolve_task_repo(m, task)
            info = _view(repo, int(task["pr_number"]), "state")
            if info.get("state") != "MERGED":
                _verify_approved(m, task)
        else:
            task = next_integrable(m)
            if not task:
                die(
                    "没有可合入的 approved 任务（检查依赖是否 merged/cancelled）",
                    next_cmds=["python3 .../batch_status.py --workspace|--repo ... --batch ..."],
                )
            if args.task and args.task != task["id"]:
                die(
                    f"下一个可合任务是 {task['id']}，不是 {args.task}"
                    "（按任务声明顺序串行合入；依赖仍须已 merged/cancelled）"
                )
            if not task.get("pr_number"):
                die(f"任务 {task['id']} 缺少 pr_number")
            _verify_approved(m, task)

        repo = resolve_task_repo(m, task)
        config_mode = snapshot_merge_mode(snapshot)
        if config_mode == "auto":
            config_method = snapshot_merge_method(snapshot)
            print(f"→ config: mode=auto method={config_method}（manifest 快照）")
            print("→ mode=auto：已授权主代理自行合入（仍须汇报 PR、改动摘要与 checks）")
        else:
            config_method = ""
            print("→ config: mode=ask（快照 method 不生效，由主代理决定）")
            print("→ mode=ask：合入前须先向用户确认 PR、改动摘要与 checks；请按改动自行选择 --method")
        # --continue / 重试时沿用上次尝试的合入方式与分支删除策略，避免静默改回 squash。
        method = (
            args.method
            or (task.get("merge_method") or "")
            or config_method
            or "squash"
        )
        if args.delete_branch is None:
            delete_branch = bool(task.get("merge_delete_branch"))
        else:
            delete_branch = bool(args.delete_branch)
        task["status"] = "integrating"
        task["merge_method"] = method
        task["merge_delete_branch"] = delete_branch
        save_manifest(mpath, m)
        ok = _do_merge(
            repo,
            task,
            method,
            delete_branch,
            _expected_base(m, task),
            task["approved_head"],
        )
        if not ok:
            task["status"] = "blocked"
            save_manifest(mpath, m)
            die(
                f"合入失败，任务 {task['id']} → blocked",
                next_cmds=[
                    f"排除阻塞后 pr_merge --continue（沿用 method={method}"
                    f"{'，--delete-branch' if delete_branch else ''}）；"
                    "若需新提交则 pr_merge --abort → task_start → finish/publish/review"
                ],
            )
        task["status"] = "merged"
        task["merge_method"] = method
        save_manifest(mpath, m)
        print(f"→ merged {task['id']} PR #{task['pr_number']} ({method})")
        _print_next(m)


def _print_next(m: dict) -> None:
    nxt = next_integrable(m)
    if nxt:
        print(f"下一步可合: {nxt['id']}")
    else:
        left = [t["id"] for t in m["tasks"] if t["status"] not in ("merged", "cancelled")]
        if left:
            print(f"仍有未合任务: {', '.join(left)}")
        else:
            print("全部 merged/cancelled。下一步：batch_advance --to done")


if __name__ == "__main__":
    main()
