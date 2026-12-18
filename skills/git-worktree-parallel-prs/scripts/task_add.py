#!/usr/bin/env python3
"""Add a task to the batch manifest."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from common import (
    add_anchor_args,
    assert_acyclic,
    default_base_for_repo,
    die,
    find_manifest_from_args,
    get_repo_entry,
    is_v2,
    load_manifest,
    manifest_lock,
    normalize_base_name,
    parse_depends,
    parse_json_string_list,
    require_batch_phase,
    resolve_task_repo,
    run_gh,
    save_manifest,
    validate_branch_name,
    validate_id,
)


def main() -> None:
    p = argparse.ArgumentParser(description="向 batch manifest 添加任务")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--id", required=True, dest="task_id")
    p.add_argument("--title", default="", help="任务标题；--from-pr 时可省略")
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
        "--base",
        default="",
        help="本任务 PR base / 开发分支起点；默认继承该仓合入分支",
    )
    p.add_argument(
        "--depends-on",
        default="",
        help="逗号分隔的依赖任务 id（仅闸合入，不闸 start）",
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
    p.add_argument(
        "--from-pr",
        type=int,
        default=0,
        help="接手已有 GitHub PR 编号（写入 from_pr / pr_number）",
    )
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("init", "planned"))

        task_id = validate_id(args.task_id, "--id")
        for t in m.get("tasks", []):
            if t["id"] == task_id:
                die(f"任务 id 已存在: {task_id}")

        scope = parse_json_string_list(args.scope, "--scope")
        acceptance = parse_json_string_list(
            args.acceptance, "--acceptance", require_items=True
        )

        depends = parse_depends(args.depends_on)
        existing = {t["id"]: t for t in m.get("tasks", [])}
        for d in depends:
            if d not in existing:
                die(f"依赖任务不存在: {d}（先添加被依赖任务）")

        repo_id = (args.repo_id or "").strip()
        if is_v2(m):
            if not repo_id:
                die("v2 manifest 必须提供 --repo-id")
            get_repo_entry(m, repo_id)
        elif repo_id:
            die("v1 manifest 不支持 --repo-id")

        batch_id = m["batch"]["id"]
        default_base = default_base_for_repo(m, repo_id)
        title = args.title.strip()
        branch = normalize_base_name(args.branch.strip())
        base = normalize_base_name(args.base.strip() or default_base)
        pr_number = None
        pr_url = ""
        from_pr = None

        # Resolve cwd for gh: task repo if known
        gh_cwd = None
        if is_v2(m):
            gh_cwd = resolve_task_repo(m, {"id": task_id, "repo_id": repo_id})
        else:
            gh_cwd = Path(m["repo"])

        if args.from_pr:
            from_pr = args.from_pr
            r = run_gh(
                [
                    "pr",
                    "view",
                    str(args.from_pr),
                    "--json",
                    "number,url,title,headRefName,baseRefName",
                ],
                cwd=gh_cwd,
            )
            info = json.loads(r.stdout)
            pr_number = int(info["number"])
            pr_url = info.get("url") or ""
            title = title or info.get("title") or f"PR #{pr_number}"
            branch = branch or normalize_base_name(info.get("headRefName") or "")
            base = normalize_base_name(
                args.base.strip() or info.get("baseRefName") or default_base
            ) or default_base
            if not branch:
                die(f"无法从 PR #{args.from_pr} 解析 head 分支")

        if not base:
            die(
                "无法确定合入分支；请显式传 --base 或 --repo-base（不自动猜 main）",
                next_cmds=[
                    "python3 .../batch_status.py --workspace|--repo <anchor> --batch <id>",
                    "--base <branch> 或 --repo-base '[[\"repo_id\",\"branch\"]]'",
                ],
            )

        if not title:
            die("--title 必填（或使用 --from-pr）")

        if not branch:
            branch = f"{batch_id}-{task_id}".replace("/", "-").lower()
        branch = validate_branch_name(branch)

        initial_status = "ready" if m["batch"].get("phase") == "planned" else "planned"
        task = {
            "id": task_id,
            "title": title,
            "branch": branch,
            "worktree": "",
            "base": base,
            "depends_on": depends,
            "scope": scope,
            "acceptance": acceptance,
            "status": initial_status,
            "review_round": 0,
            "last_review_path": "",
            "last_review_notes": "",
            "last_fix_path": "",
            "last_fix_notes": "",
            "from_changes_requested": False,
            "cancel_reason": "",
            "start_head": "",
            "dev_head": "",
            "reviewed_head": "",
            "review_branch": "",
            "approved_head": "",
            "pr_number": pr_number,
            "pr_url": pr_url,
            "merge_method": "",
            "from_pr": from_pr,
        }
        if is_v2(m):
            task["repo_id"] = repo_id
        m.setdefault("tasks", []).append(task)
        assert_acyclic(m.get("tasks", []))
        save_manifest(mpath, m)

    extra = f" repo_id={repo_id}" if repo_id else ""
    print(
        f"→ added task {task_id} branch={branch} base={base}{extra} "
        f"status={initial_status}"
    )
    if pr_number:
        print(f"→ linked PR #{pr_number} {pr_url}")
    print("下一步：继续 task_add，或 python3 .../task_plan.py --workspace|--repo ... --batch ...")


if __name__ == "__main__":
    main()
