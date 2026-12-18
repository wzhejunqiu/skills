#!/usr/bin/env python3
"""Edit a not-yet-started task: title/scope/acceptance/depends_on/base."""

from __future__ import annotations

import argparse
import json
from typing import Any, List

from common import (
    add_anchor_args,
    assert_acyclic,
    die,
    find_manifest_from_args,
    get_task,
    is_v2,
    load_manifest,
    manifest_lock,
    normalize_base_name,
    parse_depends,
    parse_json_string_list,
    require_batch_phase,
    require_task_status,
    save_manifest,
    task_repo_id,
)


def _json_list(raw: str, name: str) -> List[Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        die(f"{name} 必须是 JSON 数组: {e}")
    if not isinstance(data, list):
        die(f"{name} 必须是 JSON 数组")
    return data


def main() -> None:
    p = argparse.ArgumentParser(description="修改尚未开始的任务定义")
    add_anchor_args(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--title", default=None, help="新标题")
    p.add_argument("--scope", default=None, help="JSON 数组，覆盖 scope")
    p.add_argument("--acceptance", default=None, help="JSON 数组，覆盖 acceptance")
    p.add_argument(
        "--depends-on",
        default=None,
        help="逗号分隔；传空字符串表示清空依赖",
    )
    p.add_argument("--base", default=None, help="新 base（自动去掉 origin/ 前缀）")
    args = p.parse_args()

    mpath, _kind, _anchor = find_manifest_from_args(args, args.batch)
    with manifest_lock(mpath):
        m = load_manifest(mpath)
        require_batch_phase(m, ("init", "planned", "developing", "integrating"))
        task = get_task(m, args.task)

        editing_definition = any(
            value is not None
            for value in (args.title, args.scope, args.acceptance, args.depends_on)
        )
        if not editing_definition and args.base is None:
            die(
                "没有指定要修改的字段"
                "（--title/--scope/--acceptance/--depends-on/--base）"
            )
        if editing_definition:
            require_task_status(task, ("planned", "ready"))
        if args.base is not None:
            # base 允许在任务进行中调整（例如 stacked 父任务已合并后切回 main）。
            require_task_status(
                task,
                (
                    "planned",
                    "ready",
                    "developing",
                    "done_dev",
                    "published",
                    "changes_requested",
                    "approved",
                    "blocked",
                ),
            )

        by_id = {t["id"]: t for t in m.get("tasks", [])}
        changed: List[str] = []

        if args.title is not None:
            title = args.title.strip()
            if not title:
                die("--title 不能为空")
            task["title"] = title
            changed.append("title")

        if args.scope is not None:
            task["scope"] = parse_json_string_list(args.scope, "--scope")
            changed.append("scope")

        if args.acceptance is not None:
            task["acceptance"] = parse_json_string_list(
                args.acceptance, "--acceptance", require_items=True
            )
            changed.append("acceptance")

        if args.depends_on is not None:
            deps = parse_depends(args.depends_on)
            for dep in deps:
                if dep == task["id"]:
                    die("任务不能依赖自己")
                if dep not in by_id:
                    die(f"依赖任务不存在: {dep}")
                if is_v2(m) and task_repo_id(m, by_id[dep]) != task_repo_id(m, task):
                    print(
                        f"提示：跨仓依赖 {dep} 仅闸合入，不能作为 stacked 起点",
                    )
            task["depends_on"] = deps
            changed.append("depends_on")

        if args.base is not None:
            base = normalize_base_name(args.base)
            if not base:
                die("--base 不能为空；请显式指定合入分支名")
            new_base = base
            old_base = normalize_base_name(
                task.get("base") or m["batch"].get("base") or ""
            )
            task["base"] = new_base
            changed.append("base")
            if new_base != old_base:
                # base 变化会改变 PR 的 diff 与合入目标，旧审核结论不得沿用。
                if task.get("approved_head"):
                    task["approved_head"] = ""
                    print("警告：base 已变更，原 approved_head 作废，必须重新审核")
                if task.get("status") == "approved":
                    task["status"] = "published"
                    print(
                        "→ 状态回退 approved → published；"
                        "请 task_start 重开（rebase/换基后用 --fresh）再 finish/publish/review"
                    )
                elif task.get("status") == "blocked":
                    print("提示：blocked 任务请先 pr_merge --abort，再重开（换基用 task_start --fresh）")
                if task.get("pr_number"):
                    print(
                        f"提示：远端 PR base 需同步：gh pr edit {task['pr_number']} --base {new_base}"
                    )

        if not changed:
            die("没有指定要修改的字段（--title/--scope/--acceptance/--depends-on/--base）")

        assert_acyclic(m.get("tasks", []))
        save_manifest(mpath, m)

    print(f"→ updated task {task['id']}: {', '.join(changed)}")
    print(
        f"→ title={task.get('title')} base={task.get('base')} "
        f"deps={','.join(task.get('depends_on') or []) or '-'}"
    )
    print("下一步：继续 task_add/task_update，完成后 task_plan → batch_advance --to planned")


if __name__ == "__main__":
    main()
