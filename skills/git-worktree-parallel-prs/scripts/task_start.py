#!/usr/bin/env python3
"""Start or reopen a task with a verified worktree and session HEAD anchor."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

from common import (
    add_anchor_args,
    assert_worktree_path_allowed,
    batch_config_lines,
    default_base_for_repo,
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
    normalize_base_name,
    ref_exists,
    require_batch_phase,
    require_task_status,
    resolve_base_ref,
    resolve_task_repo,
    run_gh,
    run_git,
    same_repo_deps_for_stack,
    save_manifest,
    task_parallel_root,
    task_repo_id,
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


def prepare_from_pr(repo: Path, task: dict) -> str:
    """Fetch an existing PR head and recreate its local branch."""
    pr_number = int(task.get("pr_number") or task.get("from_pr") or 0)
    if not pr_number:
        die(f"任务 {task.get('id')} 标记了 from_pr，但缺少 PR 编号")
    view = run_gh(
        [
            "pr", "view", str(pr_number), "--json",
            "state,headRefName,headRefOid,baseRefName,url",
        ],
        cwd=repo,
        check=False,
    )
    if view.returncode != 0:
        die(f"gh pr view #{pr_number} 失败: {(view.stderr or view.stdout or '').strip()}")
    info = json.loads(view.stdout or "{}")
    state = str(info.get("state") or "").upper()
    if state in ("MERGED", "CLOSED"):
        die(
            f"PR #{pr_number} 状态为 {state}，不能作为开发任务起点",
            next_cmds=["新建任务并用 --base 指向目标分支，或换成仍处于 OPEN 的 PR"],
        )

    branch = normalize_base_name(info.get("headRefName") or task.get("branch") or "")
    branch = validate_branch_name(branch)
    occupied = _branch_worktree(repo, branch)
    if occupied is not None:
        die(
            f"分支 {branch} 已被 worktree 签出: {occupied}",
            next_cmds=[f'git -C "{repo}" worktree remove "{occupied}"（确认无改动后）'],
        )

    fetched = False
    for refspec in (f"pull/{pr_number}/head", f"refs/heads/{branch}"):
        r = run_git(["fetch", "origin", refspec], cwd=repo, check=False)
        if r.returncode == 0:
            fetched = True
            break
    if not fetched:
        die(
            f"无法 fetch PR #{pr_number} 的 head（{branch}）",
            next_cmds=[f"gh pr checkout {pr_number}", "确认 gh 认证与 remote 权限后重试"],
        )
    head_sha = git_out(["rev-parse", "FETCH_HEAD"], cwd=repo)
    expected_head = str(info.get("headRefOid") or "")
    if expected_head and head_sha != expected_head:
        die(
            f"PR #{pr_number} 拉取到的 head={head_sha} 与 gh 显示的 headRefOid={expected_head} 不一致",
            next_cmds=["PR 可能在拉取期间被更新；重新执行 task_start 以最新 head 为准"],
        )
    if ref_exists(repo, branch):
        r = run_git(["branch", "-f", branch, head_sha], cwd=repo, check=False)
        if r.returncode != 0:
            die(f"更新本地分支 {branch} 失败: {(r.stderr or r.stdout or '').strip()}")
    else:
        run_git(["branch", branch, head_sha], cwd=repo)
    run_git(
        ["branch", "--set-upstream-to", f"origin/{branch}", branch],
        cwd=repo,
        check=False,
    )
    task["branch"] = branch
    task["base"] = normalize_base_name(
        info.get("baseRefName") or task.get("base") or ""
    )
    task["pr_number"] = pr_number
    task["pr_url"] = info.get("url") or task.get("pr_url") or ""
    return branch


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
        # rebase / reset / 换基之后，旧 HEAD 锚点不再是祖先，必须显式清空；
        # task_finish 将回退到 merge-base 起点，旧审核批准同时作废。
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
        print("注意：HEAD 锚点与原审核批准已清空；finish 以 merge-base 为起点，之后必须重新 publish/review")
        return

    if previous == "changes_requested" and not task.get("reviewed_head"):
        die("缺少上轮 review 的 reviewed_head；请先完成 task_review")

    task["start_head"] = (
        task.get("dev_head")
        if previous in ("done_dev", "published")
        else task.get("approved_head")
        if previous == "approved"
        else task.get("reviewed_head")
        if previous == "changes_requested"
        else ""
    ) or head
    # 仅 changes_requested 重开属于修复轮；done_dev/published/approved 重开是新一轮开发，
    # 避免修复完成后再次重开被要求重写已归档的 R<n>-fix.md。
    task["from_changes_requested"] = previous == "changes_requested"
    task["status"] = "developing"
    task["dev_head"] = ""
    if previous == "approved":
        task["approved_head"] = ""
    print(f"→ reuse worktree: {wt}")
    print(f"→ task {task['id']} → developing (reopen from {previous})")


def _print_config(snapshot: dict) -> None:
    print("→ 配置（manifest 快照）：")
    for line in batch_config_lines(snapshot):
        print(f"  {line}")


def main() -> None:
    p = argparse.ArgumentParser(description="启动或重开任务开发")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True, help="任务 id")
    p.add_argument(
        "--fresh",
        action="store_true",
        help="重开并清空 HEAD 锚点与原审核批准；仅在 rebase/reset/换基改写历史之后使用",
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("developing", "integrating"))
        task = get_task(m, args.task)
        snapshot = ensure_batch_config(m, mpath, manifest_workspace(m))
        allowed = ["ready", "changes_requested", "approved", "done_dev", "published"]
        if args.fresh:
            allowed.append("developing")
        require_task_status(task, tuple(allowed))

        if task["status"] == "ready" and args.fresh:
            die("ready 任务尚未开始，无需 --fresh，直接 task_start 即可")

        if task["status"] != "ready":
            _reopen(m, task, fresh=args.fresh)
            save_manifest(mpath, m)
            _print_config(snapshot)
            print("下一步：在该 worktree 内开发/修复并 commit；完成后 python3 .../task_finish.py ...")
            return

        repo = resolve_task_repo(m, task)
        branch = validate_branch_name(task["branch"])
        wt = task_worktree_path(m, task)
        root = task_parallel_root(m, task)
        assert_worktree_path_allowed(repo, wt, root)
        if wt.exists():
            die(
                f"worktree 目录已存在: {wt}",
                next_cmds=[f'git -C "{repo}" worktree remove "{wt}"'],
            )

        from_pr = bool(task.get("from_pr"))
        start_ref = ""
        if from_pr:
            branch = prepare_from_pr(repo, task)
            wt = task_worktree_path(m, task)
            assert_worktree_path_allowed(repo, wt, root)
            if wt.exists():
                die(f"worktree 目录已存在: {wt}")
            start_ref = branch
        else:
            deps = task.get("depends_on") or []
            if deps:
                by_id = {t["id"]: t for t in m["tasks"]}
                parent = by_id.get(deps[-1])
                if parent and not same_repo_deps_for_stack(m, task, parent):
                    print(
                        f"提示：依赖 {parent.get('id')} 跨仓，不能作为 stacked 起点，"
                        "改用本任务 base（仅闸合入）"
                    )
                elif (
                    parent
                    and parent.get("status") in ("merged", "cancelled")
                    and same_repo_deps_for_stack(m, task, parent)
                ):
                    print(
                        f"提示：依赖 {parent.get('id')} 已 {parent.get('status')}，"
                        "不再作为 stacked 起点，改用本任务 base"
                    )
                if (
                    parent
                    and parent.get("status") not in ("merged", "cancelled")
                    and parent.get("branch")
                    and same_repo_deps_for_stack(m, task, parent)
                    and ref_exists(repo, parent["branch"])
                ):
                    # 多依赖时以最后一个依赖分支为 stacked 起点，其余依赖仅闸合入。
                    start_ref = parent["branch"]
            if not start_ref:
                logical_base = normalize_base_name(
                    task.get("base") or default_base_for_repo(
                        m, task_repo_id(m, task)
                    )
                )
                if not logical_base or logical_base == "HEAD":
                    die(
                        f"任务 {task['id']} 无法确定合入分支；请用 task_update 显式设置 --base"
                    )
                task["base"] = logical_base
                start_ref = resolve_base_ref(repo, logical_base)

        if ref_exists(repo, branch):
            occupied = _branch_worktree(repo, branch)
            if occupied is not None:
                die(f"分支 {branch} 已被 worktree 签出: {occupied}")
            run_git(["worktree", "add", str(wt), branch], cwd=repo)
            start_ref = branch
        else:
            run_git(["worktree", "add", "-b", branch, str(wt), start_ref], cwd=repo)

        head = ensure_worktree_branch(wt, branch, "任务 worktree")
        task["worktree"] = str(wt.resolve())
        task["status"] = "developing"
        task["from_changes_requested"] = False
        task["start_head"] = head
        task["dev_head"] = ""
        task["reviewed_head"] = ""
        task["review_branch"] = ""
        task["approved_head"] = ""
        save_manifest(mpath, m)

    print(f"→ worktree: {wt}")
    print(f"→ branch: {branch} (from {start_ref})")
    print(f"→ task {task['id']} → developing")
    _print_config(snapshot)
    print("下一步：起开发子代理；完成后 python3 .../task_finish.py ...")


if __name__ == "__main__":
    main()
