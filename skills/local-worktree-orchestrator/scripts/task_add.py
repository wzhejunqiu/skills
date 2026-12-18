#!/usr/bin/env python3
"""Add a task to the batch manifest."""

from __future__ import annotations

import argparse

from common import (
    add_anchor_args,
    deps_merged,
    die,
    find_manifest_from_args,
    get_repo_entry,
    is_v2,
    load_manifest,
    manifest_lock,
    parse_depends,
    parse_json_string_list,
    require_batch_phase,
    save_manifest,
    validate_branch_name,
    validate_task_deps,
    validate_task_id,
)


def main() -> None:
    p = argparse.ArgumentParser(description="向 manifest 添加任务")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--id", required=True, dest="task_id")
    p.add_argument("--title", required=True)
    p.add_argument(
        "--repo-id",
        default="",
        help="v2 必填：任务所属 repos[].id",
    )
    p.add_argument(
        "--branch",
        default="",
        help="任务分支名；默认 <batch>-<id> 小写连字符形式",
    )
    p.add_argument(
        "--depends-on",
        default="",
        help="逗号分隔的依赖任务 id",
    )
    p.add_argument(
        "--scope",
        default="[]",
        help='JSON 数组字符串，如 \'["src/a"]\'',
    )
    p.add_argument(
        "--acceptance",
        default="[]",
        help="JSON 数组字符串，验收标准列表",
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("init", "planned"))

        task_id = validate_task_id(args.task_id)
        for t in m.get("tasks", []):
            if t["id"] == task_id:
                die(f"任务 id 已存在: {task_id}")

        scope = parse_json_string_list(args.scope, "--scope")
        acceptance = parse_json_string_list(
            args.acceptance, "--acceptance", require_items=True
        )

        depends = parse_depends(args.depends_on)
        existing = {t["id"] for t in m.get("tasks", [])}
        for d in depends:
            if d == task_id:
                die("任务不能依赖自己")
            if d not in existing:
                die(f"依赖任务不存在: {d}（先添加被依赖任务）")

        repo_id = (args.repo_id or "").strip()
        if is_v2(m):
            repos = m.get("repos") or []
            if not repo_id and len(repos) == 1:
                repo_id = repos[0]["id"]
            if not repo_id:
                die("v2 manifest 必须提供 --repo-id（多仓时无默认）")
            get_repo_entry(m, repo_id)
        elif repo_id:
            die("v1 manifest 不支持 --repo-id")

        batch_id = m["batch"]["id"]
        branch = args.branch.strip() or f"{batch_id}-{task_id}".replace("/", "-").lower()
        branch = validate_branch_name(branch)

        title = args.title.strip()
        if not title:
            die("--title 不能为空")
        task = {
            "id": task_id,
            "title": title,
            "branch": branch,
            "worktree": "",
            "depends_on": depends,
            "scope": scope,
            "acceptance": acceptance,
            "status": (
                "ready"
                if m["batch"].get("phase") == "planned"
                and (not depends or deps_merged(m, {"depends_on": depends}))
                else "planned"
            ),
            "review_round": 0,
            "last_review_path": "",
            "last_review_notes": "",
            "last_fix_path": "",
            "last_fix_notes": "",
            "from_changes_requested": False,
            "cancel_reason": "",
            "start_head": "",
            "reviewed_head": "",
            "review_branch": "",
            "approved_head": "",
            "dev_head": "",
            "merged_head": "",
        }
        if is_v2(m):
            task["repo_id"] = repo_id
        m.setdefault("tasks", []).append(task)
        validate_task_deps(m["tasks"])
        save_manifest(mpath, m)

    extra = f" repo_id={repo_id}" if repo_id else ""
    print(f"→ added task {task_id} branch={branch}{extra} status={task['status']}")
    print("下一步：继续 task_add，或 python3 .../task_plan.py --workspace|--repo ... --batch ...")


if __name__ == "__main__":
    main()
