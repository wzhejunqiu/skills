#!/usr/bin/env python3
"""Push the exact finished HEAD and ensure its GitHub PR matches → published."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

from common import (
    add_anchor_args,
    default_base_for_repo,
    die,
    dirty_paths,
    existing_task_worktree,
    find_manifest_from_args,
    get_task,
    load_manifest,
    manifest_lock,
    normalize_base_name,
    require_task_status,
    run_gh,
    run_git,
    save_manifest,
    status_clean,
    task_repo_id,
)


def _find_pr_for_branch(repo: Path, branch: str) -> Optional[Dict[str, Any]]:
    r = run_gh(
        ["pr", "list", "--head", branch, "--state", "open", "--json", "number,url"],
        cwd=repo,
        check=False,
    )
    if r.returncode != 0:
        return None
    items = json.loads(r.stdout or "[]")
    return items[0] if items else None


def _verify_pr(repo: Path, number: int, branch: str, base: str, head: str) -> str:
    view = run_gh(
        [
            "pr", "view", str(number), "--json",
            "number,url,state,headRefName,headRefOid,baseRefName",
        ],
        cwd=repo,
        check=False,
    )
    if view.returncode != 0:
        die(f"PR #{number} gh pr view 失败")
    info = json.loads(view.stdout or "{}")
    state = str(info.get("state") or "").upper()
    if state != "OPEN":
        die(f"PR #{number} 状态为 {state}，不能继续 publish")
    actual_head_branch = info.get("headRefName") or ""
    actual_base = normalize_base_name(info.get("baseRefName") or "")
    if actual_head_branch != branch:
        die(f"PR #{number} head={actual_head_branch} 与任务分支 {branch} 不一致")
    if actual_base != base:
        die(
            f"PR #{number} base={actual_base} 与任务 base={base} 不一致",
            next_cmds=[f"gh pr edit {number} --base {base}"],
        )
    if info.get("headRefOid") != head:
        die(f"PR #{number} 远端 head={info.get('headRefOid')} 与本地 HEAD={head} 不一致")
    return info.get("url") or ""


def main() -> None:
    p = argparse.ArgumentParser(description="push + 确保 PR → published")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--no-draft", action="store_true", help="新建 PR 时不用 draft")
    p.add_argument("--title", default="", help="新建 PR 标题；默认用任务 title")
    p.add_argument("--body", default="", help="新建 PR 正文")
    p.add_argument(
        "--force-with-lease",
        action="store_true",
        help="使用 git push --force-with-lease；仅限 task_start --fresh（rebase/换基）之后，"
        "普通轮次不要传",
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        task = get_task(m, args.task)
        require_task_status(task, ("done_dev", "published"))
        repo, wt, head = existing_task_worktree(m, task)
        dirty = dirty_paths(wt)
        if dirty:
            die(f"工作区不干净，先提交再 publish: {wt}\n" + "\n".join(dirty))
        dev_head = (task.get("dev_head") or "").strip()
        if dev_head and head != dev_head:
            die(
                f"task_finish 后 HEAD 已变化: {dev_head} → {head}",
                next_cmds=["先 task_start 重开，再 task_finish"],
            )

        branch = task["branch"]
        base = normalize_base_name(
            task.get("base") or default_base_for_repo(m, task_repo_id(m, task))
        )
        if not base:
            die(f"任务 {task['id']} 无法确定合入分支；请用 task_update 设置 --base")
        task["base"] = base
        push_args = ["push", "-u", "origin"]
        if args.force_with_lease:
            # rebase/换基后远端历史已分叉；lease 在远端被他人推进时仍会拒绝。
            push_args.append("--force-with-lease")
        push_args.append(branch)
        r = run_git(push_args, cwd=wt, check=False)
        if r.returncode != 0:
            die(
                f"git push 失败: {(r.stderr or r.stdout or '').strip()}",
                next_cmds=[
                    "检查 remote / 权限后重试",
                    "若刚做过 rebase/换基：task_start --fresh 重开后，"
                    "用 task_publish --force-with-lease 推送（不要直接 --force）",
                ],
            )

        pr_number = task.get("pr_number")
        pr_url = task.get("pr_url") or ""
        if not pr_number:
            existing = _find_pr_for_branch(repo, branch)
            if existing:
                pr_number = int(existing["number"])
            else:
                create_args = [
                    "pr", "create", "--base", base, "--head", branch,
                    "--title", args.title.strip() or task.get("title") or branch,
                    "--body", args.body or f"Batch task {task['id']}",
                ]
                if not args.no_draft:
                    create_args.append("--draft")
                cr = run_gh(create_args, cwd=wt, check=False)
                if cr.returncode != 0:
                    die(f"gh pr create 失败: {(cr.stderr or cr.stdout or '').strip()}")
                out = (cr.stdout or "").strip()
                m_url = re.search(r"https://github\.com/\S+/pull/\d+", out)
                if m_url:
                    pr_url = m_url.group(0)
                    num_m = re.search(r"/pull/(\d+)", pr_url)
                    pr_number = int(num_m.group(1)) if num_m else None
                if not pr_number:
                    again = _find_pr_for_branch(repo, branch)
                    if again:
                        pr_number = int(again["number"])
                if not pr_number:
                    die(f"PR 已创建但无法解析编号，gh 输出: {out}")

        pr_url = _verify_pr(repo, int(pr_number), branch, base, head) or pr_url
        task["dev_head"] = head
        task["pr_number"] = int(pr_number)
        task["pr_url"] = pr_url
        task["status"] = "published"
        save_manifest(mpath, m)

    print(f"→ task {task['id']} → published")
    print(f"→ PR #{pr_number} {pr_url}")
    print("下一步：审核子代理写 part，再 task_review.py --part-dir <meta_dir>/review")


if __name__ == "__main__":
    main()
